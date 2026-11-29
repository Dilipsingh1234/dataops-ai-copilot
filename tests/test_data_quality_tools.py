"""Isolated PostgreSQL tests for fixed quality audit queries."""

import unittest
from unittest.mock import patch
from uuid import uuid4

from dotenv import dotenv_values
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import OperationalError

from backend.database import engine as admin_engine
from backend.data_quality_tools import audit_quality


class QualityToolsTest(unittest.TestCase):
    def setUp(self):
        name = "test_quality_" + uuid4().hex
        admin = admin_engine.execution_options(isolation_level="AUTOCOMMIT")
        with admin.connect() as conn:
            conn.exec_driver_sql(f"CREATE DATABASE {name}")
        self.addCleanup(lambda: self._drop(admin, name))
        db = create_engine(admin_engine.url.set(database=name))
        self.addCleanup(db.dispose)
        with db.begin() as conn:
            for statement in (
                "CREATE TABLE customers (customer_id text, customer_name text)",
                "CREATE TABLE stores (store_id text, store_name text, opened_at timestamp, tax_rate numeric)",
                "CREATE TABLE products (product_sku text, product_name text, product_type text, price_cents integer, product_description text)",
                "CREATE TABLE orders (order_id text, customer_id text, store_id text, ordered_at timestamp, subtotal_cents integer, tax_paid_cents integer, order_total_cents integer, source_batch_id text)",
                "CREATE TABLE order_items (order_item_id text, order_id text, product_sku text)",
                "CREATE TABLE ingestion_batches (batch_id text, order_count integer, item_count integer)",
                "GRANT SELECT ON customers, stores, products, orders, order_items, ingestion_batches TO data_quality_reader",
            ):
                conn.exec_driver_sql(statement)
        settings = dotenv_values(".env")
        reader = create_engine(admin_engine.url.set(database=name, username="data_quality_reader", password=settings["DATA_QUALITY_READER_PASSWORD"]))
        self.addCleanup(reader.dispose)
        self.enterContext(patch("backend.data_quality_tools._engine", return_value=reader))
        self.db = db

    @staticmethod
    def _drop(admin, name):
        with admin.connect() as conn:
            conn.exec_driver_sql(f"DROP DATABASE {name}")

    def test_empty_and_invalid_records(self):
        empty = audit_quality("loaded_business_data")
        self.assertTrue(all(item["outcome"] == "not_applicable" for item in empty["findings"]))
        with self.db.begin() as conn:
            conn.exec_driver_sql("INSERT INTO customers VALUES ('dup',NULL),('dup','name')")
            conn.exec_driver_sql("INSERT INTO stores VALUES ('s','store',now(),1.5)")
            conn.exec_driver_sql("INSERT INTO products VALUES ('p','product','type',-1,'description')")
            conn.exec_driver_sql("INSERT INTO orders VALUES ('o','missing','s',now(),100,5,104,'batch')")
            conn.exec_driver_sql("INSERT INTO order_items VALUES ('i','o','missing')")
        result = audit_quality("loaded_business_data")
        outcomes = {item["rule_id"]: item for item in result["findings"]}
        self.assertEqual(result["overall_assessment"], "issues_found")
        self.assertTrue(all(item["outcome"] == "fail" for item in outcomes.values()))
        self.assertEqual(outcomes["loaded.duplicate_ids"]["affected_count"], 2)
        self.assertEqual(outcomes["loaded.foreign_keys"]["affected_count"], 2)
        self.assertEqual(outcomes["loaded.order_arithmetic"]["examples"][0]["id"], "o")

    def test_ledger_missing_matching_and_mismatch(self):
        self.assertEqual(audit_quality("committed_batch_ledger", batch_id="none")["findings"][0]["outcome"], "not_applicable")
        with self.db.begin() as conn:
            conn.exec_driver_sql("INSERT INTO ingestion_batches VALUES ('batch',1,0)")
            conn.exec_driver_sql("INSERT INTO orders VALUES ('o','c','s',now(),1,0,1,'batch')")
        self.assertEqual(audit_quality("committed_batch_ledger", batch_id="batch")["findings"][0]["outcome"], "pass")
        with self.db.begin() as conn:
            conn.exec_driver_sql("UPDATE ingestion_batches SET item_count=2")
        result = audit_quality("committed_batch_ledger", batch_id="batch")["findings"][0]
        self.assertEqual((result["outcome"], result["affected_count"]), ("fail", 1))
        self.assertEqual(next(item for item in result["examples"] if item["field"] == "items")["observed"], 0)

    def test_scope_allowlist_and_query_failure(self):
        with self.assertRaises(ValueError):
            audit_quality("loaded_business_data", rule_ids=["DELETE FROM orders"])
        with self.db.begin() as conn:
            conn.exec_driver_sql("DROP TABLE customers")
        result = audit_quality("loaded_business_data", rule_ids=["loaded.required_values"])
        self.assertEqual((result["status"], result["overall_assessment"]), ("error", "inconclusive"))

    def test_audit_executes_only_read_statements(self):
        settings = dotenv_values(".env")
        reader = create_engine(self.db.url.set(username="data_quality_reader", password=settings["DATA_QUALITY_READER_PASSWORD"]))
        self.addCleanup(reader.dispose)
        statements = []

        def capture(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement.strip().upper())

        event.listen(reader, "before_cursor_execute", capture)
        try:
            with patch("backend.data_quality_tools._engine", return_value=reader):
                audit_quality("loaded_business_data")
        finally:
            event.remove(reader, "before_cursor_execute", capture)
        self.assertTrue(statements)
        self.assertTrue(all(sql.startswith(("SET TRANSACTION", "SET LOCAL", "WITH POPULATION", "SELECT")) for sql in statements))

    def test_unavailable_and_timeout_are_not_clean(self):
        for error in (OperationalError("query", {}, Exception("unavailable")),
                      OperationalError("query", {}, Exception("timeout"))):
            with patch("backend.data_quality_tools._loaded_rule", side_effect=error):
                result = audit_quality("loaded_business_data", rule_ids=["loaded.required_values"])
            self.assertEqual((result["status"], result["overall_assessment"]), ("error", "inconclusive"))
            self.assertIsNone(result["findings"][0]["affected_count"])

    def test_repeatable_read_snapshot(self):
        with self.db.begin() as conn:
            conn.exec_driver_sql("INSERT INTO customers VALUES ('one','name')")
        reader = self.enterContext(patch("backend.data_quality_tools._engine")).return_value
        settings = dotenv_values(".env")
        reader.url = self.db.url.set(username="data_quality_reader", password=settings["DATA_QUALITY_READER_PASSWORD"])
        reader.dispose = lambda: None
        actual = create_engine(reader.url)
        self.addCleanup(actual.dispose)
        reader.connect.side_effect = actual.connect
        changed = []

        def insert_after_first_query(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().startswith("WITH population") and not changed:
                changed.append(True)
                with self.db.begin() as writer:
                    writer.exec_driver_sql("INSERT INTO customers VALUES ('one','duplicate')")

        event.listen(actual, "after_cursor_execute", insert_after_first_query)
        try:
            result = audit_quality("loaded_business_data", rule_ids=["loaded.required_values", "loaded.duplicate_ids"])
        finally:
            event.remove(actual, "after_cursor_execute", insert_after_first_query)
        self.assertTrue(changed)
        self.assertEqual(next(item for item in result["findings"] if item["rule_id"] == "loaded.duplicate_ids")["affected_count"], 0)
