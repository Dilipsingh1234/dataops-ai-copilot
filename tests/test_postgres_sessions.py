"""Integration tests require an explicitly supplied disposable PostgreSQL cluster."""

import os
from pathlib import Path
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
import psycopg

from backend.session_auth import PostgresSessionStore, _digest


@unittest.skipUnless(os.environ.get("SESSION_TEST_CONNINFO"), "isolated PostgreSQL cluster not configured")
class PostgresSessionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin = os.environ["SESSION_TEST_CONNINFO"]
        with psycopg.connect(cls.admin) as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT to_regclass('public.orders') IS NULL AND to_regclass('public.conversation_sessions') IS NULL AND NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='conversation_session_app')")
                if not cursor.fetchone()[0]:
                    raise RuntimeError("Test cluster is not empty")
                cursor.execute("CREATE ROLE conversation_session_app LOGIN PASSWORD 'disposable-test-only'")
                migration = (Path(__file__).resolve().parents[1] / 'migrations/004_create_conversations.sql').read_text()
                cursor.execute(migration.strip().removeprefix('BEGIN;').removesuffix('COMMIT;'))
                cursor.execute('GRANT USAGE ON SCHEMA public TO conversation_session_app')
                cursor.execute('GRANT SELECT, INSERT, UPDATE ON public.conversation_sessions TO conversation_session_app')
        options = psycopg.conninfo.conninfo_to_dict(cls.admin)
        options.update(user='conversation_session_app', password='disposable-test-only', connect_timeout=5, options='-c statement_timeout=5000')
        cls.factory = staticmethod(lambda: psycopg.connect(**options))

    @classmethod
    def tearDownClass(cls):
        with psycopg.connect(cls.admin) as conn:
            with conn.cursor() as cursor:
                cursor.execute('DROP OWNED BY conversation_session_app')
                cursor.execute('DROP ROLE conversation_session_app')

    def test_persistence_rotation_revocation_and_digest_only(self):
        credential = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklm0123'
        store = PostgresSessionStore(self.factory)
        with patch('backend.session_auth._configured_credential', return_value=credential):
            session, csrf = store.create(credential)
            self.assertEqual(PostgresSessionStore(self.factory).verify(session, csrf), 'local_user')
            rotated = PostgresSessionStore(self.factory).verify(session, rotate=True)
            with self.assertRaises(HTTPException):
                store.verify(session, csrf)
            self.assertEqual(store.verify(session, rotated), 'local_user')
            with psycopg.connect(self.admin) as conn:
                row = conn.execute('SELECT session_digest,csrf_digest,credential_digest FROM public.conversation_sessions WHERE session_digest=%s', (_digest(session),)).fetchone()
                self.assertEqual(row, (_digest(session), _digest(rotated), _digest(credential)))
                self.assertNotIn(session, row)
                self.assertNotIn(rotated, row)
            store.revoke(session, rotated)
            with self.assertRaises(HTTPException):
                PostgresSessionStore(self.factory).verify(session)
            session2, _ = store.create(credential)
            with patch('backend.session_auth._configured_credential', return_value='rotated-credential'):
                with self.assertRaises(HTTPException):
                    PostgresSessionStore(self.factory).verify(session2)
            with psycopg.connect(self.admin) as conn:
                conn.execute("UPDATE public.conversation_sessions SET expires_at=CURRENT_TIMESTAMP - interval '1 second', created_at=CURRENT_TIMESTAMP - interval '1 day' WHERE session_digest=%s", (_digest(session2),))
            with self.assertRaises(HTTPException):
                PostgresSessionStore(self.factory).verify(session2)
        with self.factory() as conn:
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                conn.execute('SELECT * FROM public.conversation_messages')

    def test_unavailable_database_fails_closed(self):
        def unavailable():
            raise psycopg.OperationalError('dummy-secret')
        with self.assertRaises(HTTPException) as failure:
            PostgresSessionStore(unavailable).create('credential')
        self.assertEqual(failure.exception.status_code, 503)
        self.assertNotIn('dummy-secret', str(failure.exception))
        with patch('backend.session_auth._configured_credential', return_value='credential'):
            with self.assertRaises(HTTPException) as failure:
                PostgresSessionStore(unavailable).verify('a' * 43)
            self.assertEqual(failure.exception.status_code, 503)

    def test_http_sessions_survive_store_recreation(self):
        from backend.main import app
        from backend.session_auth import _attempt_lock, _failed_attempts

        credential = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklm0123'
        with _attempt_lock:
            _failed_attempts.clear()
        origin = {'Origin': 'http://127.0.0.1:5173'}
        first_store = PostgresSessionStore(self.factory)
        with patch('backend.session_auth._configured_credential', return_value=credential), \
             patch('backend.session_auth.store', first_store), patch('backend.main.store', first_store):
            with TestClient(app, base_url='http://127.0.0.1:8000') as client:
                response = client.post('/api/session/login', json={'credential': credential}, headers=origin)
                self.assertEqual(response.status_code, 200)
                cookie = client.cookies.get('copilot_session')
        second_store = PostgresSessionStore(self.factory)
        with patch('backend.session_auth._configured_credential', return_value=credential), \
             patch('backend.session_auth.store', second_store), patch('backend.main.store', second_store):
            with TestClient(app, base_url='http://127.0.0.1:8000') as client:
                client.cookies.set('copilot_session', cookie, path='/api')
                response = client.get('/api/session')
                self.assertEqual(response.status_code, 200)
                csrf = response.json()['csrf_token']
                self.assertEqual(client.post('/api/session/logout', headers={**origin, 'X-CSRF-Token': csrf}).status_code, 200)
                self.assertEqual(client.get('/api/session').status_code, 401)

    def test_rejected_writes_and_ambiguous_commits(self):
        credential = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklm0123'
        store = PostgresSessionStore(self.factory)
        with patch('backend.session_auth._configured_credential', return_value=credential):
            session, csrf = store.create(credential)
            with psycopg.connect(self.admin) as conn:
                conn.execute('REVOKE INSERT, UPDATE ON public.conversation_sessions FROM conversation_session_app')
            try:
                for operation in (lambda: store.create(credential), lambda: store.verify(session, rotate=True), lambda: store.revoke(session, csrf)):
                    with self.assertRaises(HTTPException) as failure:
                        operation()
                    self.assertEqual(failure.exception.status_code, 503)
            finally:
                with psycopg.connect(self.admin) as conn:
                    conn.execute('GRANT INSERT, UPDATE ON public.conversation_sessions TO conversation_session_app')
            self.assertEqual(store.verify(session, csrf), 'local_user')
            rotated = store.verify(session, rotate=True)
            with self.assertRaises(HTTPException):
                store.verify(session, csrf)

            class LostCommit:
                def __init__(self, connection):
                    self.connection = connection
                def __enter__(self):
                    return self.connection.__enter__()
                def __exit__(self, exc_type, exc, tb):
                    result = self.connection.__exit__(exc_type, exc, tb)
                    if exc_type is None:
                        raise psycopg.OperationalError('simulated lost commit response')
                    return result

            calls = []
            def lost_factory():
                calls.append(True)
                return LostCommit(self.factory())
            ambiguous = PostgresSessionStore(lost_factory)
            with psycopg.connect(self.admin) as conn:
                before = conn.execute('SELECT count(*) FROM public.conversation_sessions').fetchone()[0]
            with self.assertRaises(HTTPException) as failure:
                ambiguous.create(credential)
            self.assertEqual(failure.exception.status_code, 503)
            self.assertEqual(len(calls), 1)
            with psycopg.connect(self.admin) as conn:
                self.assertEqual(conn.execute('SELECT count(*) FROM public.conversation_sessions').fetchone()[0], before + 1)
            with self.assertRaises(HTTPException) as failure:
                ambiguous.revoke(session, rotated)
            self.assertEqual(failure.exception.status_code, 503)
            self.assertEqual(len(calls), 2)
            with self.assertRaises(HTTPException) as failure:
                store.verify(session)
            self.assertEqual(failure.exception.status_code, 401)

    def test_real_backend_process_restart(self):
        import httpx
        import socket
        import subprocess
        import sys
        import tempfile
        import time

        credential = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklm0123'
        options = psycopg.conninfo.conninfo_to_dict(self.admin)
        env = os.environ.copy()
        env.update(POSTGRES_HOST=options['host'], POSTGRES_PORT=options['port'],
                   POSTGRES_DB=options['dbname'], POSTGRES_USER=options['user'],
                   POSTGRES_PASSWORD=options['password'], LOCAL_LOGIN_SECRET=credential,
                   CONVERSATION_SESSION_APP_PASSWORD='disposable-test-only')
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        with tempfile.TemporaryDirectory() as root:
            env.update(SESSION_TEST_ROOT=root, SESSION_TEST_PORT=str(port))
            program = "import os,uvicorn; from pathlib import Path; import backend.main as m; import backend.session_auth as s; s.ROOT=Path(os.environ['SESSION_TEST_ROOT']); uvicorn.run(m.app,host='127.0.0.1',port=int(os.environ['SESSION_TEST_PORT']),access_log=False,log_config=None)"
            def launch():
                process = subprocess.Popen([sys.executable, '-c', program], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.addCleanup(lambda: process.poll() is None and process.terminate())
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        self.fail('Backend process exited during startup')
                    try:
                        if httpx.get(f'http://127.0.0.1:{port}/health', timeout=0.5).status_code == 200:
                            return process
                    except httpx.TransportError:
                        pass
                    time.sleep(0.05)
                self.fail('Backend process did not become ready')
            def stop(process):
                process.terminate()
                process.wait(timeout=10)
            origin = {'Origin': 'http://127.0.0.1:5173'}
            with httpx.Client(base_url=f'http://127.0.0.1:{port}') as client:
                process = launch()
                self.assertEqual(client.post('/api/session/login', json={'credential': credential}, headers=origin).status_code, 200)
                stop(process)
                process = launch()
                response = client.get('/api/session')
                self.assertEqual(response.status_code, 200)
                self.assertEqual(client.post('/api/session/logout', headers={**origin, 'X-CSRF-Token': response.json()['csrf_token']}).status_code, 200)
                stop(process)
                process = launch()
                self.assertEqual(client.get('/api/session').status_code, 401)
                self.assertEqual(client.post('/api/session/login', json={'credential': credential}, headers=origin).status_code, 200)
                cookie = client.cookies.get('copilot_session')
                stop(process)
                with psycopg.connect(self.admin) as conn:
                    conn.execute("UPDATE public.conversation_sessions SET expires_at=CURRENT_TIMESTAMP - interval '1 second', created_at=CURRENT_TIMESTAMP - interval '1 day' WHERE session_digest=%s", (_digest(cookie),))
                process = launch()
                self.assertEqual(client.get('/api/session').status_code, 401)
                stop(process)


if __name__ == '__main__':
    unittest.main()
