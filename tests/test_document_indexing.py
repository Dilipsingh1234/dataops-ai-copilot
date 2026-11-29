"""Integration tests for atomic documentation publication in a disposable database."""

import shutil
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

import numpy as np
from sqlalchemy import create_engine, event, text

from backend.database import engine
from backend.document_chunks import DOCUMENTS, ROOT
from scripts.index_documents import prepare_corpus, publish_corpus


class FakeTokenizer:
    def encode(self, text, add_special_tokens=True, truncation=False):
        return text.split() + ["start", "end"]


class FakeModel:
    tokenizer = FakeTokenizer()

    def encode(self, sentences, **kwargs):
        return np.ones((len(sentences), 384), dtype=np.float32)


class IndexingTest(unittest.TestCase):
    def setUp(self):
        name = "test_docs_" + uuid4().hex
        admin = engine.execution_options(isolation_level="AUTOCOMMIT")
        with admin.connect() as conn:
            conn.exec_driver_sql(f"CREATE DATABASE {name}")

        def cleanup():
            with admin.connect() as conn:
                conn.exec_driver_sql(f"DROP DATABASE {name}")

        self.addCleanup(cleanup)
        self.db = create_engine(engine.url.set(database=name))
        self.addCleanup(self.db.dispose)
        with self.db.begin() as conn:
            sql = (ROOT / "migrations/003_create_documentation_chunks.sql").read_text()
            conn.exec_driver_sql(sql.strip().removeprefix("BEGIN;").removesuffix("COMMIT;"))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "docs").mkdir()
        for path in DOCUMENTS:
            shutil.copyfile(ROOT / path, self.root / path)

    def snapshot(self):
        with self.db.connect() as conn:
            meta = conn.execute(text("SELECT corpus_version, chunk_count FROM public.documentation_index_metadata")).one()
            ids = set(conn.execute(text("SELECT chunk_id FROM public.documentation_chunks")).scalars())
        return meta, ids

    def test_idempotency_cleanup_and_rollback(self):
        first = prepare_corpus(FakeModel(), self.root)
        self.assertEqual(publish_corpus(self.db, *first)["status"], "indexed")
        before = self.snapshot()
        self.assertEqual(publish_corpus(self.db, *first)["status"], "unchanged")
        path = self.root / DOCUMENTS[0]
        path.write_text(path.read_text().replace("Customer display name.", "Customer full name."))
        second = prepare_corpus(FakeModel(), self.root)
        self.assertNotEqual(first[0], second[0])

        def fail_after_upserts(conn, cursor, statement, parameters, context, executemany):
            if statement.startswith("DELETE FROM public.documentation_chunks"):
                raise RuntimeError("controlled failure")

        event.listen(self.db, "before_cursor_execute", fail_after_upserts)
        try:
            with self.assertRaisesRegex(RuntimeError, "controlled failure"):
                publish_corpus(self.db, *second)
        finally:
            event.remove(self.db, "before_cursor_execute", fail_after_upserts)
        self.assertEqual(self.snapshot(), before)
        result = publish_corpus(self.db, *second)
        self.assertGreater(result["deleted"], 0)
        after = self.snapshot()
        self.assertEqual(after[0].corpus_version, second[0])
        self.assertEqual(after[1], {chunk["chunk_id"] for chunk in second[1]})
        self.assertTrue(before[1] - after[1])
