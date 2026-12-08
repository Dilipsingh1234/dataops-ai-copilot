"""Live metadata and exact counts for relations available to the analytics reader."""

from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError

from backend.sql_executor import reader_engine
from backend.sql_schema import approved_columns


def discover_database(include_counts=False):
    """Intersect live grants and columns with the application's business-data policy."""
    engine = None
    try:
        engine = reader_engine()
        with engine.connect() as conn, conn.begin():
            conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            conn.exec_driver_sql("SET LOCAL statement_timeout = '5000ms'")
            database = conn.exec_driver_sql("SELECT current_database()").scalar_one()
            approved = approved_columns()
            relations = conn.execute(text("""
                SELECT c.relname, c.relkind FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m')
                  AND c.relname = ANY(:approved) AND has_any_column_privilege(c.oid,'SELECT')
                ORDER BY c.relname
            """), {"approved": list(approved)}).all()
            inspector = inspect(conn)
            granted = {}
            for name, column in conn.execute(text("""
                SELECT table_name, column_name FROM information_schema.columns
                WHERE table_schema='public' AND table_name = ANY(:approved)
                  AND has_column_privilege(format('%I.%I', table_schema, table_name), column_name, 'SELECT')
            """), {"approved": list(approved)}):
                if column in approved[name]:
                    granted.setdefault(name, set()).add(column)
            tables = {}
            for name, kind in relations:
                policy = granted.get(name)
                if not policy:
                    continue
                columns = {column['name']: str(column['type'])
                           for column in inspector.get_columns(name, schema='public')
                           if column['name'] in policy}
                primary = inspector.get_pk_constraint(name, schema='public')['constrained_columns']
                relationships = []
                for key in inspector.get_foreign_keys(name, schema='public'):
                    target = key['referred_table']
                    if (key['referred_schema'] in (None, 'public') and target in granted
                            and set(key['constrained_columns']) <= columns.keys()
                            and set(key['referred_columns']) <= granted[target]):
                        relationships.append({'columns': key['constrained_columns'], 'table': target,
                                              'references': key['referred_columns']})
                table = {'kind': 'view' if kind in ('v', 'm') else 'table', 'columns': columns,
                         'primary_key': primary if set(primary) <= columns.keys() else [], 'foreign_keys': relationships}
                if include_counts:
                    # Relation names passed both the operator policy and the reader's grants.
                    table['row_count'] = conn.exec_driver_sql(f'SELECT count(*) FROM public."{name}"').scalar_one()
                tables[name] = table
            catalog = {'database': database, 'schema': 'public', 'tables': tables, 'relation_count': len(tables)}
            if include_counts:
                catalog['row_counts_descending'] = sorted(
                    ({'table': name, 'rows': relation['row_count']} for name, relation in tables.items()),
                    key=lambda item: (-item['rows'], item['table']))
            return catalog
    except (SQLAlchemyError, ValueError) as exc:
        code = getattr(getattr(exc, 'orig', None), 'sqlstate', None)
        return {'error': {'57014': 'query_timeout', '42501': 'permission_denied'}.get(code, 'database_unavailable')}
    finally:
        if engine is not None:
            engine.dispose()
