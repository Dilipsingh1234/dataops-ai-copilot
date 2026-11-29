# Schema dictionary

Sample project documentation.

## Business tables

The PostgreSQL business tables are in the `public` schema. Primary keys identify rows. Foreign keys connect rows to their parent records. Every column below is required by the migration.

| Table | Column | PostgreSQL type | Meaning |
| --- | --- | --- | --- |
| customers | customer_id | UUID | Primary key. |
| customers | customer_name | TEXT | Customer display name. Names are not guaranteed unique. |
| stores | store_id | UUID | Primary key. |
| stores | store_name | TEXT | Store display name. Names are not guaranteed unique. |
| stores | opened_at | TIMESTAMP WITHOUT TIME ZONE | Store opening timestamp. |
| stores | tax_rate | NUMERIC | Tax rate from 0 to 1 inclusive. |
| products | product_sku | TEXT | Primary key identifying a product. |
| products | product_name | TEXT | Product display name. |
| products | product_type | TEXT | Product category. |
| products | price_cents | INTEGER | Nonnegative catalog price in cents. |
| products | product_description | TEXT | Product description. |
| orders | order_id | UUID | Primary key. |
| orders | customer_id | UUID | Foreign key to customers.customer_id. |
| orders | store_id | UUID | Foreign key to stores.store_id. |
| orders | ordered_at | TIMESTAMP WITHOUT TIME ZONE | Order timestamp. |
| orders | subtotal_cents | INTEGER | Nonnegative amount before tax, in cents. |
| orders | tax_paid_cents | INTEGER | Nonnegative tax amount, in cents. |
| orders | order_total_cents | INTEGER | Nonnegative subtotal plus tax, in cents. |
| orders | source_batch_id | TEXT | Identifier of the source batch. |
| order_items | order_item_id | UUID | Primary key. |
| order_items | order_id | UUID | Foreign key to orders.order_id. |
| order_items | product_sku | TEXT | Foreign key to products.product_sku. |

## Relationships and order grain

A customer and a store can each relate to many orders. An order can relate to zero or more items. Each item points to one product. Foreign-key columns have indexes for joins. An order is the appropriate grain for its subtotal, tax and total. The schema stores no per-item historical transaction price.

Timestamps have no time-zone offset in the database. Interpret them using the dataset's documented context rather than assuming PostgreSQL converts them to a particular time zone.

## Ingestion ledger

`public.ingestion_batches` records an incremental batch ID, its 64-character lowercase hexadecimal fingerprint, positive order and item counts, a `loaded_at` timestamp with time zone, and an optional Airflow run ID. The batch ID is the primary key. This operational table is outside the five-table Text-to-SQL allowlist.

## Verified against source files

- [Business table migration](../migrations/001_create_jaffle_shop.sql)
- [Ingestion ledger migration](../migrations/002_create_ingestion_batches.sql)
- [Curated SQL schema metadata](../backend/sql_schema.py)
