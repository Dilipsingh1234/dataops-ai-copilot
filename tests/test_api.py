import asyncio
from concurrent.futures import Future
import threading
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
import httpx
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from backend.api_config import APISettings, load_api_settings
from backend.api_models import CopilotQueryRequest, CopilotQueryResponse
from backend.main import BodyLimitMiddleware, SUPERVISOR_SLOT, app, copilot_query, request_validation_error


class APITest(unittest.TestCase):
    def setUp(self):
        from backend.session_auth import require_csrf
        async def authenticated():
            return 'local_user'
        app.dependency_overrides[require_csrf] = authenticated
        self.addCleanup(app.dependency_overrides.pop, require_csrf)

    def test_callable_queued_before_submission_failure_cannot_run_supervisor(self):
        queued = []
        def fail_after_queue(fn):
            queued.append(fn)
            raise RuntimeError("dummy-secret")
        async def exercise():
            body = CopilotQueryRequest(api_version="1", question="first")
            with patch("backend.main.SUPERVISOR_EXECUTOR.submit", side_effect=fail_after_queue), patch("backend.main.ask_copilot") as mock:
                response = await copilot_query(body)
                self.assertEqual(response.status_code, 500)
                self.assertIsNone(await asyncio.to_thread(queued[0]))
                mock.assert_not_called()
                self.assertFalse(SUPERVISOR_SLOT.locked())
        asyncio.run(exercise())

    def test_worker_submission_failure_releases_slot(self):
        async def exercise():
            body = CopilotQueryRequest(api_version="1", question="first")
            with patch("backend.main.SUPERVISOR_EXECUTOR.submit", side_effect=RuntimeError("dummy-secret")), patch("backend.main.ask_copilot") as mock:
                response = await copilot_query(body)
                self.assertEqual(response.status_code, 500)
                self.assertNotIn(b"dummy-secret", response.body)
                mock.assert_not_called()
            with patch("backend.main.ask_copilot", return_value={"status": "ok"}) as mock:
                self.assertEqual((await copilot_query(body)).status_code, 200)
                mock.assert_called_once()
        asyncio.run(exercise())

    def test_definitive_pre_entry_cancellation_releases_slot(self):
        cancelled = Future()
        self.assertTrue(cancelled.cancel())
        with TestClient(app) as client, patch("backend.main.SUPERVISOR_EXECUTOR.submit", return_value=cancelled), patch("backend.main.ask_copilot") as mock:
            # A cancelled concurrent future proves its callable cannot start.
            # Exercise the coroutine directly because cancellation propagates.
            async def run():
                with self.assertRaises(asyncio.CancelledError):
                    await copilot_query(CopilotQueryRequest(api_version="1", question="first"))
            client.portal.call(run)
            mock.assert_not_called()
        with TestClient(app) as client, patch("backend.main.ask_copilot", return_value={"status": "ok"}) as mock:
            self.assertEqual(client.post("/api/copilot/query", json={"api_version": "1", "question": "next"}).status_code, 200)
            mock.assert_called_once()

    def test_former_anyio_cancellation_path_is_not_used(self):
        with TestClient(app) as client, patch("anyio.to_thread.run_sync", side_effect=asyncio.CancelledError()) as old_path, patch("backend.main.ask_copilot", return_value={"status": "ok"}) as mock:
            response = client.post("/api/copilot/query", json={"api_version": "1", "question": "test"})
            self.assertEqual(response.status_code, 200)
            old_path.assert_not_called()
            mock.assert_called_once()
            self.assertFalse(SUPERVISOR_SLOT.locked())

    def test_executor_startup_failure_releases_slot(self):
        with TestClient(app) as client, patch("backend.main.SUPERVISOR_EXECUTOR.submit", side_effect=RuntimeError("dummy-secret")), patch("backend.main.ask_copilot") as mock:
            response = client.post("/api/copilot/query", json={"api_version": "1", "question": "first"})
            self.assertEqual(response.status_code, 500)
            self.assertIn("request_id", response.json())
            self.assertNotIn("dummy-secret", response.text)
            mock.assert_not_called()
        with TestClient(app) as client, patch("backend.main.ask_copilot", return_value={"status": "ok"}) as mock:
            self.assertEqual(client.post("/api/copilot/query", json={"api_version": "1", "question": "next"}).status_code, 200)
            mock.assert_called_once()

    def test_submitted_not_entered_keeps_slot(self):
        async def exercise():
            pending = Future()
            with patch("backend.main.settings", APISettings(response_wait_seconds=0.01)), patch("backend.main.SUPERVISOR_EXECUTOR.submit", return_value=pending), patch("backend.main.ask_copilot") as mock:
                first = await copilot_query(CopilotQueryRequest(api_version="1", question="first"))
                self.assertEqual(first.status_code, 504)
                second = await copilot_query(CopilotQueryRequest(api_version="1", question="second"))
                self.assertEqual(second.status_code, 429)
                mock.assert_not_called()
                pending.set_result({"status": "ok"})
                self.assertFalse(SUPERVISOR_SLOT.locked())
        asyncio.run(exercise())

    def test_running_future_cannot_be_cancelled_or_release_early(self):
        async def exercise():
            running = Future()
            self.assertTrue(running.set_running_or_notify_cancel())
            with patch("backend.main.settings", APISettings(response_wait_seconds=0.01)), patch("backend.main.SUPERVISOR_EXECUTOR.submit", return_value=running), patch("backend.main.ask_copilot") as mock:
                first = await copilot_query(CopilotQueryRequest(api_version="1", question="first"))
                self.assertEqual(first.status_code, 504)
                self.assertFalse(running.cancel())
                self.assertEqual((await copilot_query(CopilotQueryRequest(api_version="1", question="second"))).status_code, 429)
                running.set_result({"status": "ok"})
                self.assertFalse(SUPERVISOR_SLOT.locked())
                self.assertFalse(running.cancel())
                mock.assert_not_called()
        asyncio.run(exercise())

    def test_deadline_keeps_slot_until_worker_finishes(self):
        async def exercise():
            entered, release = threading.Event(), threading.Event()
            def blocked(*args, **kwargs):
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("worker timed out")
                return {"status": "ok"}
            with patch("backend.main.settings", APISettings(response_wait_seconds=0.05)), patch("backend.main.ask_copilot", side_effect=blocked) as mock:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                    first = asyncio.create_task(client.post("/api/copilot/query", json={"api_version": "1", "question": "dummy-secret"}))
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                        response = await asyncio.wait_for(first, 3)
                        self.assertEqual(response.status_code, 504)
                        self.assertIn("request_id", response.json())
                        self.assertNotIn("dummy-secret", response.text)
                        busy = await client.post("/api/copilot/query", json={"api_version": "1", "question": "another"})
                        self.assertEqual(busy.status_code, 429)
                        self.assertEqual(mock.call_count, 1)
                    finally:
                        release.set()
                    def wait_for_slot():
                        acquired = SUPERVISOR_SLOT.acquire(timeout=3)
                        if acquired:
                            SUPERVISOR_SLOT.release()
                        return acquired
                    self.assertTrue(await asyncio.to_thread(wait_for_slot))
                    response = await client.post("/api/copilot/query", json={"api_version": "1", "question": "last"})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(mock.call_count, 2)
        asyncio.run(exercise())

    def test_concurrent_admission_and_release(self):
        async def exercise():
            entered, release = threading.Event(), threading.Event()
            def blocked(*args, **kwargs):
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("worker timed out")
                return {"status": "ok", "evidence": ["preserved"]}
            with patch("backend.main.ask_copilot", side_effect=blocked) as mock:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                    first = asyncio.create_task(client.post("/api/copilot/query", json={"api_version": "1", "question": "first"}))
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                        response = await asyncio.wait_for(client.post("/api/copilot/query", json={"api_version": "1", "question": "dummy-secret"}), 2)
                        self.assertEqual(response.status_code, 429)
                        self.assertNotIn("dummy-secret", response.text)
                        self.assertEqual(mock.call_count, 1)
                        invalid = await client.post("/api/copilot/query", json={"api_version": "1", "question": " "})
                        self.assertEqual(invalid.status_code, 422)
                        self.assertEqual(mock.call_count, 1)
                        self.assertEqual((await client.get("/health")).status_code, 200)
                    finally:
                        release.set()
                    self.assertEqual((await first).json()["result"]["evidence"], ["preserved"])
                    self.assertEqual((await client.post("/api/copilot/query", json={"api_version": "1", "question": "third"})).status_code, 200)
                    self.assertEqual(mock.call_count, 2)
        asyncio.run(exercise())

    def test_cancelled_request_keeps_slot_until_worker_finishes(self):
        async def exercise():
            entered, release, finished = threading.Event(), threading.Event(), threading.Event()
            def blocked(*args, **kwargs):
                entered.set()
                try:
                    if not release.wait(5):
                        raise RuntimeError("worker timed out")
                    return {"status": "ok"}
                finally:
                    finished.set()
            body = CopilotQueryRequest(api_version="1", question="first")
            with patch("backend.main.ask_copilot", side_effect=blocked) as mock:
                task = asyncio.create_task(copilot_query(body))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    busy = await copilot_query(CopilotQueryRequest(api_version="1", question="second"))
                    self.assertEqual(busy.status_code, 429)
                    self.assertEqual(mock.call_count, 1)
                finally:
                    release.set()
                self.assertTrue(await asyncio.to_thread(finished.wait, 3))
                def wait_for_slot():
                    acquired = SUPERVISOR_SLOT.acquire(timeout=3)
                    if acquired:
                        SUPERVISOR_SLOT.release()
                    return acquired
                self.assertTrue(await asyncio.to_thread(wait_for_slot))
                # The next request is admitted only after the worker returned.
                result = await copilot_query(CopilotQueryRequest(api_version="1", question="third"))
                self.assertEqual(result.status_code, 200)
                self.assertEqual(mock.call_count, 2)
        asyncio.run(exercise())

    def test_query_forwards_and_preserves_specialist_results(self):
        examples = [
            {"status": "ok", "specialist": "text_to_sql", "specialist_result": {"rows": [[1, None]], "executed_sql": "SELECT 1"}},
            {"status": "ok", "specialist": "pipeline", "specialist_result": {"answer": {"evidence_references": [{"run_id": "r", "task_id": "t", "attempt_number": 1}]}}},
            {"status": "ok", "specialist": "rag", "specialist_result": {"citations": [{"source_path": "docs/x", "start_line": 2}]}},
            {"status": "partial", "specialist": "data_quality", "specialist_result": {"audit_status": "partial", "overall_assessment": "issues_found", "deterministic_findings": [{"affected_count": None}]}},
            {"status": "partial", "sections": [{"specialist": "pipeline", "result": {"status": "unavailable"}}, {"specialist": "data_quality", "actual_source": {"identity": "batch-1", "fingerprint": "abc"}, "result": {"audit_status": "partial"}}], "limitations": ["unverified"]},
        ]
        question = "  Why did it fail?  "
        with TestClient(app) as client:
            for result in examples:
                with self.subTest(result=result), patch("backend.main.ask_copilot", return_value=result) as mock:
                    response = client.post("/api/copilot/query", json={"api_version": "1", "question": question, "run_id": "run-1", "batch_id": "batch-1"})
                    self.assertEqual(response.status_code, 200)
                    data = response.json()
                    self.assertEqual(data["result"], result)
                    self.assertEqual(data["status"], result["status"])
                    self.assertIsNone(data["selected_intent"])
                    self.assertEqual(data["executed_specialists"], [])
                    self.assertIsNone(data["model_usage"])
                    self.assertTrue(data["request_id"])
                    mock.assert_called_once_with(question, run_id="run-1", batch_id="batch-1")

    def test_query_domain_statuses_and_usage(self):
        with TestClient(app) as client:
            for status in ("clarification_required", "unsupported", "partial", "inconclusive", "unavailable", "routing_error"):
                result = {"status": status, "router_usage": {"model_requests": 1, "input_tokens": 4}}
                with self.subTest(status=status), patch("backend.main.ask_copilot", return_value=result) as mock:
                    data = client.post("/api/copilot/query", json={"api_version": "1", "question": "x"}).json()
                    self.assertEqual(data["status"], status)
                    self.assertEqual(data["result"], result)
                    self.assertEqual(data["model_usage"], {"router": result["router_usage"]})
                    mock.assert_called_once()

    def test_query_invalid_results_and_exceptions_are_safe(self):
        results = [None, {}, {"status": "fabricated"}, {"status": "ok", "data": object()},
                   {"status": "ok", "data": (1, 2)}, {"status": "ok", "data": float("nan")},
                   {"status": "ok", "data": "x" * (256 * 1024)}]
        with TestClient(app) as client:
            for result in results:
                with self.subTest(result_type=type(result).__name__), patch("backend.main.ask_copilot", return_value=result) as mock:
                    response = client.post("/api/copilot/query", json={"api_version": "1", "question": "dummy-question"})
                    self.assertEqual(response.status_code, 500)
                    self.assertEqual(response.json()["detail"], "Internal server error")
                    self.assertNotIn("dummy-question", response.text)
                    mock.assert_called_once()
            with patch("backend.main.ask_copilot", side_effect=RuntimeError("dummy-password")) as mock:
                response = client.post("/api/copilot/query", json={"api_version": "1", "question": "x"})
                self.assertEqual(response.status_code, 500)
                self.assertNotIn("dummy-password", response.text)
                mock.assert_called_once()

    def test_query_validation_and_worker_thread(self):
        with TestClient(app) as client, patch("backend.main.ask_copilot") as mock:
            event_thread = client.portal.call(threading.get_ident)
            worker_threads = []
            def investigate(*args, **kwargs):
                worker_threads.append(threading.get_ident())
                return {"status": "ok"}
            mock.side_effect = investigate
            response = client.post("/api/copilot/query", json={"api_version": "1", "question": "x"})
            self.assertEqual(response.status_code, 200)
            self.assertNotEqual(worker_threads[0], event_thread)
            mock.reset_mock()
            cases = [b'{"api_version":', b'{"api_version":"1","question":"dummy-secret","batch_id":"../bad"}',
                     b'{"api_version":"2","question":"x"}', b'{"api_version":"1","question":"x","extra":1}']
            for body in cases:
                response = client.post("/api/copilot/query", content=body, headers={"Content-Type": "application/json"})
                self.assertEqual(response.status_code, 422)
                self.assertNotIn("dummy-secret", response.text)
            self.assertEqual(client.post("/api/copilot/query", content=b"x" * 16385).status_code, 413)
            mock.assert_not_called()

    def test_health_is_independent_and_database_health_is_preserved(self):
        with TestClient(app) as client, patch("backend.main.check_database") as check:
            self.assertEqual(client.get("/health").json(), {"status": "ok"})
            check.assert_not_called()
            check.return_value = True
            self.assertEqual(client.get("/health/db").json(), {"database": "ok"})
            check.return_value = False
            self.assertEqual(client.get("/health/db").status_code, 503)
            check.side_effect = SQLAlchemyError("dummy-sensitive")
            response = client.get("/health/db")
            self.assertEqual(response.json(), {"detail": "Database unavailable"})
            self.assertNotIn("dummy-sensitive", response.text)
            self.assertEqual(client.post("/api/copilot/query", json={}).status_code, 422)

    def test_models_follow_supervisor_validation(self):
        model = CopilotQueryRequest.model_validate({"api_version": "1", "question": "  hello  ", "run_id": "manual__2020-01-01T00:00:00+00:00", "batch_id": "batch-1"})
        self.assertEqual(model.question, "  hello  ")
        for payload in ({"api_version": "1"}, {"api_version": "1", "question": " "},
                        {"api_version": "1", "question": "a" * 2001}, {"api_version": "2", "question": "x"},
                        {"api_version": "1", "question": "x", "batch_id": "../x"},
                        {"api_version": "1", "question": "x", "run_id": " "},
                        {"api_version": "1", "question": 3}, {"api_version": "1", "question": "x", "other": 1}):
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                CopilotQueryRequest.model_validate(payload)
        evidence = {"rows": [[1, None]], "citations": [{"line": 2}]}
        self.assertEqual(CopilotQueryResponse(request_id="id", status="ok", result=evidence).model_dump()["result"], evidence)

    def test_cors_and_settings(self):
        self.assertEqual(load_api_settings().host, "127.0.0.1")
        self.assertEqual(load_api_settings().response_wait_seconds, 120.0)
        for deadline in (0.0, -1.0, float("inf"), float("nan")):
            with self.subTest(deadline=deadline), self.assertRaises(ValidationError):
                APISettings(response_wait_seconds=deadline)
        with self.assertRaises(ValidationError):
            APISettings(allowed_origins=("*",))
        with patch.dict("os.environ", {"API_ALLOWED_ORIGINS": "http://localhost:7777"}):
            self.assertEqual(load_api_settings().allowed_origins, ("http://localhost:7777",))
        with patch.dict("os.environ", {"API_RESPONSE_WAIT_SECONDS": "5"}):
            self.assertEqual(load_api_settings().response_wait_seconds, 5.0)
        with TestClient(app) as client:
            for origin, allowed in (("http://localhost:5173", True), ("http://127.0.0.1:5173", True), ("http://example.com", False)):
                response = client.get("/health", headers={"Origin": origin})
                self.assertEqual(response.headers.get("access-control-allow-origin") == origin, allowed)

    def test_body_limit_and_sanitized_validation(self):
        test_app = FastAPI()
        test_app.add_middleware(BodyLimitMiddleware, max_bytes=16384)

        test_app.add_exception_handler(RequestValidationError, request_validation_error)

        @test_app.post("/validate")
        def validate(body: CopilotQueryRequest):
            return {"valid": True}

        with TestClient(test_app) as client:
            self.assertEqual(client.post("/validate", json={"api_version": "1", "question": "ok"}).status_code, 200)
            response = client.post("/validate", content=b'{"question":"dummy-secret",', headers={"Content-Type": "application/json"})
            self.assertEqual(response.status_code, 422)
            self.assertNotIn("dummy-secret", response.text)
            for content in (b"x" * 16385, iter([b"x" * 8000, b"x" * 8385])):
                response = client.post("/validate", content=content, headers={"Content-Type": "application/json"})
                self.assertEqual(response.status_code, 413)
                self.assertEqual(response.json(), {"detail": "Request body too large"})

    def test_asgi_chunked_actual_bytes_without_content_length(self):
        async def exercise():
            messages = iter([{"type": "http.request", "body": b"a" * 8192, "more_body": True},
                             {"type": "http.request", "body": b"b" * 8193, "more_body": False}])
            sent = []
            async def receive():
                return next(messages)
            async def send(message):
                sent.append(message)
            async def forbidden_app(scope, receive, send):
                self.fail("Oversized body reached the application")
            middleware = BodyLimitMiddleware(forbidden_app, max_bytes=16384)
            await middleware({"type": "http", "method": "POST", "path": "/", "headers": []}, receive, send)
            self.assertEqual(sent[0]["status"], 413)
        asyncio.run(exercise())


if __name__ == "__main__":
    unittest.main()
