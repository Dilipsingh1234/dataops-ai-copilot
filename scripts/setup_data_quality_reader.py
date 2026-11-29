"""Provision the local read-only data quality account once."""

import secrets
import sys
from pathlib import Path

import psycopg
from dotenv import dotenv_values, set_key
from psycopg import sql

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
ROLE = "data_quality_reader"
TABLES = ("customers", "stores", "products", "orders", "order_items", "ingestion_batches")


def main():
    settings = dotenv_values(ENV_FILE)
    password = settings.get("DATA_QUALITY_READER_PASSWORD") or secrets.token_hex(32)
    try:
        with psycopg.connect(host=settings.get("POSTGRES_HOST") or "127.0.0.1",
                             port=int(settings.get("POSTGRES_PORT") or "5432"),
                             dbname=settings["POSTGRES_DB"], user=settings["POSTGRES_USER"],
                             password=settings["POSTGRES_PASSWORD"], connect_timeout=5) as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ROLE,))
                if cursor.fetchone():
                    raise ValueError("Reader role already exists")
                cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD {}").format(sql.Identifier(ROLE), sql.Literal(password)))
                cursor.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(settings["POSTGRES_DB"]), sql.Identifier(ROLE)))
                cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(ROLE)))
                cursor.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(
                    sql.SQL(", ").join(sql.Identifier("public", table) for table in TABLES), sql.Identifier(ROLE)))
                cursor.execute(sql.SQL("ALTER ROLE {} IN DATABASE {} SET default_transaction_read_only = on").format(sql.Identifier(ROLE), sql.Identifier(settings["POSTGRES_DB"])))
                cursor.execute("""SELECT has_database_privilege(%s, current_database(), 'TEMP,CREATE'),
                    has_schema_privilege(%s, 'public', 'CREATE'),
                    EXISTS (SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.member WHERE r.rolname=%s),
                    EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                            WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','f')
                            AND (has_table_privilege(%s, c.oid, 'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
                                 OR (c.relname <> ALL(%s) AND has_table_privilege(%s, c.oid, 'SELECT'))))""",
                    (ROLE, ROLE, ROLE, ROLE, list(TABLES), ROLE))
                if any(cursor.fetchone()):
                    raise ValueError("Effective privileges exceed reader scope")
                if not settings.get("DATA_QUALITY_READER_PASSWORD"):
                    set_key(ENV_FILE, "DATA_QUALITY_READER_PASSWORD", password)
                    ENV_FILE.chmod(0o600)
        print("Data quality reader configured")
        return 0
    except (psycopg.Error, KeyError, ValueError, OSError):
        print("Data quality reader setup failed; database changes were rolled back", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
