"""Collect independent, read-only reference measurements for the live chat evaluation."""

import json
import os
from datetime import datetime, timezone

from sqlalchemy import inspect, text

from backend.airflow_client import AirflowClient
from backend.data_quality_tools import audit_quality
from backend.sql_executor import reader_engine


def references():
    engine = reader_engine()
    try:
        with engine.connect() as conn, conn.begin():
            conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            conn.exec_driver_sql("SET LOCAL statement_timeout = '5000ms'")
            # Read the provisioned fixture names independently of the discovery tool.
            from scripts.setup_text_to_sql_reader import TABLES
            extras = json.loads(os.environ.get('COPILOT_EXTRA_RELATIONS', '{}'))
            names = conn.execute(text("""SELECT table_name FROM information_schema.tables
                WHERE table_schema='public' AND table_type='BASE TABLE'
                AND table_name = ANY(:business)
                ORDER BY table_name"""), {'business': list(TABLES) + list(extras)}).scalars().all()
            tables = {name: {'rows': conn.exec_driver_sql(f'SELECT count(*) FROM public."{name}"').scalar_one(),
                             'columns': [c['name'] for c in inspect(conn).get_columns(name, schema='public')]}
                      for name in names}
            product_key = inspect(conn).get_pk_constraint('products', schema='public')['constrained_columns']
            referencing = [name for name in names for fk in inspect(conn).get_foreign_keys(name, schema='public')
                           if fk['referred_table'] == 'products' and fk['referred_columns'] == product_key]
            facts = {'product_key':product_key,'product_referenced_by':referencing}
            for key, query in {
                'database_schema': 'SELECT current_database(), current_schema()',
                'distinct_products': 'SELECT count(DISTINCT product_sku) FROM public.products',
                'unique_customers': 'SELECT count(DISTINCT customer_id) FROM public.customers',
                'product_types': 'SELECT product_type, count(*) FROM public.products GROUP BY 1 ORDER BY 1',
                'stores': 'SELECT store_name FROM public.stores ORDER BY 1',
                'order_range': 'SELECT min(ordered_at),max(ordered_at) FROM public.orders',
                'total_cents': 'SELECT sum(order_total_cents) FROM public.orders',
                'yesterday_orders': "SELECT count(*) FROM public.orders WHERE ordered_at >= (now() AT TIME ZONE 'UTC')::date - 1 AND ordered_at < (now() AT TIME ZONE 'UTC')::date",
                'max_price': 'SELECT max(price_cents) FROM public.products',
                'all_products': 'SELECT product_sku FROM public.products ORDER BY product_sku',
                'priciest_names': 'SELECT product_name FROM public.products WHERE price_cents=(SELECT max(price_cents) FROM public.products)',
                'first_products': 'SELECT product_sku FROM public.products ORDER BY product_sku LIMIT 5',
            }.items():
                facts[key] = [list(row) for row in conn.exec_driver_sql(query)]
    finally:
        engine.dispose()
    audit = audit_quality('loaded_business_data')
    failures = []
    with AirflowClient() as airflow:
        runs = sorted((r for r in airflow.list_dag_runs('orders_ingestion') if r['state'] == 'failed'),
                      key=lambda r: r['end_date'], reverse=True)
        for run in runs:
            run_id = run['dag_run_id']
            tasks = airflow.get_task_instances('orders_ingestion', run_id)
            failed = next((t for t in tasks if t['state'] == 'failed'), None)
            excerpt = []
            if failed:
                log = airflow.get_task_log('orders_ingestion', run_id, failed['task_id'], failed['try_number'])
                # Store only the validation error lines relevant to diagnosis.
                excerpt = [line[:500] for line in log['log_excerpt'].splitlines()
                           if any(word in line for word in ('missing column', 'requires a string', 'nonnegative integer'))][-3:]
            failures.append(dict(run_id=run_id, end=run['end_date'], states={t['task_id']:t['state'] for t in tasks}, evidence=excerpt))
    return dict(as_of=datetime.now(timezone.utc).isoformat(), tables=tables, facts=facts, quality=audit, failures=failures)


if __name__ == '__main__':
    print(json.dumps(references(), default=str, indent=2))
