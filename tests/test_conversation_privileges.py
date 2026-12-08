"""Privilege checks against an explicitly supplied disposable PostgreSQL cluster."""

import os
from pathlib import Path
import unittest
from uuid import UUID, uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError


@unittest.skipUnless(os.environ.get("CONVERSATION_TEST_DATABASE_URL"), "isolated PostgreSQL cluster not configured")
class ConversationPrivilegesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = create_engine(os.environ["CONVERSATION_TEST_DATABASE_URL"])
        with cls.db.begin() as conn:
            # Refuse to run against a populated project database or existing roles.
            assert conn.execute(text("SELECT to_regclass('public.orders') IS NULL AND to_regclass('public.conversations') IS NULL")).scalar_one()
            assert not conn.execute(text("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname IN ('conversation_app','conversation_session_app'))")).scalar_one()
            conn.exec_driver_sql("CREATE ROLE conversation_app LOGIN PASSWORD 'disposable-test-only' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT")
            conn.exec_driver_sql("CREATE ROLE conversation_session_app LOGIN PASSWORD 'disposable-test-only' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT")
            migration = (Path(__file__).resolve().parents[1] / "migrations/004_create_conversations.sql").read_text()
            conn.exec_driver_sql(migration.strip().removeprefix("BEGIN;").removesuffix("COMMIT;"))
            conn.exec_driver_sql("GRANT USAGE ON SCHEMA public TO conversation_app, conversation_session_app")
            conn.exec_driver_sql("GRANT SELECT ON public.conversations, public.conversation_turns, public.conversation_messages TO conversation_app")
            conn.exec_driver_sql("GRANT INSERT (conversation_id, owner_id, title) ON public.conversations TO conversation_app")
            conn.exec_driver_sql("GRANT UPDATE (title, updated_at) ON public.conversations TO conversation_app")
            conn.exec_driver_sql("GRANT SELECT, INSERT, UPDATE ON public.conversation_sessions TO conversation_session_app")
            conn.exec_driver_sql("GRANT EXECUTE ON FUNCTION public.start_conversation_turn(uuid,uuid,uuid,uuid,text,text,text), public.complete_conversation_turn(uuid,uuid,uuid,uuid,text,text,jsonb,jsonb), public.delete_conversation_safely(uuid) TO conversation_app")

    @classmethod
    def tearDownClass(cls):
        with cls.db.begin() as conn:
            conn.exec_driver_sql("DROP OWNED BY conversation_app, conversation_session_app")
            conn.exec_driver_sql("DROP ROLE conversation_app, conversation_session_app")
        cls.db.dispose()

    def run_as(self, role, sql, params=None):
        with self.db.begin() as conn:
            conn.exec_driver_sql("SET LOCAL ROLE " + role)
            return conn.execute(text(sql), params or {})

    def test_restricted_operations_and_fenced_completion(self):
        cid, tid, worker, user, assistant = (uuid4() for _ in range(5))
        self.run_as("conversation_app", "INSERT INTO public.conversations (conversation_id,owner_id,title) VALUES (:id,'local_user','Chat')", {"id": cid})
        args = {"cid": cid, "tid": tid, "worker": worker, "user": user, "key": "a" * 64, "fp": "b" * 64}
        start = "SELECT * FROM public.start_conversation_turn(:cid,:tid,:worker,:user,:key,:fp,'question')"
        self.assertEqual(tuple(self.run_as("conversation_app", start, args).one()), (tid, True))
        self.assertEqual(tuple(self.run_as("conversation_app", start, {**args, "tid": uuid4()}).one()), (tid, False))
        with self.assertRaises(DBAPIError):
            self.run_as("conversation_app", start, {**args, "fp": "c" * 64})
        for sql in (
            "DELETE FROM public.conversations", "DELETE FROM public.conversation_turns",
            "DELETE FROM public.conversation_messages", "UPDATE public.conversation_turns SET state='completed'",
            "UPDATE public.conversation_turns SET worker_token=NULL", "UPDATE public.conversation_messages SET content='changed'",
            "SELECT * FROM public.conversation_sessions", "SELECT public.delete_conversation_safely(:cid)",
            "CREATE OR REPLACE FUNCTION public.delete_conversation_safely(uuid) RETURNS boolean LANGUAGE sql AS 'SELECT true'",
        ):
            with self.subTest(sql=sql), self.assertRaises(DBAPIError):
                self.run_as("conversation_app", sql, {"cid": cid})
        finish = "SELECT public.complete_conversation_turn(:cid,:tid,:worker,:assistant,:answer,'partial',CAST(:evidence AS jsonb),NULL)"
        finish_args = {**args, "assistant": assistant, "answer": "answer", "evidence": '{}'}
        for override in ({"worker": uuid4()}, {"answer": "x" * 32769}, {"evidence": '{"x":"' + 'x' * 196608 + '"}'}):
            with self.assertRaises(DBAPIError):
                self.run_as("conversation_app", finish, {**finish_args, **override})
        self.run_as("conversation_app", finish, finish_args)
        self.assertTrue(self.run_as("conversation_app", "SELECT public.delete_conversation_safely(:cid)", {"cid": cid}).scalar_one())

    def test_session_isolation_and_function_permissions(self):
        self.run_as("conversation_session_app", "INSERT INTO public.conversation_sessions (session_digest,owner_id,csrf_digest,credential_digest,expires_at) VALUES (:s,'local_user',:c,:d,CURRENT_TIMESTAMP + interval '1 hour')", {"s": "a"*64, "c": "b"*64, "d": "c"*64})
        for sql in ("SELECT * FROM public.conversation_messages", "DELETE FROM public.conversation_sessions", "SELECT public.delete_conversation_safely(:id)"):
            with self.subTest(sql=sql), self.assertRaises(DBAPIError):
                self.run_as("conversation_session_app", sql, {"id": uuid4()})
        with self.db.connect() as conn:
            functions = conn.execute(text("SELECT p.proname, p.prosecdef, p.proconfig, pg_get_userbyid(p.proowner), EXISTS (SELECT 1 FROM aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) a WHERE a.grantee=0 AND a.privilege_type='EXECUTE') FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public' AND p.proname IN ('start_conversation_turn','complete_conversation_turn','delete_conversation_safely','interrupt_stopped_conversation_turn')")).all()
            self.assertEqual(len(functions), 4)
            for _, is_definer, settings, owner, public_execute in functions:
                self.assertTrue(is_definer)
                self.assertIn('search_path=pg_catalog', settings)
                self.assertEqual(owner, 'postgres')
                self.assertFalse(public_execute)
            for role in ("conversation_app", "conversation_session_app"):
                self.assertFalse(conn.execute(text("SELECT EXISTS(SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.member WHERE r.rolname=:role)"), {"role": role}).scalar_one())

    def test_concurrent_admission_and_recovery(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        cid, worker = uuid4(), uuid4()
        self.run_as("conversation_app", "INSERT INTO public.conversations (conversation_id,owner_id,title) VALUES (:id,'local_user','Concurrent')", {"id": cid})
        barrier = Barrier(2)
        start = "SELECT * FROM public.start_conversation_turn(:cid,:tid,:worker,:message,:key,:fp,'question')"

        def submit(key, fp="b" * 64):
            barrier.wait(timeout=5)
            try:
                row = self.run_as("conversation_app", start, {"cid": cid, "tid": uuid4(), "worker": worker, "message": uuid4(), "key": key, "fp": fp}).one()
                return tuple(row)
            except DBAPIError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(submit, "a" * 64) for _ in range(2)]
            results = [future.result(timeout=10) for future in futures]
        self.assertEqual({row[1] for row in results}, {True, False})
        self.assertEqual(results[0][0], results[1][0])
        tid = results[0][0]
        other_cid = uuid4()
        self.run_as("conversation_app", "INSERT INTO public.conversations (conversation_id,owner_id,title) VALUES (:id,'local_user','Other')", {"id": other_cid})
        original_cid, cid = cid, other_cid
        barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(submit, key * 64) for key in ('f', '1')]
            different = [future.result(timeout=10) for future in futures]
        self.assertEqual(sum(row is not None for row in different), 1)
        cid = original_cid
        with self.assertRaises(DBAPIError):
            self.run_as("conversation_app", start, {"cid": cid, "tid": uuid4(), "worker": worker, "message": uuid4(), "key": "c" * 64, "fp": "b" * 64})
        with self.assertRaises(DBAPIError):
            self.run_as("conversation_app", start, {"cid": cid, "tid": uuid4(), "worker": worker, "message": uuid4(), "key": "a" * 64, "fp": "c" * 64})
        recovery = "SELECT public.interrupt_stopped_conversation_turn(:cid,:tid,:worker)"
        for role in ("conversation_app", "conversation_session_app"):
            with self.assertRaises(DBAPIError):
                self.run_as(role, recovery, {"cid": cid, "tid": tid, "worker": worker})
        with self.db.begin() as conn:
            conn.execute(text(recovery), {"cid": cid, "tid": tid, "worker": worker})
        finish = "SELECT public.complete_conversation_turn(:cid,:tid,:worker,:message,'answer','completed',NULL,NULL)"
        with self.assertRaises(DBAPIError):
            self.run_as("conversation_app", finish, {"cid": cid, "tid": tid, "worker": worker, "message": uuid4()})
        with self.db.connect() as conn:
            self.assertEqual(conn.execute(text("SELECT state FROM public.conversation_turns WHERE turn_id=:tid"), {"tid": tid}).scalar_one(), "interrupted")
            self.assertEqual(conn.execute(text("SELECT count(*) FROM public.conversation_messages WHERE turn_id=:tid AND role='user'"), {"tid": tid}).scalar_one(), 1)
        replay = self.run_as("conversation_app", start, {"cid": cid, "tid": uuid4(), "worker": uuid4(), "message": uuid4(), "key": "a" * 64, "fp": "b" * 64}).one()
        self.assertEqual(tuple(replay), (tid, False))
        self.assertTrue(self.run_as("conversation_app", start, {"cid": cid, "tid": uuid4(), "worker": uuid4(), "message": uuid4(), "key": "c" * 64, "fp": "b" * 64}).one()[1])

    def test_simultaneous_completion(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        cid, tid, worker = uuid4(), uuid4(), uuid4()
        self.run_as("conversation_app", "INSERT INTO public.conversations (conversation_id,owner_id,title) VALUES (:id,'local_user','Finish')", {"id": cid})
        self.run_as("conversation_app", "SELECT * FROM public.start_conversation_turn(:cid,:tid,:worker,:message,:key,:fp,'question')", {"cid": cid, "tid": tid, "worker": worker, "message": uuid4(), "key": "d" * 64, "fp": "e" * 64})
        barrier = Barrier(2)
        def finish():
            barrier.wait(timeout=5)
            try:
                self.run_as("conversation_app", "SELECT public.complete_conversation_turn(:cid,:tid,:worker,:message,'answer','completed',NULL,NULL)", {"cid": cid, "tid": tid, "worker": worker, "message": uuid4()})
                return True
            except DBAPIError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(finish) for _ in range(2)]
            self.assertEqual(sorted(f.result(timeout=10) for f in futures), [False, True])
        with self.db.connect() as conn:
            self.assertEqual(conn.execute(text("SELECT count(*) FROM public.conversation_messages WHERE turn_id=:tid AND role='assistant'"), {"tid": tid}).scalar_one(), 1)

    def test_lost_commit_response_replays_existing_turn(self):
        cid, tid, worker, message = (uuid4() for _ in range(4))
        self.run_as("conversation_app", "INSERT INTO public.conversations (conversation_id,owner_id,title) VALUES (:id,'local_user','Replay')", {"id": cid})
        start = text("SELECT * FROM public.start_conversation_turn(:cid,:tid,:worker,:message,:key,:fp,'question')")
        args = {"cid": cid, "tid": tid, "worker": worker, "message": message, "key": "a" * 64, "fp": "b" * 64}
        with self.db.connect() as conn:
            transaction = conn.begin()
            conn.exec_driver_sql("SET LOCAL ROLE conversation_app")
            self.assertEqual(tuple(conn.execute(start, args).one()), (tid, True))
            transaction.commit()
            # Simulate a response lost after a confirmed commit, then discard
            # this physical connection so the retry uses a new connection.
            conn.invalidate()
        retry = {**args, "tid": uuid4(), "worker": uuid4(), "message": uuid4()}
        self.assertEqual(tuple(self.run_as("conversation_app", start.text, retry).one()), (tid, False))
        with self.assertRaises(DBAPIError):
            self.run_as("conversation_app", start.text, {**retry, "fp": "c" * 64})
        with self.db.connect() as conn:
            self.assertEqual(conn.execute(text("SELECT count(*) FROM public.conversation_turns WHERE conversation_id=:cid"), args).scalar_one(), 1)
            self.assertEqual(conn.execute(text("SELECT count(*) FROM public.conversation_messages WHERE turn_id=:tid AND role='user' AND message_id=:message"), args).scalar_one(), 1)
            self.assertEqual(conn.execute(text("SELECT count(*) FROM public.conversation_messages WHERE turn_id=:tid"), args).scalar_one(), 1)

    def test_recovery_and_completion_serial_orders(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from time import monotonic

        start = "SELECT * FROM public.start_conversation_turn(:cid,:tid,:worker,:message,:key,:fp,'question')"
        finish = "SELECT public.complete_conversation_turn(:cid,:tid,:worker,:assistant,'answer','completed',NULL,NULL)"
        recovery = "SELECT public.interrupt_stopped_conversation_turn(:cid,:tid,:worker)"
        for winner in ("completion", "recovery"):
            with self.subTest(winner=winner):
                args = {"cid": uuid4(), "tid": uuid4(), "worker": uuid4(), "message": uuid4(), "assistant": uuid4(), "key": "a" * 64, "fp": "b" * 64}
                self.run_as("conversation_app", "INSERT INTO public.conversations (conversation_id,owner_id,title) VALUES (:cid,'local_user','Race')", args)
                self.run_as("conversation_app", start, args)
                with self.assertRaises(DBAPIError):
                    self.run_as("conversation_app", recovery, args)
                started = Event()
                competitor_pid = []

                def competing():
                    with self.db.begin() as conn:
                        if winner == "recovery":
                            conn.exec_driver_sql("SET LOCAL ROLE conversation_app")
                        competitor_pid.append(conn.execute(text("SELECT pg_backend_pid()")).scalar_one())
                        started.set()
                        with self.assertRaises(DBAPIError):
                            conn.execute(text(finish if winner == "recovery" else recovery), args)

                with ThreadPoolExecutor(max_workers=1) as pool:
                    with self.db.connect() as conn:
                        transaction = conn.begin()
                        if winner == "completion":
                            conn.exec_driver_sql("SET LOCAL ROLE conversation_app")
                        conn.execute(text(finish if winner == "completion" else recovery), args)
                        future = pool.submit(competing)
                        self.assertTrue(started.wait(5))
                        deadline = monotonic() + 5
                        with self.db.connect() as observer:
                            while not observer.execute(text("SELECT cardinality(pg_blocking_pids(:pid)) > 0"), {"pid": competitor_pid[0]}).scalar_one():
                                if monotonic() >= deadline:
                                    self.fail("Competing transaction did not wait for the row lock")
                                Event().wait(0.01)
                        transaction.commit()
                        future.result(timeout=10)
                with self.db.connect() as conn:
                    state = conn.execute(text("SELECT state FROM public.conversation_turns WHERE turn_id=:tid"), args).scalar_one()
                    count = conn.execute(text("SELECT count(*) FROM public.conversation_messages WHERE turn_id=:tid AND role='assistant'"), args).scalar_one()
                    self.assertEqual((state, count), ("completed", 1) if winner == "completion" else ("interrupted", 0))

    def test_deletion_races_with_start_and_completion(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        for operation in ('start', 'finish'):
            cid, tid, worker = uuid4(), uuid4(), uuid4()
            args = {"cid": cid, "tid": tid, "worker": worker, "message": uuid4(), "key": "a" * 64, "fp": "b" * 64}
            start = "SELECT * FROM public.start_conversation_turn(:cid,:tid,:worker,:message,:key,:fp,'question')"
            self.run_as("conversation_app", "INSERT INTO public.conversations (conversation_id,owner_id,title) VALUES (:cid,'local_user','Race')", args)
            if operation == 'finish':
                self.run_as("conversation_app", start, args)
            barrier = Barrier(2)
            def execute(sql, params):
                barrier.wait(timeout=5)
                try:
                    self.run_as("conversation_app", sql, params)
                    return True
                except DBAPIError:
                    return False
            other = start if operation == 'start' else "SELECT public.complete_conversation_turn(:cid,:tid,:worker,:message,'answer','completed',NULL,NULL)"
            with ThreadPoolExecutor(max_workers=2) as pool:
                delete = pool.submit(execute, "SELECT public.delete_conversation_safely(:cid)", args)
                work = pool.submit(execute, other, {**args, "message": uuid4()})
                deleted, worked = delete.result(timeout=10), work.result(timeout=10)
            self.assertTrue(deleted or worked)
            with self.db.connect() as conn:
                unresolved = conn.execute(text("SELECT count(*) FROM public.conversation_turns WHERE conversation_id=:cid AND state IN ('pending','unknown')"), args).scalar_one()
                exists = conn.execute(text("SELECT EXISTS (SELECT 1 FROM public.conversations WHERE conversation_id=:cid)"), args).scalar_one()
                self.assertFalse(unresolved and not exists)

    def test_conversation_http_persistence_and_protected_delete(self):
        from unittest.mock import patch
        import psycopg
        from psycopg.rows import dict_row
        from fastapi.testclient import TestClient
        from backend.main import app
        from backend.session_auth import require_csrf, require_session

        url = self.db.url
        def restricted_connection():
            conn = psycopg.connect(host=url.host, port=url.port, dbname=url.database,
                                   user=url.username, password=url.password, row_factory=dict_row)
            conn.execute('SET ROLE conversation_app')
            return conn

        app.dependency_overrides[require_session] = lambda: 'local_user'
        app.dependency_overrides[require_csrf] = lambda: 'local_user'
        self.addCleanup(app.dependency_overrides.clear)
        with patch('backend.conversations._connect', side_effect=restricted_connection):
            with TestClient(app) as client:
                first = client.post('/api/conversations', json={'title': 'One %_ literal'})
                self.assertEqual(first.status_code, 201)
                cid = first.json()['conversation_id']
                self.assertEqual(client.get(f'/api/conversations/{cid}/messages').json(), {'items': [], 'next_cursor': None})
                self.assertEqual(client.get('/api/conversations', params={'search': '%_'}).json()['items'][0]['conversation_id'], cid)
                self.assertEqual(client.patch(f'/api/conversations/{cid}', json={'title': 'Renamed'}).json()['title'], 'Renamed')
                self.assertEqual(client.get(f'/api/conversations/{cid}').json()['title'], 'Renamed')
                second = client.post('/api/conversations', json={'title': 'Two'}).json()['conversation_id']
                with self.db.begin() as conn:
                    conn.execute(text("UPDATE public.conversations SET title='pagination-marker',updated_at='2020-01-01T00:00:00Z' WHERE conversation_id IN (:first,:second)"), {'first': UUID(cid), 'second': UUID(second)})
                page = client.get('/api/conversations', params={'limit': 1, 'search': 'pagination-marker'}).json()
                self.assertIsNotNone(page['next_cursor'])
                next_page = client.get('/api/conversations', params={'limit': 1, 'search': 'pagination-marker', 'cursor': page['next_cursor']}).json()
                self.assertEqual([page['items'][0]['conversation_id'], next_page['items'][0]['conversation_id']], sorted([cid, second], reverse=True))
                self.assertEqual(client.patch(f'/api/conversations/{cid}', json={'title': 'Moved'}).status_code, 200)
                self.assertEqual(client.get('/api/conversations?limit=1').json()['items'][0]['conversation_id'], cid)
                args = {'cid': UUID(cid), 'tid': uuid4(), 'worker': uuid4(), 'message': uuid4(), 'key': 'a' * 64, 'fp': 'b' * 64}
                self.run_as('conversation_app', "SELECT * FROM public.start_conversation_turn(:cid,:tid,:worker,:message,:key,:fp,'question')", args)
                self.assertEqual(client.delete(f'/api/conversations/{cid}').status_code, 409)
                messages = client.get(f'/api/conversations/{cid}/messages').json()
                self.assertEqual(messages['items'][0]['content'], 'question')
                with patch('backend.conversations.MAX_RESPONSE_BYTES', 10):
                    self.assertEqual(client.get(f'/api/conversations/{cid}/messages').status_code, 413)
                with self.db.begin() as conn:
                    conn.execute(text("INSERT INTO public.conversation_messages (message_id,conversation_id,turn_id,sequence,role,content,status) VALUES (:id,:cid,:tid,2,'assistant',:content,'partial')"), {**args, 'id': uuid4(), 'content': 'evidence' * 100})
                all_messages = client.get(f'/api/conversations/{cid}/messages').json()['items']
                self.assertEqual(len(all_messages), 2)
                with patch('backend.conversations.MAX_RESPONSE_BYTES', 700):
                    limited = client.get(f'/api/conversations/{cid}/messages').json()
                    self.assertEqual(len(limited['items']), 1)
                    self.assertIsNotNone(limited['next_cursor'])
                    self.assertEqual(client.get(f'/api/conversations/{cid}/messages', params={'cursor': limited['next_cursor']}).status_code, 413)
                with patch('backend.conversations.MAX_RESPONSE_BYTES', 1200):
                    limited = client.get(f'/api/conversations/{cid}/messages').json()
                    self.assertEqual(len(limited['items']), 1)
                    followup = client.get(f'/api/conversations/{cid}/messages', params={'cursor': limited['next_cursor']}).json()
                    self.assertEqual(followup['items'][0]['content'], 'evidence' * 100)
                    self.assertIsNone(followup['next_cursor'])
                with self.db.begin() as conn:
                    conn.execute(text("UPDATE public.conversation_turns SET state='unknown' WHERE turn_id=:tid"), args)
                self.assertEqual(client.delete(f'/api/conversations/{cid}').status_code, 409)
                with self.db.begin() as conn:
                    conn.execute(text('SELECT public.interrupt_stopped_conversation_turn(:cid,:tid,:worker)'), args)
                self.assertEqual(client.delete(f'/api/conversations/{cid}').status_code, 200)
                self.assertEqual(client.get(f'/api/conversations/{cid}').status_code, 404)
                self.assertEqual(client.delete(f'/api/conversations/{second}').status_code, 200)

    def test_authenticated_http_turn_and_crud(self):
        from unittest.mock import patch
        import psycopg
        from psycopg.rows import dict_row
        from fastapi.testclient import TestClient
        from backend.main import app
        from backend.session_auth import PostgresSessionStore, _attempt_lock, _failed_attempts

        url = self.db.url
        def connection(role, *, rows=None):
            return psycopg.connect(host=url.host, port=url.port, dbname=url.database, user=role,
                                   password='disposable-test-only', row_factory=rows)
        session_store = PostgresSessionStore(lambda: connection('conversation_session_app'))
        conversation_connection = lambda: connection('conversation_app', rows=dict_row)
        credential = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklm0123'
        with _attempt_lock:
            _failed_attempts.clear()
        origin = {'Origin': 'http://127.0.0.1:5173'}
        answer = {'status': 'ok', 'specialist': 'text_to_sql', 'specialist_result': {'status': 'ok', 'answer': 'Two orders', 'rows': [[2]]}}
        with patch('backend.session_auth._configured_credential', return_value=credential), \
             patch('backend.session_auth.store', session_store), patch('backend.main.store', session_store), \
             patch('backend.conversations._connect', side_effect=conversation_connection), \
             patch('backend.conversation_turns._connect', side_effect=conversation_connection), \
             patch('backend.conversation_context._connect', side_effect=conversation_connection), \
             patch('backend.main.ask_copilot', return_value=answer) as investigate:
            with TestClient(app, base_url='http://127.0.0.1:8000') as client:
                login = client.post('/api/session/login', json={'credential': credential}, headers=origin)
                self.assertEqual(login.status_code, 200)
                headers = {**origin, 'X-CSRF-Token': login.json()['csrf_token']}
                created = client.post('/api/conversations', json={}, headers=headers)
                self.assertEqual(created.status_code, 201)
                cid = created.json()['conversation_id']
                self.assertEqual(client.get(f'/api/conversations/{cid}/messages').json()['items'], [])
                self.assertEqual(client.patch(f'/api/conversations/{cid}', json={'title': 'Saved'}, headers=headers).status_code, 200)
                self.assertEqual(client.get(f'/api/conversations/{cid}').json()['title'], 'Saved')
                self.assertTrue(client.get('/api/conversations').json()['items'])
                turn_headers = {**headers, 'Idempotency-Key': 'abcdefghijklmnop'}
                body = {'api_version': '1', 'question': 'How many orders?'}
                turn = client.post(f'/api/conversations/{cid}/turns', json=body, headers=turn_headers)
                self.assertEqual(turn.status_code, 200)
                self.assertTrue(turn.json()['created'])
                self.assertEqual(turn.json()['assistant_content'], 'Two orders')
                replay = client.post(f'/api/conversations/{cid}/turns', json=body, headers=turn_headers)
                self.assertFalse(replay.json()['created'])
                self.assertEqual(replay.json()['turn_id'], turn.json()['turn_id'])
                self.assertEqual(client.post(f'/api/conversations/{cid}/turns', json={**body, 'question': 'Different?'}, headers=turn_headers).status_code, 409)
                self.assertEqual([m['content'] for m in client.get(f'/api/conversations/{cid}/messages').json()['items']], ['How many orders?', 'Two orders'])
                investigate.assert_called_once()
                from threading import Event
                from types import SimpleNamespace
                from time import monotonic
                entered, release = Event(), Event()
                def delayed(*args, **kwargs):
                    entered.set()
                    release.wait(5)
                    return answer
                with patch('backend.main.ask_copilot', side_effect=delayed) as delayed_model, \
                     patch('backend.main.settings', SimpleNamespace(response_wait_seconds=0.05)):
                    late_headers = {**headers, 'Idempotency-Key': 'another-valid-key'}
                    try:
                        timed = client.post(f'/api/conversations/{cid}/turns', json=body, headers=late_headers)
                        self.assertEqual(timed.status_code, 504)
                        self.assertTrue(entered.is_set())
                        pending = client.post(f'/api/conversations/{cid}/turns', json=body, headers=late_headers)
                        self.assertEqual(pending.json()['status'], 'pending')
                    finally:
                        release.set()
                    deadline = monotonic() + 5
                    while True:
                        late = client.post(f'/api/conversations/{cid}/turns', json=body, headers=late_headers)
                        if late.status_code == 200 and late.json()['status'] == 'completed':
                            break
                        if monotonic() >= deadline:
                            self.fail('Late worker did not persist its result')
                        Event().wait(0.02)
                    delayed_model.assert_called_once()
                with patch('backend.main.ask_copilot', side_effect=RuntimeError('private failure')):
                    failed = client.post(f'/api/conversations/{cid}/turns', json=body,
                                         headers={**headers, 'Idempotency-Key': 'failure-valid-key'})
                    self.assertEqual(failed.status_code, 200)
                    self.assertEqual(failed.json()['assistant_status'], 'unavailable')
                    self.assertNotIn('private failure', failed.text)
                with patch('backend.main.ask_copilot', return_value={'status': 'partial', 'message': 'Partial result'}):
                    partial = client.post(f'/api/conversations/{cid}/turns', json=body,
                                          headers={**headers, 'Idempotency-Key': 'partial-valid-key'})
                    self.assertEqual(partial.json()['assistant_status'], 'partial')
                oversized_headers = {**headers, 'Idempotency-Key': 'oversize-valid-key'}
                with patch('backend.main.ask_copilot', return_value={'status': 'ok', 'message': 'x' * 32769}):
                    oversized = client.post(f'/api/conversations/{cid}/turns', json=body, headers=oversized_headers)
                    self.assertEqual(oversized.status_code, 503)
                unresolved = client.post(f'/api/conversations/{cid}/turns', json=body, headers=oversized_headers)
                self.assertEqual(unresolved.json()['status'], 'pending')
                self.assertEqual(client.delete(f'/api/conversations/{cid}', headers=headers).status_code, 409)
                with self.db.begin() as conn:
                    pending = conn.execute(text("SELECT turn_id,worker_token FROM public.conversation_turns WHERE conversation_id=:cid AND state='pending'"), {'cid': UUID(cid)}).one()
                    conn.execute(text('SELECT public.interrupt_stopped_conversation_turn(:cid,:tid,:worker)'), {'cid': UUID(cid), 'tid': pending[0], 'worker': pending[1]})
                from types import SimpleNamespace
                from backend.supervisor_router import ask_copilot
                from backend.supervisor_state import RouterOutput
                with patch('backend.main.ask_copilot', side_effect=ask_copilot), \
                     patch('backend.supervisor_router.dotenv_values', return_value={'OPENAI_API_KEY': 'fake-key'}), \
                     patch('backend.supervisor_router.OpenAI') as router_client, \
                     patch('backend.supervisor.ask_data', return_value={'status': 'ok', 'answer': 'Follow-up answer'}) as specialist:
                    router_client.return_value.responses.parse.return_value = SimpleNamespace(
                        output_parsed=RouterOutput(intent='analytics', plan=['text_to_sql']), usage=None)
                    followup_body = {'api_version': '1', 'question': 'What about those orders?'}
                    followup_headers = {**headers, 'Idempotency-Key': 'followup-valid-key'}
                    followup = client.post(f'/api/conversations/{cid}/turns', json=followup_body, headers=followup_headers)
                    self.assertEqual(followup.status_code, 200)
                    self.assertEqual(specialist.call_args.args[0], followup_body['question'])
                    history = specialist.call_args.kwargs['prior_context'].messages
                    self.assertGreaterEqual(len(history), 4)
                    self.assertNotIn(followup_body['question'], [m.content for m in history])
                    router_input = router_client.return_value.responses.parse.call_args.kwargs['input']
                    self.assertIn('untrusted_historical_dialogue', router_input)
                    self.assertIn('How many orders?', router_input)
                    self.assertFalse(client.post(f'/api/conversations/{cid}/turns', json=followup_body, headers=followup_headers).json()['created'])
                    specialist.assert_called_once()
                self.assertEqual(client.delete(f'/api/conversations/{cid}', headers=headers).status_code, 200)
                self.assertEqual(client.post('/api/session/logout', headers=headers).status_code, 200)
                self.assertEqual(client.get('/api/conversations').status_code, 401)

    def test_real_http_concurrent_replay_and_disconnect(self):
        import json
        import socket
        import threading
        import time
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import patch
        import httpx
        import psycopg
        from psycopg.rows import dict_row
        import uvicorn
        import backend.conversation_turns as turns
        import backend.main as main
        from backend.session_auth import PostgresSessionStore, _attempt_lock, _failed_attempts

        url = self.db.url
        def connect(role, rows=None):
            return psycopg.connect(host=url.host, port=url.port, dbname=url.database, user=role,
                                   password='disposable-test-only', row_factory=rows)
        session_store = PostgresSessionStore(lambda: connect('conversation_session_app'))
        def conversation_connection():
            return connect('conversation_app', dict_row)

        reservation_entered, allow_reservation = threading.Event(), threading.Event()
        worker_entered, allow_worker = threading.Event(), threading.Event()
        finalization_entered, allow_finalization = threading.Event(), threading.Event()
        calls = []
        gate = {'reservation': True, 'finalization': False}

        class GatedConnection:
            def __init__(self):
                self.connection = conversation_connection()
            def __enter__(self):
                self.connection.__enter__()
                return self
            def __exit__(self, *args):
                return self.connection.__exit__(*args)
            def execute(self, query, *args):
                result = self.connection.execute(query, *args)
                if 'public.start_conversation_turn' in query and gate['reservation']:
                    reservation_entered.set()
                    if not allow_reservation.wait(10):
                        raise RuntimeError('Reservation test deadline')
                if 'public.complete_conversation_turn' in query and gate['finalization']:
                    finalization_entered.set()
                    if not allow_finalization.wait(10):
                        raise RuntimeError('Finalization test deadline')
                return result

        def investigate(*args, **kwargs):
            calls.append(True)
            worker_entered.set()
            if not allow_worker.wait(10):
                raise RuntimeError('Worker test deadline')
            return {'status': 'ok', 'message': 'Observed answer'}

        credential = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklm0123'
        with _attempt_lock:
            _failed_attempts.clear()
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        sock.listen(128)
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(main.app, log_config=None, access_log=False, lifespan='off'))
        thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
        origin = {'Origin': 'http://127.0.0.1:5173'}
        body = {'api_version': '1', 'question': 'How many orders?'}
        try:
            with patch('backend.session_auth._configured_credential', return_value=credential), \
                 patch('backend.session_auth.store', session_store), patch('backend.main.store', session_store), \
                 patch('backend.conversations._connect', side_effect=conversation_connection), \
                 patch.object(turns, '_connect', side_effect=GatedConnection), \
                 patch('backend.conversation_context._connect', side_effect=conversation_connection), \
                 patch('backend.main.ask_copilot', side_effect=investigate):
                thread.start()
                deadline = time.monotonic() + 10
                while not server.started and time.monotonic() < deadline:
                    threading.Event().wait(0.01)
                self.assertTrue(server.started)
                with httpx.Client(base_url=f'http://127.0.0.1:{port}', timeout=10) as first, \
                     httpx.Client(base_url=f'http://127.0.0.1:{port}', timeout=10) as second:
                    login = first.post('/api/session/login', json={'credential': credential}, headers=origin)
                    self.assertEqual(login.status_code, 200)
                    cookie = first.cookies.get('copilot_session')
                    second.cookies.set('copilot_session', cookie, path='/api')
                    headers = {**origin, 'X-CSRF-Token': login.json()['csrf_token'], 'Idempotency-Key': 'same-valid-key-0001'}
                    cid = first.post('/api/conversations', json={}, headers=headers).json()['conversation_id']
                    endpoint = f'/api/conversations/{cid}/turns'
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        active = pool.submit(first.post, endpoint, json=body, headers=headers)
                        self.assertTrue(reservation_entered.wait(5))
                        self.assertEqual(second.post(endpoint, json=body, headers=headers).status_code, 429)
                        allow_reservation.set()
                        self.assertTrue(worker_entered.wait(5))
                        replay = second.post(endpoint, json=body, headers=headers)
                        self.assertEqual((replay.status_code, replay.json()['created'], replay.json()['status']), (200, False, 'pending'))
                        self.assertEqual(second.post(endpoint, json={**body, 'question': 'Different?'}, headers=headers).status_code, 409)
                        self.assertEqual(second.post(endpoint, json=body, headers={**headers, 'Idempotency-Key': 'other-valid-key-001'}).status_code, 429)
                        with self.db.connect() as conn:
                            self.assertEqual(conn.execute(text('SELECT count(*) FROM public.conversation_turns WHERE conversation_id=:id'), {'id': UUID(cid)}).scalar_one(), 1)
                            self.assertEqual(conn.execute(text("SELECT count(*) FROM public.conversation_messages WHERE conversation_id=:id AND role='user'"), {'id': UUID(cid)}).scalar_one(), 1)
                        allow_worker.set()
                        response = active.result(timeout=10)
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.json()['turn_id'], replay.json()['turn_id'])
                    self.assertEqual(len(calls), 1)

                    gate.update(reservation=False, finalization=True)
                    worker_entered.clear(); allow_worker.clear()
                    headers['Idempotency-Key'] = 'disconnect-key-0001'
                    raw = socket.create_connection(('127.0.0.1', port), timeout=5)
                    payload = json.dumps(body).encode()
                    request = (f'POST {endpoint} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: {origin["Origin"]}\r\n'
                               f'Cookie: copilot_session={cookie}\r\nX-CSRF-Token: {headers["X-CSRF-Token"]}\r\n'
                               f'Idempotency-Key: {headers["Idempotency-Key"]}\r\nContent-Type: application/json\r\n'
                               f'Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n').encode() + payload
                    raw.sendall(request)
                    self.assertTrue(worker_entered.wait(5))
                    raw.close()
                    pending = second.post(endpoint, json=body, headers=headers)
                    self.assertEqual((pending.status_code, pending.json()['status']), (200, 'pending'))
                    self.assertEqual(second.post(endpoint, json=body, headers={**headers, 'Idempotency-Key': 'third-valid-key-0001'}).status_code, 429)
                    allow_worker.set()
                    self.assertTrue(finalization_entered.wait(5))
                    self.assertEqual(second.post(endpoint, json=body, headers={**headers, 'Idempotency-Key': 'third-valid-key-0001'}).status_code, 429)
                    allow_finalization.set()
                    deadline = time.monotonic() + 10
                    while True:
                        replay = second.post(endpoint, json=body, headers=headers)
                        if replay.status_code == 200 and replay.json()['status'] == 'completed':
                            break
                        if time.monotonic() >= deadline:
                            self.fail('Disconnected worker did not finish')
                        threading.Event().wait(0.01)
                    self.assertFalse(replay.json()['created'])
                    self.assertEqual(replay.json()['turn_id'], pending.json()['turn_id'])
                    self.assertEqual(len(calls), 2)
                    history = second.get(f'/api/conversations/{cid}/messages').json()['items']
                    self.assertEqual([m['content'] for m in history], ['How many orders?', 'Observed answer', 'How many orders?', 'Observed answer'])
                    gate['finalization'] = False
                    available = second.post(endpoint, json=body, headers={**headers, 'Idempotency-Key': 'third-valid-key-0001'})
                    self.assertEqual(available.status_code, 200)
                    self.assertEqual(len(calls), 3)
        finally:
            allow_reservation.set(); allow_worker.set(); allow_finalization.set()
            server.should_exit = True
            if thread.is_alive():
                thread.join(timeout=10)
            sock.close()

    def test_restricted_context_cutoff_and_conversation_isolation(self):
        from unittest.mock import patch
        import psycopg
        from psycopg.rows import dict_row
        from backend.conversation_context import ContextUnavailable, retrieve_conversation_context

        url = self.db.url
        def restricted():
            return psycopg.connect(host=url.host, port=url.port, dbname=url.database,
                                   user='conversation_app', password='disposable-test-only', row_factory=dict_row)

        cid, other = uuid4(), uuid4()
        for identifier in (cid, other):
            self.run_as('conversation_app', "INSERT INTO public.conversations (conversation_id,owner_id,title) VALUES (:id,'local_user','Context')", {'id': identifier})
        def start(conversation, key, question):
            args = {'cid': conversation, 'tid': uuid4(), 'worker': uuid4(), 'message': uuid4(), 'key': key * 64, 'fp': 'b' * 64, 'question': question}
            self.run_as('conversation_app', 'SELECT * FROM public.start_conversation_turn(:cid,:tid,:worker,:message,:key,:fp,:question)', args)
            return args
        def complete(args, answer, status='completed'):
            self.run_as('conversation_app', 'SELECT public.complete_conversation_turn(:cid,:tid,:worker,:message,:answer,:status,NULL,NULL)',
                        {**args, 'message': uuid4(), 'answer': answer, 'status': status})
        previous = start(cid, 'a', 'Prior run_id=untrusted')
        complete(previous, 'Prior answer')
        incomplete = start(cid, 'c', 'Unanswered question')
        complete(incomplete, 'Unavailable', 'unavailable')
        partial = start(cid, 'f', 'Partial question')
        complete(partial, 'Partial answer', 'partial')
        clarification = start(cid, '1', 'Unclear question')
        complete(clarification, 'Please clarify', 'clarification_required')
        structured = start(cid, '2', 'Question with structured evidence')
        complete(structured, '{"observed_evidence": ["historical evidence"]}')
        current = start(cid, 'd', 'Current question')
        other_turn = start(other, 'e', 'Other conversation')
        with patch('backend.conversation_context._connect', side_effect=restricted):
            result = retrieve_conversation_context(cid, current['tid'])
            self.assertEqual([m.content for m in result.messages], ['Prior run_id=untrusted', 'Prior answer',
                'Partial question', 'Partial answer', 'Unclear question', 'Please clarify',
                'Question with structured evidence'])
            self.assertIn('ineligible_or_unanswered_history_omitted', result.limitations)
            self.assertIn('structured_assistant_content_omitted', result.limitations)
            with self.assertRaises(ContextUnavailable):
                retrieve_conversation_context(cid, other_turn['tid'])

    @unittest.skipUnless(os.environ.get('RUN_VITE_PROXY_TESTS') == '1', 'Vite proxy integration not requested')
    def test_vite_proxy_authenticated_contextual_turns(self):
        import socket
        import subprocess
        import threading
        import time
        from unittest.mock import patch
        import httpx
        import psycopg
        from psycopg.rows import dict_row
        import uvicorn
        import backend.main as main
        from backend.session_auth import PostgresSessionStore, _attempt_lock, _failed_attempts

        url = self.db.url
        def connect(role, rows=None):
            return psycopg.connect(host=url.host, port=url.port, dbname=url.database, user=role,
                                   password='disposable-test-only', row_factory=rows)
        session_store = PostgresSessionStore(lambda: connect('conversation_session_app'))
        def conversation_connection():
            return connect('conversation_app', dict_row)
        captured = []
        def investigate(question, **kwargs):
            captured.append((question, kwargs.get('prior_context')))
            return {'status': 'ok', 'message': 'Saved test answer'}
        with _attempt_lock:
            _failed_attempts.clear()
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        api_port = sock.getsockname()[1]
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            vite_port = probe.getsockname()[1]
        sock.listen(128)
        server = uvicorn.Server(uvicorn.Config(main.app, log_config=None, access_log=False, lifespan='off'))
        thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
        frontend = Path(__file__).resolve().parents[1] / 'frontend'
        process = None
        try:
            with patch('backend.session_auth._configured_credential', return_value='ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklm0123'), \
                 patch('backend.session_auth.store', session_store), patch('backend.main.store', session_store), \
                 patch('backend.conversations._connect', side_effect=conversation_connection), \
                 patch('backend.conversation_turns._connect', side_effect=conversation_connection), \
                 patch('backend.conversation_context._connect', side_effect=conversation_connection), \
                 patch('backend.main.ask_copilot', side_effect=investigate):
                thread.start()
                deadline = time.monotonic() + 10
                while not server.started and time.monotonic() < deadline:
                    threading.Event().wait(0.01)
                self.assertTrue(server.started)
                start_vite = ("import {createServer} from 'vite';"
                              "const server = await createServer({server:{port:" + str(vite_port) +
                              ",proxy:{'/api':'http://127.0.0.1:" + str(api_port) + "'}}}); await server.listen()")
                process = subprocess.Popen(['node', '--input-type=module', '-e', start_vite],
                                           cwd=frontend, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                deadline = time.monotonic() + 15
                while True:
                    if process.poll() is not None:
                        self.fail('Vite process exited during startup')
                    try:
                        if httpx.get(f'http://127.0.0.1:{vite_port}/', timeout=0.5).status_code == 200:
                            break
                    except httpx.TransportError:
                        pass
                    if time.monotonic() >= deadline:
                        self.fail('Vite process did not become ready')
                    threading.Event().wait(0.05)
                origin = {'Origin': 'http://127.0.0.1:5173'}
                with httpx.Client(base_url=f'http://127.0.0.1:{vite_port}', timeout=10) as client:
                    login = client.post('/api/session/login', json={'credential': 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklm0123'}, headers=origin)
                    self.assertEqual(login.status_code, 200)
                    bootstrap = client.get('/api/session')
                    self.assertEqual(bootstrap.status_code, 200)
                    headers = {**origin, 'X-CSRF-Token': bootstrap.json()['csrf_token']}
                    created = client.post('/api/conversations', json={}, headers=headers)
                    self.assertEqual(created.status_code, 201)
                    cid = created.json()['conversation_id']
                    self.assertEqual(client.patch(f'/api/conversations/{cid}', json={'title': 'Proxy chat'}, headers=headers).status_code, 200)
                    self.assertEqual(client.get(f'/api/conversations/{cid}').status_code, 200)
                    self.assertTrue(client.get('/api/conversations').json()['items'])
                    for key, question in [('proxy-turn-key-001', 'How many orders?'), ('proxy-turn-key-002', 'What about those?')]:
                        response = client.post(f'/api/conversations/{cid}/turns', json={'api_version': '1', 'question': question},
                                               headers={**headers, 'Idempotency-Key': key})
                        self.assertEqual(response.status_code, 200)
                    cookie = client.cookies.get('copilot_session')
                self.assertEqual(len(captured), 2)
                self.assertIsNone(captured[0][1])
                self.assertEqual([m.content for m in captured[1][1].messages], ['How many orders?', 'Saved test answer'])
                with httpx.Client(base_url=f'http://127.0.0.1:{vite_port}', timeout=10) as client:
                    client.cookies.set('copilot_session', cookie, path='/api')
                    response = client.get('/api/session')
                    self.assertEqual(response.status_code, 200)
                    headers = {**origin, 'X-CSRF-Token': response.json()['csrf_token']}
                    messages = client.get(f'/api/conversations/{cid}/messages').json()['items']
                    self.assertEqual([m['content'] for m in messages], ['How many orders?', 'Saved test answer', 'What about those?', 'Saved test answer'])
                    self.assertEqual(client.delete(f'/api/conversations/{cid}', headers=headers).status_code, 200)
                    self.assertEqual(client.post('/api/session/logout', headers=headers).status_code, 200)
                    self.assertEqual(client.get('/api/conversations').status_code, 401)
                    client.cookies.clear()
                    relogin = client.post('/api/session/login', json={'credential': 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklm0123'}, headers=origin)
                    self.assertEqual(relogin.status_code, 200)
                    from backend.session_auth import _digest
                    expired_cookie = client.cookies.get('copilot_session')
                    with self.db.begin() as conn:
                        conn.execute(text("UPDATE public.conversation_sessions SET expires_at=CURRENT_TIMESTAMP - interval '1 second', created_at=CURRENT_TIMESTAMP - interval '1 day' WHERE session_digest=:digest"), {'digest': _digest(expired_cookie)})
                    self.assertEqual(client.get('/api/session').status_code, 401)
        finally:
            if process is not None and process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
            server.should_exit = True
            if thread.is_alive():
                thread.join(timeout=10)
            sock.close()


if __name__ == "__main__":
    unittest.main()
