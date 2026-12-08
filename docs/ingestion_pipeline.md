# Ingestion pipeline

Sample project documentation.

## Historical snapshot

The project uses five CSV files from a pinned dbt Labs Jaffle Shop snapshot. The historical loader maps source columns into the five business tables, including orders that have no item rows. Provenance and the pinned source commit are recorded separately. Historical data is distinct from synthetic incremental batches.

## Synthetic batch files

The generator reads checksum-verified customer, store and product reference CSVs. Given a batch ID, business date, seed and order count, it deterministically generates order and item UUIDs and selects stores open on that date. Each synthetic order has one to three items. The generator computes subtotal from product prices and rounds tax to the nearest cent using decimal `ROUND_HALF_UP`.

The published batch directory contains `raw_orders.csv`, `raw_items.csv` and `manifest.json`. The manifest records the batch ID, source, generator version, business date, seed, expected row counts and SHA-256 checksums. Generation stages files in the incoming directory and renames the completed batch into place. Repeating identical generation is accepted, while different contents under the same published ID are rejected.

## Airflow task sequence

The `orders_ingestion` DAG is manually triggered with a string `batch_id` in run configuration. It disables catchup, allows one active run, and executes three tasks in order.

1. `extract_batch` checks batch identity, manifest metadata, required files and their checksums. It does not parse CSV rows or validate their headers.
2. `validate_batch` parses the verified CSVs and applies data-quality and PostgreSQL reference checks.
3. `load_batch` calls the transactional loader with the fingerprint and Airflow run ID.

Only identifiers, fingerprints and small summaries pass between these tasks. A failed upstream task prevents the dependent load task from executing. The load task writes orders to `public.orders`, line items to `public.order_items`, and the batch ledger entry to `public.ingestion_batches` in one PostgreSQL transaction. If extraction or validation fails, this run never reaches those writes.

## Fingerprints and idempotency

The batch fingerprint is the SHA-256 digest of the manifest serialized as canonical JSON with sorted keys and compact separators. The manifest includes the two CSV checksums, so the fingerprint identifies those declared contents as well as the other manifest metadata. The loader rechecks files and compares its fingerprint to the expected value.

Within a PostgreSQL transaction, the loader claims the batch ID using `INSERT ... ON CONFLICT DO NOTHING RETURNING`. An existing committed batch with the same fingerprint and counts returns `already_loaded`. A conflicting ID is rejected. For a new claim, the loader checks reference data and existing business IDs, inserts orders and items, and verifies stored counts. The ledger entry and business inserts commit together or roll back together. The database primary key coordinates concurrent claims.

## Retries and notifications

Each task is configured for one retry after 30 seconds. Deterministic batch validation and load errors use `AirflowFailException` to fail without an unnecessary retry. The explicitly classified PostgreSQL availability errors are raised as retryable task failures. Other unexpected task failures follow Airflow's configured retry behavior.

After a task permanently fails, its task-level callback attempts a local Mailpit email with identifiers, timestamp and a fixed safe summary. Built-in retry and failure emails are disabled. The callback catches SMTP errors and logs a generic message. Delivery is best effort.

## Verified against source files

- [Snapshot provenance](../data/jaffle_shop/PROVENANCE.md)
- [Historical loader](../scripts/load_jaffle.py)
- [Synthetic generator](../scripts/generate_orders.py)
- [Airflow DAG](../dags/orders_ingestion.py)
- [Batch validator](../scripts/validate_batch.py)
- [Incremental loader](../scripts/load_batch.py)
- [Failure notification callback](../scripts/failure_notification.py)
