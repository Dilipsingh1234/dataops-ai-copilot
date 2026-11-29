# Business metrics

Sample project documentation.

## Monetary values and revenue

Order subtotal, tax and total are stored as integer cents. `order_total_cents` equals `subtotal_cents + tax_paid_cents`. For tax-inclusive revenue, sum `order_total_cents` once per order. Divide by 100 using decimal arithmetic when displaying dollars. A subtotal-only measure excludes tax and should be labelled accordingly.

For questions that leave revenue ambiguous, the Text-to-SQL agent is instructed to use tax-inclusive totals as a disclosed default or seek clarification when needed. This is an application convention.

## Joins and duplicate revenue

Joining an order to its items repeats order-level amounts once per matching item. Aggregate orders before a one-to-many join, or otherwise ensure each order contributes once. `SUM(DISTINCT order_total_cents)` is not a general solution because different orders can have the same total. Group customer or store revenue by the corresponding ID as well as any displayed name so different entities with the same name remain separate.

## Empty orders and product prices

The initial historical snapshot profiling identified 506 orders without items. Use a left join when an analysis must retain those orders. An inner join to items excludes them. This recorded snapshot figure is not a guarantee about future database contents.

`products.price_cents` is the catalog price in the current product table. Order items do not record a historical transaction price, so current catalog prices alone cannot establish item-level historical revenue.

## Dates and counts

`ordered_at` is a timestamp without time zone. Date-range questions should state their boundary and time-zone interpretation. A half-open interval, inclusive start and exclusive next-period start, avoids omitting times later on the final day. Count distinct IDs when a join can repeat an entity.

## Verified against source files

- [Business table migration](../migrations/001_create_jaffle_shop.sql)
- [SQL schema metadata](../backend/sql_schema.py)
- [Text-to-SQL agent instructions](../backend/text_to_sql_agent.py)
- [Historical data profiler](../scripts/profile_jaffle.py)
