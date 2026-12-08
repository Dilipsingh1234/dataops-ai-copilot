"""Curated metadata for the permitted Jaffle Shop business tables.

Amounts ending in _cents are integer cents. Order subtotal excludes tax and
order total includes tax. Joining orders to order_items repeats order-level
amounts for each item and can overstate revenue. Orders can have no items.
Product prices are current product attributes, not historical item prices.
"""

import json
import os
import re


SCHEMA = {
    "customers": {
        "description": "Customers who place orders.",
        "primary_key": "customer_id", "foreign_keys": {},
        "columns": {"customer_id": ("UUID", "Customer identifier"),
                    "customer_name": ("TEXT", "Customer name")},
    },
    "stores": {
        "description": "Stores that fulfill orders.",
        "primary_key": "store_id", "foreign_keys": {},
        "columns": {"store_id": ("UUID", "Store identifier"), "store_name": ("TEXT", "Store name"),
                    "opened_at": ("TIMESTAMP", "Opening timestamp without time zone"),
                    "tax_rate": ("NUMERIC", "Tax rate as a fraction")},
    },
    "products": {
        "description": "Products and their current prices.",
        "primary_key": "product_sku", "foreign_keys": {},
        "columns": {"product_sku": ("TEXT", "Product identifier"), "product_name": ("TEXT", "Product name"),
                    "product_type": ("TEXT", "Product category"),
                    "price_cents": ("INTEGER", "Product price in integer cents"),
                    "product_description": ("TEXT", "Product description")},
    },
    "orders": {
        "description": "Orders, including orders without items; totals are integer cents.",
        "primary_key": "order_id", "foreign_keys": {"customer_id": "customers.customer_id", "store_id": "stores.store_id"},
        "columns": {"order_id": ("UUID", "Order identifier"), "customer_id": ("UUID", "Ordering customer"),
                    "store_id": ("UUID", "Fulfilling store"), "ordered_at": ("TIMESTAMP", "Order timestamp without time zone"),
                    "subtotal_cents": ("INTEGER", "Subtotal before tax in cents"),
                    "tax_paid_cents": ("INTEGER", "Tax in cents"),
                    "order_total_cents": ("INTEGER", "Subtotal plus tax in cents"),
                    "source_batch_id": ("TEXT", "Source batch identifier")},
    },
    "order_items": {
        "description": "Items within orders; each row references a product.",
        "primary_key": "order_item_id", "foreign_keys": {"order_id": "orders.order_id", "product_sku": "products.product_sku"},
        "columns": {"order_item_id": ("UUID", "Order item identifier"), "order_id": ("UUID", "Parent order"),
                    "product_sku": ("TEXT", "Referenced product")},
    },
}


def approved_columns():
    """Resolve the operator's column approvals for discovery and SQL qualification."""
    columns = {name: {col: info[0] for col, info in table['columns'].items()}
               for name, table in SCHEMA.items()}
    extra = json.loads(os.environ.get('COPILOT_EXTRA_RELATIONS', '{}'))
    if not isinstance(extra, dict) or len(extra) > 32:
        raise ValueError('Invalid business relation approvals')
    protected = {'conversations', 'ingestion_batches'}
    for table, names in extra.items():
        if (not re.fullmatch('[a-z][a-z0-9_]{0,62}', table) or table in protected or table in SCHEMA
                or table.startswith(('conversation_', 'documentation_', 'pg_', 'auth_', 'airflow_'))
                or not isinstance(names, list) or not 1 <= len(names) <= 64):
            raise ValueError('Invalid business relation approval')
        if any(not isinstance(name, str) or not re.fullmatch('[a-z][a-z0-9_]{0,62}', name) for name in names):
            raise ValueError('Invalid business column approval')
        columns[table] = dict.fromkeys(names, 'UNKNOWN')
    return columns
