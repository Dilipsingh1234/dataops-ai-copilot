"""Fixed read-only PostgreSQL quality audits."""

import re
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy import URL, create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from backend.data_quality import finding, summarize

ROOT = Path(__file__).resolve().parents[1]
TABLES = {
    "customers": ("customer_id", ("customer_id", "customer_name")),
    "stores": ("store_id", ("store_id", "store_name", "opened_at", "tax_rate")),
    "products": ("product_sku", ("product_sku", "product_name", "product_type", "price_cents", "product_description")),
    "orders": ("order_id", ("order_id", "customer_id", "store_id", "ordered_at", "subtotal_cents", "tax_paid_cents", "order_total_cents", "source_batch_id")),
    "order_items": ("order_item_id", ("order_item_id", "order_id", "product_sku")),
}


def _union(parts):
    return " UNION ALL ".join(parts)


# Identifiers and expressions below are project-owned constants, never caller input.
POP_ALL = _union([f"SELECT '{table}' AS table_name, {key}::text AS id FROM public.{table}" for table, (key, _) in TABLES.items()])
REQUIRED = _union([f"SELECT '{table}' AS table_name, {key}::text AS id FROM public.{table} WHERE " + " OR ".join(f"{column} IS NULL" for column in columns) for table, (key, columns) in TABLES.items()])
DUPLICATES = _union([f"SELECT '{table}' AS table_name, {key}::text AS id FROM public.{table} WHERE {key} IS NOT NULL AND {key} IN (SELECT {key} FROM public.{table} GROUP BY {key} HAVING count(*) > 1)" for table, (key, _) in TABLES.items()])
REFERENCES = """SELECT 'orders' AS table_name, o.order_id::text AS id FROM public.orders o
 LEFT JOIN public.customers c ON c.customer_id=o.customer_id LEFT JOIN public.stores s ON s.store_id=o.store_id
 WHERE (o.customer_id IS NOT NULL AND c.customer_id IS NULL) OR (o.store_id IS NOT NULL AND s.store_id IS NULL)
 UNION ALL SELECT 'order_items', i.order_item_id::text FROM public.order_items i
 LEFT JOIN public.orders o ON o.order_id=i.order_id LEFT JOIN public.products p ON p.product_sku=i.product_sku
 WHERE (i.order_id IS NOT NULL AND o.order_id IS NULL) OR (i.product_sku IS NOT NULL AND p.product_sku IS NULL)"""
AMOUNTS = """SELECT 'products' AS table_name, product_sku::text AS id FROM public.products WHERE price_cents < 0
 UNION ALL SELECT 'orders', order_id::text FROM public.orders
 WHERE subtotal_cents < 0 OR tax_paid_cents < 0 OR order_total_cents < 0"""
AUDITS = {
    "loaded.required_values": (POP_ALL, REQUIRED),
    "loaded.duplicate_ids": (POP_ALL, DUPLICATES),
    "loaded.foreign_keys": ("SELECT 'orders' AS table_name, order_id::text AS id FROM public.orders UNION ALL SELECT 'order_items', order_item_id::text FROM public.order_items", REFERENCES),
    "loaded.nonnegative_amounts": ("SELECT 'products' AS table_name, product_sku::text AS id FROM public.products UNION ALL SELECT 'orders', order_id::text FROM public.orders", AMOUNTS),
    "loaded.order_arithmetic": ("SELECT 'orders' AS table_name, order_id::text AS id FROM public.orders", "SELECT 'orders' AS table_name, order_id::text AS id FROM public.orders WHERE order_total_cents::bigint <> subtotal_cents::bigint + tax_paid_cents::bigint"),
    "loaded.store_tax_rate": ("SELECT 'stores' AS table_name, store_id::text AS id FROM public.stores", "SELECT 'stores' AS table_name, store_id::text AS id FROM public.stores WHERE tax_rate < 0 OR tax_rate > 1"),
}


def _engine():
    settings = dotenv_values(ROOT / ".env")
    if not settings.get("DATA_QUALITY_READER_PASSWORD") or not settings.get("POSTGRES_DB"):
        raise ValueError("Reader configuration unavailable")
    url = URL.create("postgresql+psycopg", username="data_quality_reader", password=settings["DATA_QUALITY_READER_PASSWORD"],
                     host=settings.get("POSTGRES_HOST") or "127.0.0.1", port=int(settings.get("POSTGRES_PORT") or "5432"),
                     database=settings["POSTGRES_DB"])
    return create_engine(url, connect_args={"connect_timeout": 5})


def _loaded_rule(conn, rule_id, source):
    population, violations = AUDITS[rule_id]
    sql = text(f"""WITH population AS ({population}), violations AS ({violations})
        SELECT (SELECT count(*) FROM population) AS population_count,
               (SELECT count(*) FROM violations) AS violation_count""")
    population_count, count = conn.execute(sql).one()
    if not population_count:
        return finding(rule_id, source, "not_applicable", None)
    examples = []
    if count:
        rows = conn.execute(text(f"SELECT table_name, id FROM ({violations}) AS violations ORDER BY table_name, id NULLS FIRST LIMIT 5")).all()
        examples = [{"table": row.table_name, "id": row.id, "observed": "violation", "expected": "rule satisfied"} for row in rows]
    return finding(rule_id, source, "fail" if count else "pass", count, examples)


def _ledger_rule(conn, source, batch_id):
    row = conn.execute(text("SELECT order_count, item_count FROM public.ingestion_batches WHERE batch_id=:batch_id"), {"batch_id": batch_id}).one_or_none()
    if row is None:
        return finding("ledger.batch_counts", source, "not_applicable", None, limitations=["Batch ID not found in the ledger."])
    actual = conn.execute(text("""SELECT (SELECT count(*) FROM public.orders WHERE source_batch_id=:batch_id),
        (SELECT count(*) FROM public.order_items i JOIN public.orders o ON o.order_id=i.order_id WHERE o.source_batch_id=:batch_id)"""), {"batch_id": batch_id}).one()
    comparisons = [{"id": batch_id, "field": name, "observed": value, "expected": expected}
                   for name, value, expected in zip(("orders", "items"), actual, row)]
    differences = [item for item in comparisons if item["observed"] != item["expected"]]
    return finding("ledger.batch_counts", source, "fail" if differences else "pass", len(differences), comparisons)


def audit_quality(scope, *, batch_id=None, rule_ids=None):
    """Run allowlisted checks as the dedicated reader, returning safe findings."""
    if scope == "loaded_business_data" and batch_id is None:
        available = list(AUDITS)
        source = {"kind": scope, "identity": "dataops"}
    elif scope == "committed_batch_ledger" and isinstance(batch_id, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", batch_id):
        available = ["ledger.batch_counts"]
        source = {"kind": scope, "identity": batch_id}
    else:
        raise ValueError("Invalid audit scope")
    selected = available if rule_ids is None else rule_ids
    if not isinstance(selected, (list, tuple)) or not selected or len(selected) != len(set(selected)) or any(rule not in available for rule in selected):
        raise ValueError("Invalid audit rules")
    findings = []
    engine = None
    try:
        engine = _engine()
        with engine.connect() as conn, conn.begin():
            conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            conn.exec_driver_sql("SET LOCAL statement_timeout = '5000ms'")
            for rule in selected:
                findings.append(_ledger_rule(conn, source, batch_id) if scope == "committed_batch_ledger" else _loaded_rule(conn, rule, source))
    except (SQLAlchemyError, ValueError, OSError):
        remaining = [rule for rule in selected if rule not in {item["rule_id"] for item in findings}]
        findings.extend(finding(rule, source, "error", None, complete=False, limitations=["Audit query or database unavailable."]) for rule in remaining)
    finally:
        if engine is not None:
            engine.dispose()
    return summarize(source, findings, selected)
