import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.main import app
from backend.session_auth import COOKIE_NAME, MemorySessionStore, _attempt_lock, _failed_attempts


DUMMY = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklm0123"
ORIGIN = {"Origin": "http://127.0.0.1:5173"}


class SessionAuthTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("backend.session_auth.dotenv_values", return_value={"LOCAL_LOGIN_SECRET": DUMMY}))
        self.enterContext(patch.dict("os.environ", {"LOCAL_LOGIN_SECRET": DUMMY}))
        with _attempt_lock:
            _failed_attempts.clear()
        self.store = MemorySessionStore()
        self.enterContext(patch("backend.session_auth.store", self.store))
        self.enterContext(patch("backend.main.store", self.store))
        self.client = self.enterContext(TestClient(app, base_url="http://127.0.0.1:8000"))

    def test_login_cookie_bootstrap_logout_and_fixed_owner(self):
        response = self.client.post("/api/session/login", json={"credential": DUMMY}, headers=ORIGIN)
        self.assertEqual(response.status_code, 200)
        cookie = response.headers["set-cookie"]
        for item in ("HttpOnly", "SameSite=strict", "Path=/api", "Max-Age=43200"):
            self.assertIn(item, cookie)
        self.assertNotIn("Domain=", cookie)
        self.assertNotIn("Secure", cookie)
        self.assertEqual(response.json()["owner"], "local_user")
        csrf = response.json()["csrf_token"]
        bootstrap = self.client.get("/api/session")
        self.assertEqual(bootstrap.status_code, 200)
        new_csrf = bootstrap.json()["csrf_token"]
        self.assertNotEqual(csrf, new_csrf)
        self.assertEqual(self.client.post("/api/session/logout", headers={**ORIGIN, "X-CSRF-Token": csrf}).status_code, 403)
        self.assertEqual(self.client.post("/api/session/logout", headers={**ORIGIN, "X-CSRF-Token": new_csrf}).status_code, 200)
        self.assertEqual(self.client.get("/api/session").status_code, 401)
        self.assertEqual(self.client.post("/api/session/login", json={"credential": DUMMY, "owner_id": "other"}, headers=ORIGIN).status_code, 422)

    def test_disabled_wrong_credentials_rate_limit_and_no_reflection(self):
        with patch("backend.session_auth.dotenv_values", return_value={}), patch.dict("os.environ", {"LOCAL_LOGIN_SECRET": ""}):
            self.assertEqual(self.client.post("/api/session/login", json={"credential": "dummy-secret"}, headers=ORIGIN).status_code, 503)
        for _ in range(5):
            response = self.client.post("/api/session/login", json={"credential": "dummy-secret"}, headers=ORIGIN)
            self.assertEqual(response.status_code, 401)
            self.assertNotIn("dummy-secret", response.text)
            self.assertNotIn(DUMMY, response.text)
        self.assertEqual(self.client.post("/api/session/login", json={"credential": DUMMY}, headers=ORIGIN).status_code, 429)
        self.assertEqual(self.client.post("/api/session/login", json={}, headers=ORIGIN).status_code, 422)

    def test_invalid_configuration_and_rotation_revoke_access(self):
        for value in ("", "replace_with_password", "a" * 43):
            with self.subTest(value=value), patch("backend.session_auth.dotenv_values", return_value={"LOCAL_LOGIN_SECRET": value}), patch.dict("os.environ", {"LOCAL_LOGIN_SECRET": value}):
                self.assertEqual(self.client.post("/api/session/login", json={"credential": value}, headers=ORIGIN).status_code, 503)
        self.assertEqual(self.client.post("/api/session/login", json={"credential": DUMMY}, headers=ORIGIN).status_code, 200)
        rotated = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefg"
        with patch("backend.session_auth.dotenv_values", return_value={"LOCAL_LOGIN_SECRET": rotated}), patch.dict("os.environ", {"LOCAL_LOGIN_SECRET": rotated}):
            self.assertEqual(self.client.get("/api/session").status_code, 401)

    def test_https_cookie_is_secure(self):
        with TestClient(app, base_url="https://127.0.0.1:8000") as client:
            response = client.post("/api/session/login", json={"credential": DUMMY}, headers=ORIGIN)
            self.assertIn("Secure", response.headers["set-cookie"])

    def test_origin_csrf_and_session_isolation(self):
        for origin in (None, "null", "http://localhost:5173", "http://evil.test"):
            headers = {} if origin is None else {"Origin": origin}
            self.assertEqual(self.client.post("/api/session/login", json={"credential": DUMMY}, headers=headers).status_code, 403)
        first = self.client.post("/api/session/login", json={"credential": DUMMY}, headers=ORIGIN).json()["csrf_token"]
        second_client = self.enterContext(TestClient(app, base_url="http://127.0.0.1:8000"))
        second = second_client.post("/api/session/login", json={"credential": DUMMY}, headers=ORIGIN).json()["csrf_token"]
        self.assertEqual(second_client.post("/api/session/logout", headers={**ORIGIN, "X-CSRF-Token": first}).status_code, 403)
        self.assertEqual(second_client.post("/api/session/logout", headers=ORIGIN).status_code, 403)
        self.assertEqual(second_client.post("/api/session/logout", headers={"Origin": "null", "X-CSRF-Token": second}).status_code, 403)
        self.assertEqual(second_client.post("/api/session/logout", headers={**ORIGIN, "X-CSRF-Token": second}).status_code, 200)

    def test_expiry_duplicate_cookie_and_no_new_history_routes(self):
        self.client.post("/api/session/login", json={"credential": DUMMY}, headers=ORIGIN)
        with self.store._lock:
            key = next(iter(self.store._sessions))
            self.store._sessions[key] = (0, self.store._sessions[key][1], self.store._sessions[key][2])
        self.assertEqual(self.client.get("/api/session").status_code, 401)
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/api/session", headers={"Cookie": f"{COOKIE_NAME}=a; {COOKIE_NAME}=b"}).status_code, 401)
        duplicate_headers = [("Cookie", f"{COOKIE_NAME}=a"), ("Cookie", f"{COOKIE_NAME}=b")]
        self.assertEqual(self.client.get("/api/session", headers=duplicate_headers).status_code, 401)
        self.assertEqual(self.client.get("/api/conversations").status_code, 401)
        self.assertEqual(self.client.post("/api/airflow/orders-ingestion/runs", json={}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
