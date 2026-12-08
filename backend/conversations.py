"""Authenticated local conversation metadata and read-only message history."""

import base64
import json
import os
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

from dotenv import dotenv_values
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
import psycopg
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, JsonValue, field_validator

from backend.session_auth import require_csrf, require_session

router = APIRouter(prefix="/api/conversations")
MAX_RESPONSE_BYTES = 256 * 1024
ROOT = Path(__file__).resolve().parents[1]


class ConversationTitle(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str

    @field_validator("title")
    @classmethod
    def valid_title(cls, value):
        if not value.strip() or len(value) > 120 or len(value.encode("utf-8")) > 480 or "\x00" in value:
            raise ValueError("Invalid title")
        return value


class NewConversation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str = "New conversation"

    @field_validator("title")
    @classmethod
    def valid_title(cls, value):
        return ConversationTitle.valid_title(value)


class ConversationMetadata(BaseModel):
    conversation_id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


class ConversationPage(BaseModel):
    items: list[ConversationMetadata]
    next_cursor: str | None


class ConversationMessage(BaseModel):
    message_id: UUID
    sequence: int
    role: str
    content: str
    status: str
    evidence: dict[str, JsonValue] | None
    context_data: dict[str, JsonValue] | None
    created_at: datetime
    updated_at: datetime


class MessagePage(BaseModel):
    items: list[ConversationMessage]
    next_cursor: str | None


def _connect():
    local = dotenv_values(ROOT / ".env")
    def setting(name, default=None):
        value, environment = local.get(name), os.environ.get(name)
        if value and environment and value != environment:
            raise ValueError("Conflicting configuration")
        return environment or value or default
    password, database = setting("CONVERSATION_APP_PASSWORD"), setting("POSTGRES_DB")
    if not password or not database:
        raise ValueError("Missing configuration")
    return psycopg.connect(host=setting("POSTGRES_HOST", "127.0.0.1"),
                           port=int(setting("POSTGRES_PORT", "5432")), dbname=database,
                           user="conversation_app", password=password, connect_timeout=5,
                           options="-c statement_timeout=5000", row_factory=dict_row)


def _cursor_encode(data):
    return base64.urlsafe_b64encode(json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode()).decode().rstrip("=")


def _cursor_decode(value, kind):
    if value is None:
        return None
    try:
        if not 1 <= len(value) <= 1024 or not all(c.isascii() and (c.isalnum() or c in "-_") for c in value):
            raise ValueError
        data = json.loads(base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True))
        if not isinstance(data, dict) or data.get("kind") != kind:
            raise ValueError
        if kind == "conversations":
            if (set(data) != {"kind", "time", "id", "search"} or not isinstance(data["search"], str)
                    or not isinstance(data["time"], str) or not isinstance(data["id"], str)):
                raise ValueError
            timestamp = datetime.fromisoformat(data["time"])
            if timestamp.tzinfo is None:
                raise ValueError
            data["time"], data["id"] = timestamp, UUID(data["id"])
        else:
            if (set(data) != {"kind", "id", "sequence"} or not isinstance(data["id"], str)
                    or type(data["sequence"]) is not int or not 0 < data["sequence"] <= 9223372036854775807):
                raise ValueError
            data["id"] = UUID(data["id"])
        return data
    except (ValueError, TypeError, KeyError, UnicodeError, OverflowError):
        raise HTTPException(status_code=422, detail="Invalid cursor") from None


def _database_error():
    return HTTPException(status_code=503, detail="Conversation storage unavailable")


def _not_found():
    return HTTPException(status_code=404, detail="Conversation not found")


@router.post("", status_code=201, response_model=ConversationMetadata)
def create_conversation(body: NewConversation, owner: str = Depends(require_csrf)):
    try:
        with _connect() as conn:
            row = conn.execute("""INSERT INTO public.conversations (conversation_id,owner_id,title)
                VALUES (%s,%s,%s) RETURNING conversation_id,title,created_at,updated_at""",
                (uuid4(), owner, body.title)).fetchone()
        return jsonable_encoder(row)
    except (psycopg.Error, OSError, ValueError, KeyError):
        raise _database_error() from None


@router.get("", response_model=ConversationPage)
def list_conversations(limit: int = Query(20, ge=1, le=50), cursor: str | None = Query(None, max_length=1024),
                       search: str = Query("", max_length=120), owner: str = Depends(require_session)):
    if "\x00" in search or len(search.encode("utf-8")) > 480:
        raise HTTPException(status_code=422, detail="Invalid search")
    position = _cursor_decode(cursor, "conversations")
    if position and position["search"] != search:
        raise HTTPException(status_code=422, detail="Invalid cursor")
    escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    try:
        with _connect() as conn:
            rows = conn.execute("""SELECT conversation_id,title,created_at,updated_at FROM public.conversations
                WHERE owner_id=%s AND title ILIKE %s ESCAPE E'\\\\'
                AND (%s::timestamptz IS NULL OR (updated_at,conversation_id) < (%s,%s::uuid))
                ORDER BY updated_at DESC,conversation_id DESC LIMIT %s""",
                (owner, "%" + escaped + "%", position["time"] if position else None,
                 position["time"] if position else None, position["id"] if position else None, limit + 1)).fetchall()
        page = rows[:limit]
        next_cursor = None
        if len(rows) > limit:
            last = page[-1]
            next_cursor = _cursor_encode({"kind": "conversations", "time": last["updated_at"].isoformat(),
                                          "id": str(last["conversation_id"]), "search": search})
        return {"items": jsonable_encoder(page), "next_cursor": next_cursor}
    except (psycopg.Error, OSError, ValueError, KeyError):
        raise _database_error() from None


@router.get("/{conversation_id}", response_model=ConversationMetadata)
def get_conversation(conversation_id: UUID, owner: str = Depends(require_session)):
    try:
        with _connect() as conn:
            row = conn.execute("SELECT conversation_id,title,created_at,updated_at FROM public.conversations WHERE conversation_id=%s AND owner_id=%s", (conversation_id, owner)).fetchone()
        if row is None:
            raise _not_found()
        return jsonable_encoder(row)
    except (psycopg.Error, OSError, ValueError, KeyError):
        raise _database_error() from None


@router.patch("/{conversation_id}", response_model=ConversationMetadata)
def rename_conversation(conversation_id: UUID, body: ConversationTitle, owner: str = Depends(require_csrf)):
    try:
        with _connect() as conn:
            row = conn.execute("""UPDATE public.conversations SET title=%s,updated_at=CURRENT_TIMESTAMP
                WHERE conversation_id=%s AND owner_id=%s RETURNING conversation_id,title,created_at,updated_at""",
                (body.title, conversation_id, owner)).fetchone()
        if row is None:
            raise _not_found()
        return jsonable_encoder(row)
    except (psycopg.Error, OSError, ValueError, KeyError):
        raise _database_error() from None


@router.delete("/{conversation_id}")
def delete_conversation(conversation_id: UUID, owner: str = Depends(require_csrf)):
    try:
        with _connect() as conn:
            row = conn.execute("SELECT conversation_id FROM public.conversations WHERE conversation_id=%s AND owner_id=%s FOR UPDATE", (conversation_id, owner)).fetchone()
            if row is None:
                raise _not_found()
            deleted = conn.execute("SELECT public.delete_conversation_safely(%s) AS deleted", (conversation_id,)).fetchone()
            if not deleted["deleted"]:
                raise _not_found()
        return {"status": "deleted"}
    except psycopg.errors.ObjectNotInPrerequisiteState:
        raise HTTPException(status_code=409, detail="Conversation has unresolved work") from None
    except (psycopg.Error, OSError, ValueError, KeyError):
        raise _database_error() from None


@router.get("/{conversation_id}/messages", response_model=MessagePage)
def list_messages(conversation_id: UUID, limit: int = Query(20, ge=1, le=50),
                  cursor: str | None = Query(None, max_length=1024), owner: str = Depends(require_session)):
    position = _cursor_decode(cursor, "messages")
    if position and position["id"] != conversation_id:
        raise HTTPException(status_code=422, detail="Invalid cursor")
    try:
        with _connect() as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            if conn.execute("SELECT 1 FROM public.conversations WHERE conversation_id=%s AND owner_id=%s", (conversation_id, owner)).fetchone() is None:
                raise _not_found()
            rows = conn.execute("""SELECT m.message_id,m.sequence,m.role,m.content,m.status,m.evidence,m.context_data,m.created_at,m.updated_at
                FROM public.conversation_messages m JOIN public.conversations c ON c.conversation_id=m.conversation_id
                WHERE c.owner_id=%s AND c.conversation_id=%s AND m.sequence>%s ORDER BY m.sequence LIMIT %s""",
                (owner, conversation_id, position["sequence"] if position else 0, limit + 1)).fetchall()
        items = []
        for row in rows[:limit]:
            candidate = jsonable_encoder(items + [row])
            continuation = _cursor_encode({"kind": "messages", "id": str(conversation_id), "sequence": row["sequence"]})
            if len(JSONResponse({"items": candidate, "next_cursor": continuation}).body) > MAX_RESPONSE_BYTES:
                if not items:
                    raise HTTPException(status_code=413, detail="Stored message exceeds response limit")
                break
            items.append(row)
        next_cursor = None
        if len(items) < len(rows):
            next_cursor = _cursor_encode({"kind": "messages", "id": str(conversation_id), "sequence": items[-1]["sequence"]})
        return {"items": jsonable_encoder(items), "next_cursor": next_cursor}
    except (psycopg.Error, OSError, ValueError, KeyError):
        raise _database_error() from None
