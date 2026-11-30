"""Local development settings. This prototype is not approved for public exposure."""

import os
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, field_validator


class APISettings(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    host: str = "127.0.0.1"
    allowed_origins: tuple[str, ...] = ("http://localhost:5173", "http://127.0.0.1:5173")
    max_body_bytes: int = 16 * 1024
    response_wait_seconds: float = 120.0

    @field_validator("response_wait_seconds")
    @classmethod
    def validate_response_wait(cls, value):
        if not 0 < value <= 3600:
            raise ValueError("Invalid response wait deadline")
        return value

    @field_validator("allowed_origins")
    @classmethod
    def validate_origins(cls, origins):
        for origin in origins:
            parsed = urlsplit(origin)
            if (parsed.scheme not in {"http", "https"} or not parsed.hostname or "*" in origin
                    or parsed.username is not None or parsed.password is not None
                    or parsed.path or parsed.query or parsed.fragment):
                raise ValueError("Invalid CORS origin")
            try:
                parsed.port
            except ValueError as exc:
                raise ValueError("Invalid CORS origin") from exc
        return origins


def load_api_settings():
    origins = os.environ.get("API_ALLOWED_ORIGINS")
    deadline = os.environ.get("API_RESPONSE_WAIT_SECONDS")
    values = {}
    if origins is not None:
        values["allowed_origins"] = tuple(item.strip() for item in origins.split(","))
    if deadline is not None:
        values["response_wait_seconds"] = float(deadline)
    return APISettings(**values)
