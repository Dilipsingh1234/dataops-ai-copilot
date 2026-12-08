"""Typed state and model-independent routing checks for the future supervisor."""

import re
from typing import Any, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, ValidationError


Intent = Literal["analytics", "pipeline", "documentation", "data_quality", "pipeline_and_quality", "general", "clarification", "unsupported"]
Specialist = Literal["text_to_sql", "pipeline", "rag", "data_quality"]
MAX_QUESTION_LENGTH = 2000
MAX_RUN_ID_LENGTH = 250
MAX_SPECIALISTS = 2
MAX_STEPS = 5
ROUTE_PLANS = {
    "analytics": ("text_to_sql",),
    "pipeline": ("pipeline",),
    "documentation": ("rag",),
    "data_quality": ("data_quality",),
    "pipeline_and_quality": ("pipeline", "data_quality"),
    "general": (),
    "clarification": (),
    "unsupported": (),
}


class UserIdentifier(TypedDict):
    value: str
    provenance: Literal["user"]


class SupervisorState(TypedDict):
    question: str
    intent: Intent
    selected_specialist: Specialist | None
    plan: list[Specialist]
    run_id: UserIdentifier | None
    batch_id: UserIdentifier | None
    executed_specialists: list[Specialist]
    specialist_results: dict[str, Any]
    evidence_references: list[dict[str, Any]]
    errors: list[str]
    limitations: list[str]
    model_usage: dict[str, int]
    step_count: int
    final_response: dict[str, Any] | None


class RouterOutput(BaseModel):
    """Strict model-facing schema; identifiers are supplied separately by the user."""

    model_config = ConfigDict(extra="forbid", strict=True)
    intent: Intent
    plan: list[Specialist]
    referenced_batch_id: str | None = None


def initial_state(question, *, run_id=None, batch_id=None):
    """Validate user input and retain explicitly supplied identifier provenance."""
    if not isinstance(question, str) or not question.strip() or len(question) > MAX_QUESTION_LENGTH:
        raise ValueError("Invalid question")
    if run_id is not None and (not isinstance(run_id, str) or not run_id.strip() or len(run_id) > MAX_RUN_ID_LENGTH):
        raise ValueError("Invalid run ID")
    if batch_id is not None and (not isinstance(batch_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", batch_id)):
        raise ValueError("Invalid batch ID")
    return SupervisorState(question=question, intent="clarification", selected_specialist=None, plan=[],
                           run_id={"value": run_id, "provenance": "user"} if run_id is not None else None,
                           batch_id={"value": batch_id, "provenance": "user"} if batch_id is not None else None,
                           executed_specialists=[], specialist_results={}, evidence_references=[], errors=[],
                           limitations=[], model_usage={"model_requests": 0, "input_tokens": 0, "output_tokens": 0},
                           step_count=0, final_response=None)


def validate_route(state, router_output):
    """Return a validated route decision or a safe routing failure."""
    try:
        decision = RouterOutput.model_validate(router_output)
    except ValidationError:
        return {"status": "routing_error", "intent": None, "selected_specialist": None, "plan": []}
    if len(decision.plan) > MAX_SPECIALISTS or tuple(decision.plan) != ROUTE_PLANS[decision.intent]:
        return {"status": "routing_error", "intent": None, "selected_specialist": None, "plan": []}
    batch = state["batch_id"]
    if decision.intent == "pipeline_and_quality" and (not isinstance(batch, dict)
            or batch.get("provenance") != "user" or not isinstance(batch.get("value"), str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", batch["value"])):
        return {"status": "clarification_required", "intent": "clarification", "selected_specialist": None,
                "plan": [], "message": "Provide the incoming batch ID for the quality investigation."}
    status = "clarification_required" if decision.intent == "clarification" else "unsupported" if decision.intent == "unsupported" else "ready"
    return {"status": status, "intent": decision.intent,
            "selected_specialist": decision.plan[0] if decision.plan else None, "plan": list(decision.plan)}


def validate_execution(state):
    """Validate graph progress before a future node executes."""
    intent, plan, executed, steps = state["intent"], state["plan"], state["executed_specialists"], state["step_count"]
    batch = state["batch_id"]
    if (intent not in ROUTE_PLANS or not isinstance(plan, list) or tuple(plan) != ROUTE_PLANS[intent]
            or not isinstance(executed, list) or len(executed) > MAX_SPECIALISTS
            or executed != plan[:len(executed)] or type(steps) is not int or not 0 <= steps <= MAX_STEPS
            or steps < len(executed) or (intent == "pipeline_and_quality" and
                (not isinstance(batch, dict) or batch.get("provenance") != "user"
                 or not isinstance(batch.get("value"), str)
                 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", batch["value"])) )):
        raise ValueError("Invalid supervisor execution state")
    if steps >= MAX_STEPS or len(executed) >= len(plan):
        return False
    return True


def specialist_status(result):
    """Conservatively classify a specialist result without changing its contents."""
    if not isinstance(result, dict):
        return "error"
    status = result.get("status")
    if status in {"error", "unavailable", "invalid_question"}:
        return "unavailable"
    if status == "clarification_required":
        return "clarification_required"
    if status in {"partial", "findings_only", "insufficient_evidence"}:
        return "partial"
    if status != "ok":
        return "error"
    answer = result.get("answer")
    pipeline_partial = isinstance(answer, dict) and str(answer.get("evidence_limitations", "")).startswith("Evidence is partial.")
    if (result.get("audit_status") in {"partial", "error"} or result.get("overall_assessment") == "inconclusive"
            or result.get("truncated") is True or pipeline_partial):
        return "partial"
    return "ok"
