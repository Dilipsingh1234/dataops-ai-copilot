# Data validation

Sample project documentation.

## Manifest and file checks

Extraction requires a valid batch ID, a manifest with matching batch ID and synthetic source, supported generator version, an ISO business date, an integer seed, positive expected counts and checksum entries for both CSVs. It checks the SHA-256 of each file and rejects unexpected files. Extraction checks count metadata but does not count CSV rows.

## CSV structure and values

Validation parses UTF-8 CSVs with these exact headers and order.

- Orders: `id,customer,ordered_at,store_id,subtotal,tax_paid,order_total`
- Items: `id,order_id,sku`

It checks row counts, field counts, required nonblank values, hyphenated UUIDs and duplicate order or item IDs. Monetary values must be nonnegative integer cents within PostgreSQL's INTEGER range. Order timestamps must use `YYYY-MM-DDTHH:MM:SS`, match the business date and be no earlier than the store opening timestamp.

## Relationships and amount checks

Customer IDs, store IDs and product SKUs must exist in PostgreSQL. Every incoming item must reference an order in the same batch. Each synthetic order must have one to three items. Its subtotal must equal the sum of the referenced product prices. Tax must equal subtotal multiplied by the store tax rate, rounded to integer cents using `ROUND_HALF_UP`. The order total must equal subtotal plus tax.

The one-to-three-item rule applies to synthetic batches. It does not invalidate the historical snapshot's 506 observed empty orders.

## Examples of validation failures

- `subtotal: expected nonnegative integer cents` identifies a value such as `12x`.
- `raw_items.csv row 1: missing column sku` identifies a missing required header.
- `id: duplicate order ID` identifies a repeated order identifier within the batch.
- `order_id: order absent from this batch` identifies an item with no incoming parent order.
- `SHA-256 differs from manifest` identifies file bytes that do not match their recorded checksum.

The error normally includes the batch ID and, for row-level checks, a file and row location. PostgreSQL reference checks can fail when the database is unavailable.

## Verified against source files

- [Batch validator](../scripts/validate_batch.py)
- [Synthetic generator](../scripts/generate_orders.py)
- [Business table migration](../migrations/001_create_jaffle_shop.sql)
