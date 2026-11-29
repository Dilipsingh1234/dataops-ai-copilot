"""Test keyword scoring and independently calculated evaluation metrics."""

import math
import unittest

from backend.document_bm25 import rank_bm25, tokenize
from scripts.evaluate_document_retrieval import metrics


class BM25Test(unittest.TestCase):
    def test_identifier_tokens(self):
        self.assertEqual(tokenize("order_total_cents"), ["order_total_cents", "order", "total", "cents"])

    def test_ranking_and_tie_breaking(self):
        chunks = [{"chunk_id": "b", "heading_path": "", "content": "sku sku"},
                  {"chunk_id": "a", "heading_path": "", "content": "sku sku"},
                  {"chunk_id": "c", "heading_path": "", "content": "price"}]
        self.assertEqual([x["chunk_id"] for x in rank_bm25("sku", chunks)], ["a", "b"])
        expected = math.log(1 + (3 - 2 + 0.5) / (2 + 0.5)) * 2 * 2.5 / (2 + 1.5 * (0.25 + 0.75 * 2 / (5 / 3)))
        self.assertAlmostEqual(rank_bm25("sku", chunks)[0]["score"], expected)
        self.assertEqual(rank_bm25("no match", chunks), [])
        with self.assertRaises(ValueError):
            rank_bm25("sku", chunks, 11)

    def test_metrics(self):
        actual = metrics([(["a", "b"], ["a", "x", "b"]), (["c"], ["x", "c"])])
        self.assertEqual(actual, {"recall_1": 0.25, "recall_3": 1.0, "recall_5": 1.0, "mrr": 0.75})
