import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import math
from threading import Event, Lock
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from backend.api_config import load_api_settings
from backend.api_models import CopilotQueryRequest, CopilotQueryResponse
from backend.database import check_database
from backend.supervisor_router import ask_copilot


class BodyLimitMiddleware:
    """Bound the bytes received before handing a request body to FastAPI."""

    def __init__(self, app, max_bytes):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        chunks = []
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > self.max_bytes:
                await JSONResponse(status_code=413, content={"detail": "Request body too large"})(scope, receive, send)
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


settings = load_api_settings()
app = FastAPI(openapi_url=None)
app.add_middleware(BodyLimitMiddleware, max_bytes=settings.max_body_bytes)
app.add_middleware(CORSMiddleware, allow_origins=list(settings.allowed_origins),
                   allow_methods=["GET", "POST"], allow_headers=["Content-Type"])

# Reject complete envelopes over 256 KiB instead of truncating specialist evidence.
MAX_RESPONSE_BYTES = 256 * 1024
# One process-wide slot. The worker thread owns it until completion, even if the
# requesting task is cancelled. Separate API processes each have their own slot.
SUPERVISOR_SLOT = Lock()
SUPERVISOR_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="copilot")
DOMAIN_STATUSES = {"ok", "partial", "unavailable", "unsupported", "clarification_required",
                   "routing_error", "error", "inconclusive", "findings_only", "insufficient_evidence"}


def _strict_json(value):
    if value is None or type(value) in (str, bool, int):
        return True
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is list:
        return all(_strict_json(item) for item in value)
    if type(value) is dict:
        return all(type(key) is str and _strict_json(item) for key, item in value.items())
    return False


@app.post("/api/copilot/query")
async def copilot_query(body: CopilotQueryRequest):
    request_id = str(uuid4())
    try:
        submission_finished = Event()
    except Exception:
        return JSONResponse(status_code=500, content={"detail": "Internal server error", "request_id": request_id})
    if not SUPERVISOR_SLOT.acquire(blocking=False):
        return JSONResponse(status_code=429, content={"detail": "Service busy", "request_id": request_id})
    try:
        submitted = False

        def investigate():
            # A failed submit can leave a callable queued. It must never run
            # the supervisor unless the caller received a future successfully.
            submission_finished.wait()
            if not submitted:
                return None
            return ask_copilot(body.question, run_id=body.run_id, batch_id=body.batch_id)

        try:
            future = SUPERVISOR_EXECUTOR.submit(investigate)
        except BaseException:
            submission_finished.set()
            SUPERVISOR_SLOT.release()
            raise
        submitted = True
        submission_finished.set()

        # The concurrent future finishes only after work exits or cancellation
        # succeeds before execution. Its callback owns the single slot release.
        future.add_done_callback(lambda completed: SUPERVISOR_SLOT.release())
        worker = asyncio.wrap_future(future)

        def consume_exception(task):
            if not task.cancelled():
                task.exception()

        worker.add_done_callback(consume_exception)
        # Waiting does not cancel the future when the request times out or is cancelled.
        done, _ = await asyncio.wait({worker}, timeout=settings.response_wait_seconds)
        if not done:
            return JSONResponse(status_code=504, content={"detail": "Request timed out", "request_id": request_id})
        result = worker.result()
        if (type(result) is not dict or type(result.get("status")) is not str
                or result["status"] not in DOMAIN_STATUSES or not _strict_json(result)):
            raise ValueError("Invalid supervisor result")
        usage = {"router": result["router_usage"]} if "router_usage" in result else None
        response = CopilotQueryResponse(request_id=request_id, status=result["status"],
                                        result=result, model_usage=usage)
        payload = json.dumps(response.model_dump(), ensure_ascii=False, allow_nan=False,
                             separators=(",", ":")).encode("utf-8")
        if len(payload) > MAX_RESPONSE_BYTES:
            raise ValueError("Supervisor response too large")
        return JSONResponse(content=response.model_dump())
    except Exception:
        return JSONResponse(status_code=500, content={"detail": "Internal server error", "request_id": request_id})


@app.exception_handler(RequestValidationError)
async def request_validation_error(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={"detail": "Invalid request"})


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/db")
def database_health() -> dict[str, str]:
    try:
        healthy = check_database()
    except SQLAlchemyError:
        healthy = False

    if not healthy:
        raise HTTPException(status_code=503, detail="Database unavailable")

    return {"database": "ok"}
