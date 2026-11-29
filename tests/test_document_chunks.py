"""Tests for source-preserving documentation chunking and embeddings."""

import hashlib
import tempfile
import unittest
from pathlib import Path

import numpy as np

from backend.document_chunks import DOCUMENTS, MAX_TOKENS, chunk_documents, embed_chunks


class WordTokenizer:
    def encode(self, text, add_special_tokens=True, truncation=False):
        return text.split() + (["[CLS]", "[SEP]"] if add_special_tokens else [])


class DocumentChunkTest(unittest.TestCase):
    def test_corpus_is_deterministic_and_preserves_source_spans(self):
        root = Path(__file__).resolve().parents[1]
        chunks = chunk_documents(WordTokenizer(), root)
        self.assertEqual(chunks, chunk_documents(WordTokenizer(), root))
        self.assertEqual(set(DOCUMENTS), {chunk["source_path"] for chunk in chunks})
        for chunk in chunks:
            lines = (root / chunk["source_path"]).read_text().splitlines(keepends=True)
            self.assertEqual(chunk["content"], "".join(lines[chunk["start_line"] - 1:chunk["end_line"]]))
            self.assertEqual(chunk["content_sha256"], hashlib.sha256(chunk["content"].encode()).hexdigest())
            self.assertLessEqual(chunk["token_count"], MAX_TOKENS)
            self.assertNotIn("Verified against source files", chunk["heading_path"])

    def test_missing_document_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "Missing or unsafe"):
                chunk_documents(WordTokenizer(), Path(directory))

    def test_split_table_repeats_header_only_in_embedding_context(self):
        root = Path(__file__).resolve().parents[1]
        chunks = chunk_documents(WordTokenizer(), root)
        table_chunks = [chunk for chunk in chunks
                        if chunk["source_path"].endswith("schema_dictionary.md")
                        and "| orders |" in chunk["content"]
                        and "| Table |" not in chunk["content"]]
        self.assertTrue(table_chunks)
        self.assertIn("| Table | Column |", table_chunks[0]["embedding_input"])

    def test_embedding_shape_and_finiteness(self):
        class Model:
            def __init__(self, values):
                self.values = values

            def encode(self, *args, **kwargs):
                return self.values

        chunk = [{"embedding_input": "example"}]
        self.assertEqual(embed_chunks(Model(np.ones((1, 384))), chunk).shape, (1, 384))
        with self.assertRaises(ValueError):
            embed_chunks(Model(np.ones((1, 383))), chunk)
        with self.assertRaises(ValueError):
            embed_chunks(Model(np.full((1, 384), np.nan)), chunk)
