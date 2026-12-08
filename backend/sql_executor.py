"""Execute validated SQL using the dedicated read-only PostgreSQL account."""

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from dotenv import dotenv_values
from sqlalchemy import URL, create_engine
from sqlalchemy.exc import SQLAlchemyError

from backend.sql_validator import SQLValidationError, validate_sql

MAX_ROWS = 100


def _serialize(value):
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def reader_engine():
    """Connect only as the business-data reader, including for catalog inspection."""
    settings = dotenv_values(Path(__file__).resolve().parents[1] / ".env")
    if not settings.get("TEXT_TO_SQL_READER_PASSWORD") or not settings.get("POSTGRES_DB"):
        raise ValueError("Reader configuration unavailable")
    url = URL.create("postgresql+psycopg", username="text_to_sql_reader",
                     password=settings["TEXT_TO_SQL_READER_PASSWORD"],
                     host=settings.get("POSTGRES_HOST") or "127.0.0.1",
                     port=int(settings.get("POSTGRES_PORT") or "5432"), database=settings["POSTGRES_DB"])
    return create_engine(url, connect_args={"connect_timeout": 5})


def execute_sql(proposed_sql):
    """Validate and execute a bounded query, returning safe structured results."""
    try:
        validated = validate_sql(proposed_sql)
    except SQLValidationError:
        return {"error": "invalid_sql"}

    engine = None
    try:
        engine = reader_engine()
        executed_sql = f"SELECT * FROM ({validated}) AS validated_results LIMIT 101"
        with engine.connect() as connection:
            with connection.begin():
                connection.exec_driver_sql("SET TRANSACTION READ ONLY")
                connection.exec_driver_sql("SET LOCAL statement_timeout = '5000ms'")
                with connection.exec_driver_sql(executed_sql) as result:
                    columns = list(result.keys())
                    fetched = result.fetchmany(MAX_ROWS + 1)
        rows = [[_serialize(value) for value in row] for row in fetched[:MAX_ROWS]]
        return {"executed_sql": executed_sql, "columns": columns, "rows": rows,
                "row_count": len(rows), "truncated": len(fetched) > MAX_ROWS}
    except (SQLAlchemyError, ValueError) as error:
        original = getattr(error, "orig", None)
        code = getattr(original, "sqlstate", None)
        if code == "42501":
            return {"error": "permission_denied"}
        if code == "57014":
            return {"error": "timeout"}
        if code and code.startswith(("22", "42")):
            return {"error": "invalid_sql"}
        return {"error": "database_unavailable"}
    finally:
        if engine is not None:
            engine.dispose()
