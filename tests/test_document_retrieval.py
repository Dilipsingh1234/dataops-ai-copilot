"""Read-only document retrieval validation and error handling."""

import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from backend.document_retrieval import retrieve_documents


class Tokenizer:
    def encode(self, question, **kwargs):
        return question.split()


class Model:
    tokenizer = Tokenizer()

    def __init__(self, vector):
        self.vector = vector

    def encode(self, *args, **kwargs):
        return self.vector


class RetrievalTest(unittest.TestCase):
    def test_invalid_inputs(self):
        for question in (None, "", "   ", "x" * 2001):
            self.assertEqual(retrieve_documents(question), {"error": "invalid_question"})
        for limit in (0, 11, True, "5"):
            self.assertEqual(retrieve_documents("question", limit), {"error": "invalid_limit"})

    def test_invalid_vectors(self):
        for vector in (np.ones((1, 383)), np.zeros((1, 384)), np.full((1, 384), np.nan)):
            with patch("backend.document_retrieval._model", return_value=Model(vector)):
                self.assertEqual(retrieve_documents("question"), {"error": "invalid_embedding"})

    def test_unavailable_or_changed_source(self):
        with patch("backend.document_retrieval._corpus_version", side_effect=OSError):
            self.assertEqual(retrieve_documents("question"), {"error": "retrieval_unavailable"})

    def test_database_failure_is_safe(self):
        with patch("backend.document_retrieval._model", return_value=Model(np.ones((1, 384)))), \
             patch("backend.document_retrieval.create_engine", side_effect=ValueError("secret")):
            self.assertEqual(retrieve_documents("question"), {"error": "retrieval_unavailable"})

    def test_missing_and_incompatible_index(self):
        for metadata in (None, ("wrong", "1", "model", "revision", 384, 28)):
            engine = MagicMock()
            connection = engine.connect.return_value.__enter__.return_value
            connection.execute.return_value.one_or_none.return_value = metadata
            with patch("backend.document_retrieval._model", return_value=Model(np.ones((1, 384)))), \
                 patch("backend.document_retrieval.dotenv_values", return_value={"RAG_READER_PASSWORD": "test", "POSTGRES_DB": "test"}), \
                 patch("backend.document_retrieval.create_engine", return_value=engine):
                self.assertEqual(retrieve_documents("question"), {"error": "index_unavailable_or_stale"})
