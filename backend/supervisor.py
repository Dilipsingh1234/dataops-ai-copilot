"""Bounded graph execution for an already selected supervisor route."""

from typing import Any

from langgraph.graph import END, START, StateGraph

from backend.data_quality_agent import investigate_quality
from backend.pipeline_agent import investigate_failure
from backend.rag_agent import answer_documentation
from backend.supervisor_state import (
    MAX_STEPS, SupervisorState, initial_state, specialist_status,
    validate_execution, validate_route,
)
from backend.text_to_sql_agent import ask_data


class GraphState(SupervisorState):
    route_decision: dict[str, Any]
    dispatch_target: str
    prior_context: Any


def _dispatch(state):
    decision = validate_route(state, state["route_decision"])
    update = {"step_count": state["step_count"] + 1, "dispatch_target": "assemble"}
    if state["step_count"] >= MAX_STEPS or decision["status"] == "routing_error":
        update["final_response"] = {"status": "routing_error", "message": "Invalid routing decision."}
        return update
    update.update(intent=decision["intent"], plan=decision["plan"],
                  selected_specialist=decision["selected_specialist"])
    if decision["status"] != "ready":
        update["final_response"] = {"status": decision["status"],
                                    "message": decision.get("message", "No specialist was selected.")}
    else:
        update["dispatch_target"] = decision["plan"][0]
    return update


def _execute(state, specialist):
    try:
        if (not validate_execution(state) or state["plan"][len(state["executed_specialists"])] != specialist
                or state["selected_specialist"] != state["plan"][0]):
            raise ValueError("Invalid execution order")
    except (ValueError, KeyError, TypeError):
        return {"final_response": {"status": "routing_error", "message": "Invalid execution state."}}
    try:
        prior = state.get("prior_context")
        if specialist == "pipeline":
            run_id = state["run_id"]["value"] if state["run_id"] else None
            result = investigate_failure(state["question"], run_id=run_id, prior_context=prior) if prior else investigate_failure(state["question"], run_id=run_id)
        elif specialist == "text_to_sql":
            result = ask_data(state["question"], prior_context=prior) if prior else ask_data(state["question"])
        elif specialist == "rag":
            result = answer_documentation(state["question"], prior_context=prior) if prior else answer_documentation(state["question"])
        else:
            question = state["question"]
            if state["intent"] == "pipeline_and_quality":
                question = f"Inspect incoming synthetic batch {state['batch_id']['value']} for data quality problems."
                result = investigate_quality(question, batch_id=state["batch_id"]["value"], prior_context=prior) if prior else investigate_quality(question, batch_id=state["batch_id"]["value"])
            else:
                if prior:
                    batch = state['batch_id']['value'] if state['batch_id'] else None
                    result = investigate_quality(question, batch_id=batch, prior_context=prior)
                else:
                    result = investigate_quality(question, batch_id=state["batch_id"]["value"]) if state["batch_id"] else investigate_quality(question)
    except Exception:
        result = {"status": "unavailable", "message": "Specialist execution failed."}
    return {"step_count": state["step_count"] + 1,
            "executed_specialists": [*state["executed_specialists"], specialist],
            "specialist_results": {**state["specialist_results"], specialist: result}}


def _pipeline(state):
    return _execute(state, "pipeline")


def _text_to_sql(state):
    return _execute(state, "text_to_sql")


def _rag(state):
    return _execute(state, "rag")


def _data_quality(state):
    return _execute(state, "data_quality")


def _assemble(state):
    response = state["final_response"]
    if response is None:
        if state["intent"] == "pipeline_and_quality":
            results = state["specialist_results"]
            pipeline = results["pipeline"]
            quality = results["data_quality"]
            source = quality.get("audit_scope") if isinstance(quality, dict) else None
            source_matches = (isinstance(source, dict)
                              and source.get("kind") == "incoming_synthetic_batch"
                              and source.get("identity") == state["batch_id"]["value"]
                              and ("batch_id" not in source or source["batch_id"] == state["batch_id"]["value"]))
            statuses = [specialist_status(pipeline), specialist_status(quality)]
            answer = pipeline.get("answer") if isinstance(pipeline, dict) else None
            has_pipeline_evidence = isinstance(answer, dict) and bool(answer.get("observed_evidence")) and bool(answer.get("evidence_references"))
            has_quality_assessment = isinstance(quality, dict) and quality.get("audit_status") == "complete" and quality.get("overall_assessment") in {"issues_found", "no_issues_found"}
            status = "ok" if statuses == ["ok", "ok"] and source_matches and has_pipeline_evidence and has_quality_assessment else "partial"
            if all(item in {"unavailable", "error"} for item in statuses):
                status = "unavailable"
            limitations = ["The relationship between the Airflow run and the user-supplied batch has not been verified."]
            if not source_matches:
                limitations.append("The quality result does not confirm the requested incoming batch.")
            if not has_pipeline_evidence:
                limitations.append("Pipeline evidence references or observations are unavailable.")
            response = {"status": status, "sections": [
                {"specialist": "pipeline", "result": pipeline},
                {"specialist": "data_quality", "requested_source": {"kind": "incoming_synthetic_batch", **state["batch_id"]},
                 "actual_source": source, "result": quality}], "limitations": limitations}
            return {"final_response": {"question": state["question"], **response},
                    "step_count": state["step_count"] + 1}
        specialist = state["executed_specialists"][0]
        result = state["specialist_results"][specialist]
        response = {"status": specialist_status(result), "specialist": specialist,
                    "specialist_result": result}
        if isinstance(result, dict) and "token_usage" in result:
            response["token_usage"] = result["token_usage"]
        if isinstance(result, dict) and "usage" in result:
            response["usage"] = result["usage"]
    return {"final_response": {"question": state["question"], **response},
            "step_count": state["step_count"] + 1}


def _build_graph():
    graph = StateGraph(GraphState)
    graph.add_node("dispatch", _dispatch)
    graph.add_node("pipeline", _pipeline)
    graph.add_node("text_to_sql", _text_to_sql)
    graph.add_node("rag", _rag)
    graph.add_node("data_quality", _data_quality)
    graph.add_node("assemble", _assemble)
    graph.add_edge(START, "dispatch")
    graph.add_conditional_edges("dispatch", lambda state: state["dispatch_target"],
                                {name: name for name in ("pipeline", "text_to_sql", "rag", "data_quality", "assemble")})
    graph.add_conditional_edges("pipeline", lambda state: "data_quality" if state["final_response"] is None and state["plan"] == ["pipeline", "data_quality"] else "assemble",
                                {"data_quality": "data_quality", "assemble": "assemble"})
    for name in ("text_to_sql", "rag", "data_quality"):
        graph.add_edge(name, "assemble")
    graph.add_edge("assemble", END)
    return graph.compile()


_GRAPH = _build_graph()
GRAPH_RECURSION_LIMIT = 5


def run_supervisor(question, route_decision, *, run_id=None, batch_id=None, prior_context=None):
    """Execute an approved route and return unchanged specialist results."""
    try:
        state = initial_state(question, run_id=run_id, batch_id=batch_id)
    except ValueError:
        return {"status": "routing_error", "message": "Invalid question or identifier."}
    state["route_decision"] = route_decision
    state["prior_context"] = prior_context
    try:
        result = _GRAPH.invoke(state, config={"recursion_limit": GRAPH_RECURSION_LIMIT})
    except Exception:
        return {"status": "routing_error", "question": question, "message": "Supervisor execution failed."}
    return result["final_response"]
