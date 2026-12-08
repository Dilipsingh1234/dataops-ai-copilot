"""Local sessions and CSRF protection backed by restricted PostgreSQL access.

Use a Vite /api proxy at http://127.0.0.1:5173. Sessions are lost on
Loopback HTTP uses a non-Secure cookie; HTTPS requires Secure.
"""

import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from collections import deque
from pathlib import Path

from dotenv import dotenv_values
from fastapi import HTTPException, Request
import psycopg


ROOT = Path(__file__).resolve().parents[1]
COOKIE_NAME = "copilot_session"
SESSION_SECONDS = 12 * 60 * 60
ALLOWED_ORIGINS = {"http://127.0.0.1:5173", "http://127.0.0.1:8000"}
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}\Z")


def _digest(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


class MemorySessionStore:
    """Digest-only session records, bounded and protected across threads."""

    def __init__(self):
        self._lock = threading.Lock()
        self._sessions = {}

    def create(self, credential):
        session, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        now = time.monotonic()
        with self._lock:
            self._sessions = {key: value for key, value in self._sessions.items() if value[0] > now}
            if len(self._sessions) >= 64:
                raise HTTPException(status_code=503, detail="Authentication unavailable")
            self._sessions[_digest(session)] = (now + SESSION_SECONDS, _digest(csrf), _digest(credential))
        return session, csrf

    def verify(self, session, csrf=None, *, rotate=False):
        credential = _configured_credential()
        if not isinstance(session, str) or not TOKEN_PATTERN.fullmatch(session):
            raise HTTPException(status_code=401, detail="Authentication required")
        if csrf is not None and (not isinstance(csrf, str) or not TOKEN_PATTERN.fullmatch(csrf)):
            raise HTTPException(status_code=403, detail="Request denied")
        key = _digest(session)
        with self._lock:
            record = self._sessions.get(key)
            if record is None or record[0] <= time.monotonic() or not hmac.compare_digest(record[2], _digest(credential)):
                self._sessions.pop(key, None)
                raise HTTPException(status_code=401, detail="Authentication required")
            if csrf is not None and not hmac.compare_digest(record[1], _digest(csrf)):
                raise HTTPException(status_code=403, detail="Request denied")
            if rotate:
                token = secrets.token_urlsafe(32)
                self._sessions[key] = (record[0], _digest(token), record[2])
                return token
        return "local_user"

    def revoke(self, session, csrf=None):
        if csrf is not None:
            self.verify(session, csrf)
        with self._lock:
            self._sessions.pop(_digest(session), None)


class PostgresSessionStore:
    """Open a restricted, short-lived connection for each session transaction."""

    def __init__(self, connection_factory=None):
        self.connection_factory = connection_factory or self._connect

    @staticmethod
    def _connect():
        local = dotenv_values(ROOT / ".env")
        def setting(name, default=None):
            value = local.get(name)
            environment = os.environ.get(name)
            if value and environment and value != environment:
                raise ValueError("Conflicting configuration")
            return environment or value or default
        password = setting("CONVERSATION_SESSION_APP_PASSWORD")
        database = setting("POSTGRES_DB")
        if not password or not database:
            raise ValueError("Missing session configuration")
        return psycopg.connect(host=setting("POSTGRES_HOST", "127.0.0.1"),
                               port=int(setting("POSTGRES_PORT", "5432")),
                               dbname=database, user="conversation_session_app",
                               password=password, connect_timeout=5,
                               options="-c statement_timeout=5000")

    def create(self, credential):
        session, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        try:
            with self.connection_factory() as conn:
                with conn.cursor() as cursor:
                    cursor.execute("SELECT pg_advisory_xact_lock(894211774)")
                    cursor.execute("SELECT count(*) FROM public.conversation_sessions WHERE revoked_at IS NULL AND expires_at > CURRENT_TIMESTAMP")
                    if cursor.fetchone()[0] >= 64:
                        raise HTTPException(status_code=503, detail="Authentication unavailable")
                    cursor.execute("""INSERT INTO public.conversation_sessions
                        (session_digest, owner_id, csrf_digest, credential_digest, expires_at)
                        VALUES (%s, 'local_user', %s, %s, CURRENT_TIMESTAMP + interval '12 hours')""",
                        (_digest(session), _digest(csrf), _digest(credential)))
            return session, csrf
        except (psycopg.Error, OSError, ValueError, KeyError, UnicodeError):
            raise HTTPException(status_code=503, detail="Authentication unavailable") from None

    def _access(self, session, csrf=None, *, rotate=False, revoke=False):
        credential = _configured_credential()
        if not isinstance(session, str) or not TOKEN_PATTERN.fullmatch(session):
            raise HTTPException(status_code=401, detail="Authentication required")
        if csrf is not None and (not isinstance(csrf, str) or not TOKEN_PATTERN.fullmatch(csrf)):
            raise HTTPException(status_code=403, detail="Request denied")
        try:
            with self.connection_factory() as conn:
                with conn.cursor() as cursor:
                    cursor.execute("""SELECT csrf_digest, credential_digest FROM public.conversation_sessions
                        WHERE session_digest=%s AND owner_id='local_user' AND revoked_at IS NULL
                          AND expires_at > CURRENT_TIMESTAMP FOR UPDATE""", (_digest(session),))
                    row = cursor.fetchone()
                    if not row or not all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) for value in row) or not hmac.compare_digest(row[1], _digest(credential)):
                        raise HTTPException(status_code=401, detail="Authentication required")
                    if csrf is not None and not hmac.compare_digest(row[0], _digest(csrf)):
                        raise HTTPException(status_code=403, detail="Request denied")
                    if rotate:
                        token = secrets.token_urlsafe(32)
                        cursor.execute("UPDATE public.conversation_sessions SET csrf_digest=%s WHERE session_digest=%s", (_digest(token), _digest(session)))
                    if revoke:
                        cursor.execute("UPDATE public.conversation_sessions SET revoked_at=CURRENT_TIMESTAMP WHERE session_digest=%s", (_digest(session),))
            return token if rotate else "local_user"
        except (psycopg.Error, OSError, ValueError, KeyError, UnicodeError):
            raise HTTPException(status_code=503, detail="Authentication unavailable") from None

    def verify(self, session, csrf=None, *, rotate=False):
        return self._access(session, csrf, rotate=rotate)

    def revoke(self, session, csrf=None):
        return self._access(session, csrf, revoke=True)


store = PostgresSessionStore()
_attempt_lock = threading.Lock()
_failed_attempts = deque()


def require_origin(request: Request):
    origins = request.headers.getlist("origin")
    if len(origins) != 1 or origins[0] not in ALLOWED_ORIGINS:
        raise HTTPException(status_code=403, detail="Request denied")


def _session_cookie(request):
    headers = request.headers.getlist("cookie")
    if len(headers) != 1:
        raise HTTPException(status_code=401, detail="Authentication required")
    values = [part.strip().split("=", 1)[1] for part in headers[0].split(";")
              if part.strip().startswith(COOKIE_NAME + "=")]
    if len(values) != 1:
        raise HTTPException(status_code=401, detail="Authentication required")
    return values[0]


def require_session(request: Request):
    store.verify(_session_cookie(request))
    return "local_user"


def require_csrf(request: Request):
    require_origin(request)
    headers = request.headers.getlist("x-csrf-token")
    if len(headers) != 1:
        raise HTTPException(status_code=403, detail="Request denied")
    return store.verify(_session_cookie(request), headers[0])


def _configured_credential():
    try:
        local = dotenv_values(ROOT / ".env").get("LOCAL_LOGIN_SECRET")
    except (OSError, UnicodeError, ValueError):
        raise HTTPException(status_code=503, detail="Authentication unavailable") from None
    environment = os.environ.get("LOCAL_LOGIN_SECRET")
    if local is not None and environment is not None and local != environment:
        raise HTTPException(status_code=503, detail="Authentication unavailable")
    expected = environment if environment is not None else local
    if (not isinstance(expected, str) or not TOKEN_PATTERN.fullmatch(expected)
            or len(set(expected)) < 12 or any(x in expected.lower() for x in ("replace", "changeme", "placeholder", "example"))):
        raise HTTPException(status_code=503, detail="Authentication unavailable")
    return expected


def login(credential):
    expected = _configured_credential()
    now = time.monotonic()
    with _attempt_lock:
        while _failed_attempts and _failed_attempts[0] <= now - 60:
            _failed_attempts.popleft()
        if len(_failed_attempts) >= 5:
            raise HTTPException(status_code=429, detail="Authentication temporarily unavailable")
        valid = isinstance(credential, str) and TOKEN_PATTERN.fullmatch(credential) and hmac.compare_digest(credential, expected)
        if not valid:
            _failed_attempts.append(now)
            raise HTTPException(status_code=401, detail="Authentication failed")
        _failed_attempts.clear()
    return store.create(expected)
