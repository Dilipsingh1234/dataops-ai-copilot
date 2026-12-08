"""Conversation migration checks in disposable PostgreSQL databases."""

from pathlib import Path
import unittest
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from backend.database import engine


class ConversationSchemaTest(unittest.TestCase):
    def setUp(self):
        name = "test_conversation_" + uuid4().hex
        admin = engine.execution_options(isolation_level="AUTOCOMMIT")
        with admin.connect() as conn:
            conn.exec_driver_sql(f"CREATE DATABASE {name}")
        def cleanup():
            with admin.connect() as conn:
                conn.exec_driver_sql(f"DROP DATABASE {name}")
        self.addCleanup(cleanup)
        self.db = create_engine(engine.url.set(database=name))
        self.addCleanup(self.db.dispose)
        sql = (Path(__file__).resolve().parents[1] / "migrations/004_create_conversations.sql").read_text()
        with self.db.begin() as conn:
            conn.exec_driver_sql(sql.strip().removeprefix("BEGIN;").removesuffix("COMMIT;"))
        self.conversation, self.turn = uuid4(), uuid4()
        with self.db.begin() as conn:
            conn.execute(text("INSERT INTO conversations (conversation_id,owner_id,title) VALUES (:id,'local_user','Chat')"), {"id": self.conversation})
            conn.execute(text("INSERT INTO conversation_turns (turn_id,conversation_id,owner_id,idempotency_digest,request_fingerprint,state) VALUES (:id,:cid,'local_user',:digest,:fingerprint,'pending')"),
                         {"id": self.turn, "cid": self.conversation, "digest": "a" * 64, "fingerprint": "b" * 64})

    def rejected(self, sql, params=None):
        with self.assertRaises(IntegrityError):
            with self.db.begin() as conn:
                conn.execute(text(sql), params or {})

    def insert_message(self, *, sequence=1, role="user", content="hello", status="completed", evidence=None, context=None, turn=None, conversation=None):
        with self.db.begin() as conn:
            conn.execute(text("""INSERT INTO conversation_messages
                (message_id,conversation_id,turn_id,sequence,role,content,status,evidence,context_data)
                VALUES (:id,:cid,:turn,:seq,:role,:content,:status,CAST(:evidence AS jsonb),CAST(:context AS jsonb))"""),
                {"id": uuid4(), "cid": conversation or self.conversation, "turn": turn or self.turn,
                 "seq": sequence, "role": role, "content": content, "status": status, "evidence": evidence, "context": context})

    def test_tables_indexes_and_reader_privileges(self):
        tables = ("conversations", "conversation_turns", "conversation_messages", "conversation_sessions")
        with self.db.connect() as conn:
            names = set(conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public'")).scalars())
            self.assertTrue(set(tables).issubset(names))
            columns = {
                "conversations": {"conversation_id", "owner_id", "title", "next_sequence", "created_at", "updated_at"},
                "conversation_turns": {"turn_id", "conversation_id", "owner_id", "idempotency_digest", "request_fingerprint", "state", "worker_token", "created_at", "updated_at"},
                "conversation_messages": {"message_id", "conversation_id", "turn_id", "sequence", "role", "content", "status", "evidence", "context_data", "created_at", "updated_at"},
                "conversation_sessions": {"session_digest", "owner_id", "csrf_digest", "credential_digest", "expires_at", "revoked_at", "created_at"},
            }
            for table, expected in columns.items():
                actual = set(conn.execute(text("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=:name"), {"name": table}).scalars())
                self.assertEqual(actual, expected)
            indexes = set(conn.execute(text("SELECT indexname FROM pg_indexes WHERE schemaname='public'")).scalars())
            self.assertTrue({"conversations_owner_updated_idx", "conversations_owner_title_prefix_idx", "conversation_turns_unresolved_idx", "conversation_sessions_expiry_idx"}.issubset(indexes))
            for table in tables:
                self.assertFalse(conn.execute(text("SELECT EXISTS (SELECT 1 FROM pg_class c, LATERAL aclexplode(COALESCE(c.relacl,acldefault('r',c.relowner))) a WHERE c.oid=to_regclass(:tbl) AND a.grantee=0)"), {"tbl": "public." + table}).scalar_one())
                for role in ("text_to_sql_reader", "rag_reader", "data_quality_reader"):
                    exists = conn.execute(text("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname=:role)"), {"role": role}).scalar_one()
                    if exists:
                        self.assertFalse(conn.execute(text("SELECT has_table_privilege(:role,:tbl,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')"), {"role": role, "tbl": "public." + table}).scalar_one())

    def test_owner_foreign_keys_title_and_sequence_constraints(self):
        self.rejected("INSERT INTO conversations (conversation_id,owner_id,title) VALUES (:id,'other','x')", {"id": uuid4()})
        for title in (" ", "x" * 121):
            self.rejected("INSERT INTO conversations (conversation_id,owner_id,title) VALUES (:id,'local_user',:title)", {"id": uuid4(), "title": title})
        self.insert_message()
        with self.assertRaises(IntegrityError):
            self.insert_message(sequence=1, role="assistant")
        with self.assertRaises(IntegrityError):
            self.insert_message(sequence=2, role="user")
        with self.assertRaises(IntegrityError):
            self.insert_message(sequence=2, role="assistant", conversation=uuid4())

    def test_turn_state_exclusivity_and_digest(self):
        insert = "INSERT INTO conversation_turns (turn_id,conversation_id,owner_id,idempotency_digest,request_fingerprint,state) VALUES (:id,:cid,'local_user',:digest,:fp,:state)"
        params = {"id": uuid4(), "cid": self.conversation, "digest": "c" * 64, "fp": "d" * 64, "state": "unknown"}
        self.rejected(insert, params)
        with self.db.begin() as conn:
            conn.execute(text("UPDATE conversation_turns SET state='completed' WHERE turn_id=:id"), {"id": self.turn})
        for change in ({"digest": "bad"}, {"fp": "bad"}, {"state": "invented"}, {"digest": "a" * 64}):
            self.rejected(insert, {**params, **change})
        with self.db.begin() as conn:
            conn.execute(text(insert), params)
        self.rejected(insert, {**params, "id": uuid4(), "digest": "e" * 64, "state": "pending"})

    def test_all_declared_states_are_accepted(self):
        self.insert_message()
        with self.db.begin() as conn:
            for state in ("pending", "completed", "failed", "interrupted", "unknown"):
                conn.execute(text("UPDATE conversation_turns SET state=:state WHERE turn_id=:id"), {"state": state, "id": self.turn})
            for status in ("pending", "completed", "partial", "unavailable", "failed", "interrupted"):
                conn.execute(text("UPDATE conversation_messages SET status=:status WHERE turn_id=:id"), {"status": status, "id": self.turn})

    def test_message_bounds_types_and_cascade(self):
        import json
        for kwargs in ({"role": "system"}, {"status": "invalid"}, {"content": "x" * 32769},
                       {"evidence": "[]"}, {"context": '"not an object"'},
                       {"evidence": json.dumps({"x": "x" * 196608})},
                       {"context": json.dumps({"x": "x" * 16384})}):
            with self.subTest(case=list(kwargs)), self.assertRaises(IntegrityError):
                self.insert_message(**kwargs)
        self.insert_message(content="x" * 32768,
                            evidence=json.dumps({"x": "x" * (196608 - 9)}),
                            context=json.dumps({"x": "x" * (16384 - 9)}))
        self.insert_message(sequence=2, role="assistant", status="partial")
        with self.db.begin() as conn:
            conn.execute(text("DELETE FROM conversations WHERE conversation_id=:id"), {"id": self.conversation})
            self.assertEqual(conn.execute(text("SELECT count(*) FROM conversation_turns")).scalar_one(), 0)
            self.assertEqual(conn.execute(text("SELECT count(*) FROM conversation_messages")).scalar_one(), 0)

    def test_session_digests_expiry_revocation_and_rollback(self):
        insert = "INSERT INTO conversation_sessions (session_digest,owner_id,csrf_digest,credential_digest,expires_at,revoked_at) VALUES (:s,'local_user',:c,:d,CURRENT_TIMESTAMP + interval '1 hour',CURRENT_TIMESTAMP)"
        params = {"s": "a" * 64, "c": "b" * 64, "d": "c" * 64}
        with self.db.begin() as conn:
            conn.execute(text(insert), params)
            self.assertIsNotNone(conn.execute(text("SELECT revoked_at FROM conversation_sessions WHERE session_digest=:s"), params).scalar_one())
        for changes in ({"s": "bad"}, {"s": "d" * 64, "c": "bad"}, {"s": "d" * 64, "d": "bad"}):
            self.rejected(insert, {**params, **changes})
        self.rejected("INSERT INTO conversation_sessions (session_digest,owner_id,csrf_digest,credential_digest,expires_at) VALUES (:s,'local_user',:c,:d,CURRENT_TIMESTAMP - interval '1 hour')", {**params, "s": "f" * 64})
        with self.db.connect() as conn:
            self.assertEqual(conn.execute(text("SELECT count(*) FROM conversation_sessions")).scalar_one(), 1)

    def test_protected_deletion_and_function_privileges(self):
        from sqlalchemy.exc import DBAPIError
        delete = text("SELECT public.delete_conversation_safely(:id)")
        for state in ("pending", "unknown"):
            with self.db.begin() as conn:
                conn.execute(text("UPDATE conversation_turns SET state=:state WHERE turn_id=:id"), {"state": state, "id": self.turn})
            with self.assertRaises(DBAPIError):
                with self.db.begin() as conn:
                    conn.execute(delete, {"id": self.conversation})
        with self.db.begin() as conn:
            conn.execute(text("UPDATE conversation_turns SET state='completed' WHERE turn_id=:id"), {"id": self.turn})
            self.assertTrue(conn.execute(delete, {"id": self.conversation}).scalar_one())
            self.assertFalse(conn.execute(delete, {"id": self.conversation}).scalar_one())
            for role in ("text_to_sql_reader", "rag_reader", "data_quality_reader"):
                if conn.execute(text("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname=:role)"), {"role": role}).scalar_one():
                    self.assertFalse(conn.execute(text("SELECT has_function_privilege(:role, 'public.delete_conversation_safely(uuid)', 'EXECUTE')"), {"role": role}).scalar_one())
                    self.assertFalse(conn.execute(text("SELECT has_function_privilege(:role, 'public.complete_conversation_turn(uuid,uuid,uuid,uuid,text,text,jsonb,jsonb)', 'EXECUTE')"), {"role": role}).scalar_one())
                    self.assertFalse(conn.execute(text("SELECT has_function_privilege(:role, 'public.start_conversation_turn(uuid,uuid,uuid,uuid,text,text,text)', 'EXECUTE')"), {"role": role}).scalar_one())
                    self.assertFalse(conn.execute(text("SELECT has_function_privilege(:role, 'public.interrupt_stopped_conversation_turn(uuid,uuid,uuid)', 'EXECUTE')"), {"role": role}).scalar_one())

    def test_concurrent_insert_waits_for_deletion_lock(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from sqlalchemy.exc import DBAPIError

        # Delete the fixture turn so the parent is eligible for deletion.
        with self.db.begin() as conn:
            conn.execute(text("DELETE FROM conversation_turns WHERE turn_id=:id"), {"id": self.turn})
        started = Event()

        def insert_turn():
            try:
                with self.db.begin() as conn:
                    conn.execute(text("SET LOCAL lock_timeout = '500ms'"))
                    started.set()
                    conn.execute(text("INSERT INTO conversation_turns (turn_id,conversation_id,owner_id,idempotency_digest,request_fingerprint) VALUES (:id,:cid,'local_user',:digest,:fingerprint)"),
                                 {"id": uuid4(), "cid": self.conversation, "digest": "a" * 64, "fingerprint": "b" * 64})
            except DBAPIError:
                return True
            return False

        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.db.begin() as conn:
                self.assertTrue(conn.execute(text("SELECT public.delete_conversation_safely(:id)"), {"id": self.conversation}).scalar_one())
                future = pool.submit(insert_turn)
                self.assertTrue(started.wait(3))
                self.assertTrue(future.result(timeout=3))

    def test_fenced_atomic_completion_and_oversize_rollback(self):
        from sqlalchemy.exc import DBAPIError
        token, stale = uuid4(), uuid4()
        self.insert_message()
        with self.db.begin() as conn:
            conn.execute(text("UPDATE conversations SET next_sequence=2 WHERE conversation_id=:id"), {"id": self.conversation})
            conn.execute(text("UPDATE conversation_turns SET worker_token=:token WHERE turn_id=:id"), {"id": self.turn, "token": stale})
            conn.execute(text("UPDATE conversation_turns SET worker_token=:token WHERE turn_id=:id"), {"id": self.turn, "token": token})
        call = text("SELECT public.complete_conversation_turn(:cid,:turn,:token,:message,:content,:status,CAST(:evidence AS jsonb),CAST(:context AS jsonb))")
        args = {"cid": self.conversation, "turn": self.turn, "token": stale, "message": uuid4(), "content": "answer", "status": "partial", "evidence": '{}', "context": '{}'}
        for change in ({}, {"token": token, "content": "x" * 32769},
                       {"token": token, "evidence": '{"x":"' + 'x' * 196608 + '"}'},
                       {"token": token, "status": "pending"}):
            with self.assertRaises(DBAPIError):
                with self.db.begin() as conn:
                    conn.execute(call, {**args, **change})
            with self.db.connect() as conn:
                self.assertEqual(conn.execute(text("SELECT state FROM conversation_turns WHERE turn_id=:id"), {"id": self.turn}).scalar_one(), "pending")
                self.assertEqual(conn.execute(text("SELECT count(*) FROM conversation_messages WHERE role='assistant'")).scalar_one(), 0)
        with self.db.begin() as conn:
            conn.execute(call, {**args, "token": token})
            self.assertEqual(conn.execute(text("SELECT state FROM conversation_turns WHERE turn_id=:id"), {"id": self.turn}).scalar_one(), "completed")
            self.assertEqual(conn.execute(text("SELECT status FROM conversation_messages WHERE role='assistant'")).scalar_one(), "partial")
        with self.assertRaises(DBAPIError):
            with self.db.begin() as conn:
                conn.execute(call, {**args, "token": token, "message": uuid4()})

    def test_completion_requires_user_message_and_key_conflict(self):
        from sqlalchemy.exc import DBAPIError
        token = uuid4()
        with self.db.begin() as conn:
            conn.execute(text("UPDATE conversation_turns SET worker_token=:token WHERE turn_id=:id"), {"id": self.turn, "token": token})
        with self.assertRaises(DBAPIError):
            with self.db.begin() as conn:
                conn.execute(text("SELECT public.complete_conversation_turn(:cid,:turn,:token,:message,'answer','completed',NULL,NULL)"),
                             {"cid": self.conversation, "turn": self.turn, "token": token, "message": uuid4()})
        self.rejected("INSERT INTO conversation_turns (turn_id,conversation_id,owner_id,idempotency_digest,request_fingerprint,state) VALUES (:id,:cid,'local_user',:digest,:fingerprint,'completed')",
                      {"id": uuid4(), "cid": self.conversation, "digest": "a" * 64, "fingerprint": "c" * 64})
        with self.db.connect() as conn:
            self.assertEqual(conn.execute(text("SELECT state FROM conversation_turns WHERE turn_id=:id"), {"id": self.turn}).scalar_one(), "pending")


if __name__ == "__main__":
    unittest.main()
