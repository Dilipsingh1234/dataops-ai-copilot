import unittest
from unittest.mock import patch

from langgraph.errors import GraphRecursionError

from backend import supervisor
from backend.supervisor_state import initial_state


class SupervisorTests(unittest.TestCase):
    def test_single_routes_preserve_results_and_only_call_selected_specialist(self):
        cases = [
            ("analytics", "text_to_sql", "ask_data", {"status": "ok", "rows": [[12]], "executed_sql": "SELECT 12"}),
            ("pipeline", "pipeline", "investigate_failure", {"status": "ok", "evidence": [{"task_id": "validate_batch"}]}),
            ("documentation", "rag", "answer_documentation", {"status": "ok", "citations": [{"source": "doc"}], "completeness": "not_assessed"}),
            ("data_quality", "data_quality", "investigate_quality", {"status": "ok", "audit_status": "partial", "overall_assessment": "issues_found", "findings": [1]}),
        ]
        for intent, specialist, function, result in cases:
            with self.subTest(intent=intent), patch.multiple(
                supervisor, ask_data=unittest.mock.DEFAULT, investigate_failure=unittest.mock.DEFAULT,
                answer_documentation=unittest.mock.DEFAULT, investigate_quality=unittest.mock.DEFAULT
            ) as mocks:
                mocks[function].return_value = result
                response = supervisor.run_supervisor("Question?", {"intent": intent, "plan": [specialist]}, run_id="run-1")
                self.assertEqual(response["specialist_result"], result)
                self.assertEqual(response["status"], "partial" if intent == "data_quality" else "ok")
                self.assertNotIn("token_usage", response)
                mocks[function].assert_called_once()
                for other in set(mocks) - {function}:
                    mocks[other].assert_not_called()
                if intent == "pipeline":
                    mocks[function].assert_called_once_with("Question?", run_id="run-1")

    def test_non_execution_routes(self):
        cases = [
            ({"intent": "clarification", "plan": []}, None, "clarification_required"),
            ({"intent": "unsupported", "plan": []}, None, "unsupported"),
            ({"intent": "pipeline_and_quality", "plan": ["pipeline", "data_quality"]}, None, "clarification_required"),
            ({"intent": "pipeline", "plan": ["rag"]}, None, "routing_error"),
            ({"intent": "analytics", "plan": ["text_to_sql"], "sql": "DROP"}, None, "routing_error"),
            (None, None, "routing_error"),
        ]
        with patch.object(supervisor, "investigate_failure") as pipeline, patch.object(supervisor, "ask_data") as sql, patch.object(supervisor, "answer_documentation") as rag, patch.object(supervisor, "investigate_quality") as quality:
            for route, batch, expected in cases:
                with self.subTest(route=route):
                    self.assertEqual(supervisor.run_supervisor("Question?", route, batch_id=batch)["status"], expected)
            for mock in (pipeline, sql, rag, quality):
                mock.assert_not_called()

    def test_specialist_failure_and_usage(self):
        route = {"intent": "analytics", "plan": ["text_to_sql"]}
        with patch.object(supervisor, "ask_data", side_effect=RuntimeError("secret password")):
            response = supervisor.run_supervisor("Question?", route)
        self.assertEqual(response["status"], "unavailable")
        self.assertNotIn("secret", str(response))
        with patch.object(supervisor, "ask_data", return_value={"status": "ok", "token_usage": {"input_tokens": 3}}):
            self.assertEqual(supervisor.run_supervisor("Question?", route)["token_usage"], {"input_tokens": 3})
        with patch.object(supervisor, "ask_data", return_value={"status": "unavailable"}):
            self.assertEqual(supervisor.run_supervisor("Question?", route)["status"], "unavailable")

    def test_runtime_execution_limits(self):
        state = initial_state("Question?")
        state.update(intent="analytics", plan=["text_to_sql"], selected_specialist="text_to_sql", step_count=5)
        with patch.object(supervisor, "ask_data") as sql:
            self.assertEqual(supervisor._execute(state, "text_to_sql")["final_response"]["status"], "routing_error")
            state.update(step_count=1, executed_specialists=["text_to_sql"])
            self.assertEqual(supervisor._execute(state, "text_to_sql")["final_response"]["status"], "routing_error")
            sql.assert_not_called()

    def test_real_graph_recursion_limit(self):
        state = initial_state("Question?")
        state["route_decision"] = {"intent": "clarification", "plan": []}
        with self.assertRaises(GraphRecursionError):
            supervisor._GRAPH.invoke(state, config={"recursion_limit": 1})

    def test_invalid_identifiers(self):
        result = supervisor.run_supervisor("Question?", {"intent": "pipeline", "plan": ["pipeline"]}, batch_id="../secret")
        self.assertEqual(result["status"], "routing_error")

    def test_two_specialists_run_once_in_order_and_preserve_evidence(self):
        route = {"intent": "pipeline_and_quality", "plan": ["pipeline", "data_quality"]}
        calls = []
        pipeline_result = {"status": "ok", "answer": {"task_id": "validate_batch", "attempt": 1}, "usage": {"input_tokens": 4}}
        quality_result = {"status": "ok", "audit_scope": {"kind": "incoming_synthetic_batch", "identity": "batch-1"},
                          "audit_status": "partial", "overall_assessment": "issues_found",
                          "deterministic_findings": [{"affected_count": None, "rule_id": "synthetic.validation"}]}
        def pipeline(question, *, run_id):
            calls.append(("pipeline", question, run_id))
            return pipeline_result
        def quality(question, *, batch_id):
            calls.append(("data_quality", question, batch_id))
            return quality_result
        with patch.object(supervisor, "investigate_failure", side_effect=pipeline), patch.object(supervisor, "investigate_quality", side_effect=quality), patch.object(supervisor, "ask_data") as sql, patch.object(supervisor, "answer_documentation") as rag:
            result = supervisor.run_supervisor("Why did the run fail?", route, run_id="manual__1", batch_id="batch-1")
        self.assertEqual([call[0] for call in calls], ["pipeline", "data_quality"])
        self.assertEqual(calls[0][2], "manual__1")
        self.assertEqual(calls[1][1], "Inspect incoming synthetic batch batch-1 for data quality problems.")
        self.assertEqual(calls[1][2], "batch-1")
        self.assertEqual(result["question"], "Why did the run fail?")
        self.assertEqual(result["status"], "partial")
        self.assertEqual([section["result"] for section in result["sections"]], [pipeline_result, quality_result])
        self.assertEqual(result["sections"][1]["requested_source"], {"kind": "incoming_synthetic_batch", "value": "batch-1", "provenance": "user"})
        self.assertEqual(result["sections"][1]["actual_source"], quality_result["audit_scope"])
        self.assertIn("has not been verified", result["limitations"][0])
        sql.assert_not_called()
        rag.assert_not_called()

    def test_multi_route_failures_and_source_mismatch(self):
        route = {"intent": "pipeline_and_quality", "plan": ["pipeline", "data_quality"]}
        valid_quality = {"status": "ok", "audit_scope": {"kind": "incoming_synthetic_batch", "identity": "batch-1"},
                         "audit_status": "complete", "overall_assessment": "no_issues_found"}
        valid_pipeline = {"status": "ok", "answer": {"observed_evidence": ["failure"], "evidence_references": [{"run_id": "run-1"}]}}
        cases = [
            ({"status": "unavailable"}, valid_quality, "partial"),
            ({"status": "ok"}, {"status": "unavailable"}, "partial"),
            ({"status": "unavailable"}, {"status": "error"}, "unavailable"),
            ({"status": "ok"}, {"status": "ok", "audit_scope": {"kind": "incoming_synthetic_batch", "identity": "other"}}, "partial"),
            ({"status": "ok"}, valid_quality, "partial"),
            (valid_pipeline, valid_quality, "ok"),
        ]
        for pipeline, quality, expected in cases:
            with self.subTest(expected=expected, quality=quality), patch.object(supervisor, "investigate_failure", return_value=pipeline), patch.object(supervisor, "investigate_quality", return_value=quality):
                result = supervisor.run_supervisor("Question?", route, batch_id="batch-1")
                self.assertEqual(result["status"], expected)
                self.assertEqual(result["sections"][0]["result"], pipeline)
                self.assertEqual(result["sections"][1]["result"], quality)
        with patch.object(supervisor, "investigate_failure", side_effect=RuntimeError("secret")), patch.object(supervisor, "investigate_quality", return_value=valid_quality) as quality:
            result = supervisor.run_supervisor("Question?", route, batch_id="batch-1")
            self.assertEqual(result["status"], "partial")
            self.assertNotIn("secret", str(result))
            quality.assert_called_once()
        with patch.object(supervisor, "investigate_failure", return_value={"status": "ok", "answer": {"run_id": "run-1"}}), patch.object(supervisor, "investigate_quality", side_effect=RuntimeError("secret")):
            result = supervisor.run_supervisor("Question?", route, batch_id="batch-1")
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["sections"][0]["result"]["answer"]["run_id"], "run-1")
            self.assertNotIn("secret", str(result))

    def test_two_specialist_identifiers_and_provenance(self):
        route = {"intent": "pipeline_and_quality", "plan": ["pipeline", "data_quality"]}
        for kwargs, status in (({"run_id": "run-1"}, "clarification_required"),
                               ({"batch_id": "../bad"}, "routing_error"),
                               ({"batch_id": "batch-1", "run_id": " "}, "routing_error")):
            with self.subTest(kwargs=kwargs), patch.object(supervisor, "investigate_failure") as pipeline, patch.object(supervisor, "investigate_quality") as quality:
                self.assertEqual(supervisor.run_supervisor("Question?", route, **kwargs)["status"], status)
                pipeline.assert_not_called()
                quality.assert_not_called()
        state = initial_state("Question?", batch_id="batch-1")
        state.update(intent="pipeline_and_quality", plan=["pipeline", "data_quality"], selected_specialist="pipeline", step_count=1,
                     batch_id={"value": "batch-1", "provenance": "model"})
        with patch.object(supervisor, "investigate_failure") as pipeline:
            self.assertEqual(supervisor._execute(state, "pipeline")["final_response"]["status"], "routing_error")
            pipeline.assert_not_called()

    def test_quality_node_cannot_run_before_pipeline(self):
        state = initial_state("Question?", batch_id="batch-1")
        state.update(intent="pipeline_and_quality", plan=["pipeline", "data_quality"], selected_specialist="pipeline", step_count=1)
        with patch.object(supervisor, "investigate_quality") as quality:
            self.assertEqual(supervisor._execute(state, "data_quality")["final_response"]["status"], "routing_error")
            quality.assert_not_called()

    def test_source_identity_allows_fingerprint_and_rejects_mismatches(self):
        route = {"intent": "pipeline_and_quality", "plan": ["pipeline", "data_quality"]}
        pipeline = {"status": "ok", "answer": {"observed_evidence": ["failure"], "evidence_references": [{"run_id": "run-1"}]}}
        cases = [({"kind": "incoming_synthetic_batch", "identity": "batch-1", "fingerprint": "abc"}, True),
                 ({"kind": "incoming_synthetic_batch", "identity": "wrong"}, False),
                 ({"kind": "other", "identity": "batch-1"}, False),
                 ({"kind": "incoming_synthetic_batch"}, False),
                 ({"kind": "incoming_synthetic_batch", "identity": "batch-1", "batch_id": "other"}, False),
                 ("invalid", False), (None, False)]
        for source, matches in cases:
            quality = {"status": "ok", "audit_status": "complete", "overall_assessment": "no_issues_found", "audit_scope": source}
            with self.subTest(source=source), patch.object(supervisor, "investigate_failure", return_value=pipeline), patch.object(supervisor, "investigate_quality", return_value=quality):
                result = supervisor.run_supervisor("Question?", route, batch_id="batch-1")
                self.assertEqual(result["status"], "ok" if matches else "partial")
                self.assertEqual(result["sections"][1]["actual_source"], source)
                self.assertEqual(result["sections"][1]["result"], quality)
                self.assertIn("has not been verified", result["limitations"][0])


if __name__ == "__main__":
    unittest.main()
