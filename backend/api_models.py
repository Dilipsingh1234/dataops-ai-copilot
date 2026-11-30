"""Contracts for the local copilot API."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from backend.supervisor_state import initial_state


class CopilotQueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    api_version: Literal["1"]
    question: str
    run_id: str | None = None
    batch_id: str | None = None

    @model_validator(mode="after")
    def validate_supervisor_inputs(self):
        initial_state(self.question, run_id=self.run_id, batch_id=self.batch_id)
        return self


class CopilotQueryResponse(BaseModel):
    """Outer envelope for the future endpoint; result contains original JSON evidence."""

    model_config = ConfigDict(extra="forbid", strict=True)

    api_version: Literal["1"] = "1"
    request_id: str
    status: str
    selected_intent: str | None = None
    executed_specialists: list[str] = Field(default_factory=list)
    result: JsonValue
    errors: list[JsonValue] = Field(default_factory=list)
    limitations: list[JsonValue] = Field(default_factory=list)
    model_usage: JsonValue = None
