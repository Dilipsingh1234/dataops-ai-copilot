"""Tests for the bounded supervisor state and routing contract."""

import unittest

from backend.supervisor_state import MAX_STEPS, ROUTE_PLANS, initial_state, specialist_status, validate_execution, validate_route


class SupervisorStateTest(unittest.TestCase):
    def test_route_mappings(self):
        state = initial_state("Question", batch_id="batch-1")
        for intent, plan in ROUTE_PLANS.items():
            result = validate_route(state, {"intent": intent, "plan": list(plan)})
            self.assertEqual(result["plan"], list(plan))
            self.assertEqual(result["status"], "clarification_required" if intent == "clarification" else "unsupported" if intent == "unsupported" else "ready")

    def test_user_identifiers_and_missing_batch(self):
        state = initial_state("  Question  ", run_id="manual__2026-01-01T00:00:00+00:00")
        self.assertEqual(state["question"], "  Question  ")
        self.assertEqual(state["run_id"]["provenance"], "user")
        self.assertIsNone(state["batch_id"])
        result = validate_route(state, {"intent": "pipeline_and_quality", "plan": ["pipeline", "data_quality"]})
        self.assertEqual(result["status"], "clarification_required")
        state["batch_id"] = {"value": "batch", "provenance": "model"}
        self.assertEqual(validate_route(state, {"intent": "pipeline_and_quality", "plan": ["pipeline", "data_quality"]})["status"], "clarification_required")
        self.assertEqual(initial_state("Q", batch_id="batch-1")["batch_id"], {"value": "batch-1", "provenance": "user"})

    def test_invalid_input(self):
        for kwargs in ({"question": ""}, {"question": "x" * 2001}, {"question": "Q", "run_id": " "},
                       {"question": "Q", "run_id": "x" * 251}, {"question": "Q", "batch_id": "../bad"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                initial_state(**kwargs)

    def test_malformed_and_disallowed_routes(self):
        state = initial_state("Q", batch_id="sample")
        cases = [None, {}, {"intent": "invented", "plan": []}, {"intent": "analytics", "plan": ["shell"]},
                 {"intent": "pipeline_and_quality", "plan": ["data_quality", "pipeline"]},
                 {"intent": "pipeline", "plan": ["pipeline", "pipeline"]},
                 {"intent": "pipeline", "plan": ["pipeline", "rag", "data_quality"]},
                 {"intent": "analytics", "plan": ["text_to_sql"], "batch_id": "model-value"}]
        for case in cases:
            with self.subTest(case=case):
                self.assertEqual(validate_route(state, case)["status"], "routing_error")

    def test_execution_bounds_and_original_result(self):
        state = initial_state("Q", batch_id="sample")
        state.update(intent="pipeline_and_quality", plan=["pipeline", "data_quality"], selected_specialist="pipeline")
        self.assertTrue(validate_execution(state))
        original = {"status": "ok", "audit_status": "partial", "overall_assessment": "issues_found"}
        state["specialist_results"]["data_quality"] = original
        self.assertIs(state["specialist_results"]["data_quality"], original)
        self.assertEqual(specialist_status(original), "partial")
        state.update(executed_specialists=["pipeline"], step_count=1)
        self.assertTrue(validate_execution(state))
        state["step_count"] = MAX_STEPS
        self.assertFalse(validate_execution(state))
        for changes in ({"step_count": MAX_STEPS + 1}, {"executed_specialists": ["data_quality"]},
                        {"executed_specialists": ["pipeline", "pipeline"]}, {"batch_id": {"value": "x", "provenance": "model"}}):
            bad = {**state, "step_count": 1, "executed_specialists": ["pipeline"], **changes}
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_execution(bad)

    def test_specialist_errors_and_inconclusive_never_ok(self):
        for result in ({"status": "ok", "audit_status": "error", "overall_assessment": "inconclusive"},
                       {"status": "ok", "audit_status": "partial", "overall_assessment": "issues_found"},
                       {"status": "ok", "overall_assessment": "inconclusive"}, {"status": "findings_only"},
                       {"status": "ok", "truncated": True},
                       {"status": "ok", "answer": {"evidence_limitations": "Evidence is partial. Logs truncated."}}):
            self.assertEqual(specialist_status(result), "partial")
        self.assertEqual(specialist_status({"status": "unavailable"}), "unavailable")
        self.assertEqual(specialist_status({"status": "ok", "audit_status": "complete", "overall_assessment": "issues_found"}), "ok")
