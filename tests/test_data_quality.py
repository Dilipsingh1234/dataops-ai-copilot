"""Fixture-based tests for deterministic data quality findings."""

import json
import unittest
from decimal import Decimal

from backend.data_quality import RULES, audit_fixture, finding, summarize, synthetic_validation_finding


class DataQualityTest(unittest.TestCase):
    def setUp(self):
        self.source = {"kind": "loaded_business_data", "identity": "fixture"}

    def test_rule_fixtures(self):
        cases = [
            ("loaded.required_values", [{"id": "b", "value": None}, {"id": "a", "value": "x"}], None, 1, "b"),
            ("loaded.duplicate_ids", [{"id": "a"}, {"id": "a"}, {"id": "b"}], None, 2, "a"),
            ("loaded.foreign_keys", [{"id": "a", "reference_id": "missing"}], {"valid"}, 1, "a"),
            ("loaded.nonnegative_amounts", [{"id": "a", "amount": -1}], None, 1, "a"),
            ("loaded.order_arithmetic", [{"id": "a", "subtotal_cents": 100, "tax_paid_cents": 5, "order_total_cents": 104}], None, 1, "a"),
            ("loaded.store_tax_rate", [{"id": "a", "tax_rate": Decimal("1.1")}], None, 1, "a"),
        ]
        for rule, records, references, count, example_id in cases:
            with self.subTest(rule=rule):
                result = audit_fixture(rule, self.source, records, reference_ids=references)
                self.assertEqual((result["rule_id"], result["rule_version"], result["outcome"], result["affected_count"]), (rule, "1", "fail", count))
                self.assertEqual(result["examples"][0]["id"], example_id)
                self.assertIn("observed", result["examples"][0])
                self.assertIn("expected", result["examples"][0])
                json.dumps(result)

    def test_pass_empty_and_historical_empty_order(self):
        order = {"id": "historical-order-with-no-items", "subtotal_cents": 100, "tax_paid_cents": 5, "order_total_cents": 105}
        result = audit_fixture("loaded.order_arithmetic", self.source, [order])
        self.assertEqual((result["outcome"], result["affected_count"]), ("pass", 0))
        empty = audit_fixture("loaded.order_arithmetic", self.source, [])
        self.assertEqual((empty["outcome"], empty["affected_count"]), ("not_applicable", None))
        self.assertEqual(summarize(self.source, [empty], [empty["rule_id"]])["overall_assessment"], "inconclusive")

    def test_determinism_and_bounded_examples(self):
        rows = [{"id": str(i), "amount": -i - 1} for i in range(10)]
        first = audit_fixture("loaded.nonnegative_amounts", self.source, rows)
        self.assertEqual(first, audit_fixture("loaded.nonnegative_amounts", self.source, list(reversed(rows))))
        self.assertEqual(first["affected_count"], 10)
        self.assertEqual(len(first["examples"]), 5)

    def test_aggregation_and_first_error(self):
        source = {"kind": "incoming_synthetic_batch", "identity": "batch"}
        good = synthetic_validation_finding(source, "valid")
        bad = synthetic_validation_finding(source, "invalid")
        error = synthetic_validation_finding(source, "unavailable")
        rule = ["synthetic.validator"]
        self.assertEqual((summarize(source, [good], rule)["status"], summarize(source, [good], rule)["overall_assessment"]), ("complete", "no_issues_found"))
        self.assertEqual((summarize(source, [bad], rule)["status"], summarize(source, [bad], rule)["overall_assessment"]), ("partial", "issues_found"))
        self.assertIsNone(bad["affected_count"])
        self.assertEqual((summarize(source, [error], rule)["status"], summarize(source, [error], rule)["overall_assessment"]), ("error", "inconclusive"))
        self.assertEqual(summarize(source, [], rule)["overall_assessment"], "inconclusive")

    def test_mixed_failure_and_missing_rule(self):
        failed = audit_fixture("loaded.nonnegative_amounts", self.source, [{"id": "a", "amount": -1}])
        result = summarize(self.source, [failed], ["loaded.nonnegative_amounts", "loaded.required_values"])
        self.assertEqual((result["status"], result["overall_assessment"]), ("partial", "issues_found"))
        with self.assertRaises(ValueError):
            summarize(self.source, [failed, failed], ["loaded.nonnegative_amounts"])
        with self.assertRaises(ValueError):
            finding("loaded.required_values", self.source, "pass", None)
        self.assertEqual(RULES["ledger.batch_counts"]["scope"], "committed_batch_ledger")

    def test_missing_references_are_unavailable(self):
        result = audit_fixture("loaded.foreign_keys", self.source, [{"id": "a", "reference_id": "x"}])
        self.assertEqual((result["outcome"], result["evidence_complete"]), ("error", False))
