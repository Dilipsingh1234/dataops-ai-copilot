import unittest

from backend.sql_schema import SCHEMA
from backend.sql_validator import MAX_SQL_LENGTH, SQLValidationError, validate_sql


class SQLValidatorTest(unittest.TestCase):
    def test_schema_metadata(self):
        self.assertEqual(set(SCHEMA), {"customers", "stores", "products", "orders", "order_items"})
        self.assertEqual(SCHEMA["orders"]["columns"]["subtotal_cents"][0], "INTEGER")
        self.assertEqual(SCHEMA["orders"]["foreign_keys"]["customer_id"], "customers.customer_id")

    def test_top_products_catalog_price_estimate_is_read_only(self):
        # Current catalog prices do not establish historical product revenue.
        query = ("SELECT p.product_sku, p.product_name, SUM(p.price_cents) AS catalog_price_estimate_cents "
                 "FROM order_items i JOIN products p ON i.product_sku = p.product_sku "
                 "GROUP BY p.product_sku, p.product_name ORDER BY catalog_price_estimate_cents DESC LIMIT 5")
        self.assertTrue(validate_sql(query).startswith("SELECT"))

    def test_conditional_aggregate_ratios_are_read_only(self):
        queries = [
            "SELECT count(*) FILTER (WHERE product_type = 'beverage')::numeric / nullif(count(*), 0) FROM products",
            "SELECT sum(CASE WHEN product_type = 'beverage' THEN 1 ELSE 0 END)::numeric / count(*) FROM products",
        ]
        for query in queries:
            self.assertTrue(validate_sql(query).startswith('SELECT'))
        with self.assertRaises(SQLValidationError):
            validate_sql("SELECT count(*) FILTER (WHERE private_note IS NULL) FROM products")

    def test_allowed_queries(self):
        queries = [
            "SELECT customer_id, customer_name FROM customers",
            "SELECT o.order_id, c.customer_name FROM public.orders o JOIN customers c ON o.customer_id = c.customer_id",
            "SELECT store_id, SUM(order_total_cents) / 100.0 AS revenue FROM orders GROUP BY store_id ORDER BY revenue DESC LIMIT 10",
            "WITH recent AS (SELECT customer_id FROM orders WHERE subtotal_cents > 100) SELECT customer_id FROM recent",
            "SELECT customer_name FROM customers WHERE customer_id IN (SELECT customer_id FROM orders)",
            "SELECT CAST(price_cents AS NUMERIC) / 100.0 AS price FROM products ORDER BY price",
            "SELECT COUNT(*) FROM orders",
            "SELECT * FROM public.stores WHERE tax_rate BETWEEN 0 AND 1",
        ]
        for query in queries:
            with self.subTest(query=query):
                self.assertTrue(validate_sql(query).startswith(("SELECT", "WITH")))

    def test_rejected_queries(self):
        queries = [
            "SELECT * FROM customers; DELETE FROM customers",
            "DELETE FROM customers", "INSERT INTO customers SELECT * FROM customers",
            "UPDATE customers SET customer_name = 'x'", "DROP TABLE customers", "ALTER TABLE customers ADD x INT",
            "CREATE TABLE x (a INT)", "TRUNCATE customers", "SET statement_timeout = 0",
            "WITH x AS (DELETE FROM customers RETURNING *) SELECT * FROM x",
            "SELECT * INTO new_table FROM customers", "SELECT * FROM customers FOR UPDATE",
            "SELECT * FROM ingestion_batches", "SELECT * FROM pg_catalog.pg_roles",
            "SELECT * FROM other.customers", "SELECT password FROM customers",
            "SELECT c.customer_name FROM customers c WHERE c.password = 'x'",
            "SELECT customer_id FROM customers c JOIN orders o ON c.customer_id = o.customer_id",
            "SELECT pg_sleep(1) FROM customers", "SELECT public.lower(customer_name) FROM customers",
            "SELECT * FROM generate_series(1, 4)", "SELECT nextval('x') FROM customers",
            "SELECT customer_name FROM customers WHERE customer_name = 'x'; SELECT 1",
            "SELECT * FROM customers WHERE", "SELECT 1 UNION SELECT 2",
        ]
        for query in queries:
            with self.subTest(query=query):
                with self.assertRaises(SQLValidationError):
                    validate_sql(query)

    def test_length_and_complexity_limits(self):
        with self.assertRaises(SQLValidationError):
            validate_sql("SELECT " + "1" * MAX_SQL_LENGTH)
        with self.assertRaises(SQLValidationError):
            validate_sql("SELECT " + ", ".join("1" for _ in range(600)))

    def test_scope_and_security_edge_cases(self):
        allowed = [
            'SELECT "customer_id" FROM "public"."customers"',
            'SELECT c.customer_id FROM customers c WHERE c.customer_id IN '
            '(SELECT o.customer_id FROM orders o WHERE o.customer_id = c.customer_id)',
        ]
        for query in allowed:
            with self.subTest(query=query):
                self.assertTrue(validate_sql(query))
        rejected = [
            'SELECT "CUSTOMER_ID" FROM customers',
            'SELECT * FROM "public"."ingestion_batches"',
            'SELECT * FROM "pg_catalog".pg_roles',
            'SELECT pg_catalog.lower(customer_name) FROM customers',
            'SELECT * FROM customers FOR SHARE',
            'SELECT * INTO public.new_table FROM customers',
            'WITH x AS (UPDATE customers SET customer_name = \'x\' RETURNING *) SELECT * FROM x',
            'SELECT customer_id FROM customers c JOIN orders o ON c.customer_id = o.customer_id',
        ]
        for query in rejected:
            with self.subTest(query=query):
                with self.assertRaises(SQLValidationError):
                    validate_sql(query)


if __name__ == "__main__":
    unittest.main()
