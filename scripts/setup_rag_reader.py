"""Provision a local read-only documentation account."""

import secrets
import sys
from pathlib import Path

import psycopg
from dotenv import dotenv_values, set_key
from psycopg import sql

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
ROLE = "rag_reader"


def main():
    settings = dotenv_values(ENV_FILE)
    password = settings.get("RAG_READER_PASSWORD") or secrets.token_hex(32)
    try:
        with psycopg.connect(host=settings.get("POSTGRES_HOST") or "127.0.0.1",
                             port=int(settings.get("POSTGRES_PORT") or "5432"),
                             dbname=settings["POSTGRES_DB"], user=settings["POSTGRES_USER"],
                             password=settings["POSTGRES_PASSWORD"], connect_timeout=5) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ROLE,))
                if cur.fetchone():
                    raise ValueError("Role already exists")
                cur.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD {}").format(sql.Identifier(ROLE), sql.Literal(password)))
                cur.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(settings["POSTGRES_DB"]), sql.Identifier(ROLE)))
                cur.execute("GRANT USAGE ON SCHEMA public TO rag_reader")
                cur.execute("GRANT SELECT ON public.documentation_chunks, public.documentation_index_metadata TO rag_reader")
                cur.execute(sql.SQL("ALTER ROLE {} IN DATABASE {} SET default_transaction_read_only = on").format(sql.Identifier(ROLE), sql.Identifier(settings["POSTGRES_DB"])))
                cur.execute("""SELECT has_database_privilege('rag_reader', current_database(), 'TEMP'),
                    has_schema_privilege('rag_reader', 'public', 'CREATE'),
                    EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                            WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','f')
                            AND (has_table_privilege('rag_reader', c.oid, 'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
                                 OR (c.relname NOT IN ('documentation_chunks','documentation_index_metadata')
                                     AND has_table_privilege('rag_reader', c.oid, 'SELECT'))))""")
                if any(cur.fetchone()):
                    raise ValueError("Inherited privileges exceed reader scope")
                if not settings.get("RAG_READER_PASSWORD"):
                    set_key(ENV_FILE, "RAG_READER_PASSWORD", password)
                    ENV_FILE.chmod(0o600)
        print("RAG reader configured")
        return 0
    except (psycopg.Error, KeyError, ValueError, OSError):
        print("RAG reader setup failed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
