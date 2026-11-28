"""Provision the local, limited PostgreSQL reader account once."""

import secrets
import sys
from pathlib import Path

import psycopg
from dotenv import dotenv_values, set_key
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env"
ROLE = "text_to_sql_reader"
TABLES = ("customers", "stores", "products", "orders", "order_items")


def main():
    settings = dotenv_values(ENV_FILE)
    password = settings.get("TEXT_TO_SQL_READER_PASSWORD")
    if not password:
        password = secrets.token_hex(32)
        set_key(ENV_FILE, "TEXT_TO_SQL_READER_PASSWORD", password)
        ENV_FILE.chmod(0o600)
    try:
        with psycopg.connect(host=settings.get("POSTGRES_HOST") or "127.0.0.1",
                             port=int(settings.get("POSTGRES_PORT") or "5432"),
                             dbname=settings["POSTGRES_DB"], user=settings["POSTGRES_USER"],
                             password=settings["POSTGRES_PASSWORD"], connect_timeout=5) as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ROLE,))
                if cursor.fetchone():
                    raise RuntimeError("Reader role already exists; no changes applied")
                cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD {}").format(
                    sql.Identifier(ROLE), sql.Literal(password)))
                database = sql.Identifier(settings["POSTGRES_DB"])
                cursor.execute(sql.SQL("REVOKE TEMPORARY ON DATABASE {} FROM PUBLIC").format(database))
                cursor.execute(sql.SQL("GRANT TEMPORARY ON DATABASE {} TO {}, {}").format(
                    database, sql.Identifier(settings["POSTGRES_USER"]), sql.Identifier("airflow_meta")))
                cursor.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, sql.Identifier(ROLE)))
                cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(ROLE)))
                cursor.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(
                    sql.SQL(", ").join(sql.Identifier("public", table) for table in TABLES), sql.Identifier(ROLE)))
                cursor.execute(sql.SQL("ALTER ROLE {} IN DATABASE {} SET default_transaction_read_only = on").format(
                    sql.Identifier(ROLE), database))
        print("Reader role configured successfully")
    except (psycopg.Error, KeyError, ValueError, RuntimeError):
        print("Reader setup failed; database changes were rolled back", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
