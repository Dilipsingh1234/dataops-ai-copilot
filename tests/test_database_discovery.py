"""Prove that operator approval and real database privileges both constrain new tables."""

import json
import os
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine, text

from backend.database_discovery import discover_database
from backend.sql_executor import execute_sql


@unittest.skipUnless(os.environ.get('CONVERSATION_TEST_DATABASE_URL'), 'isolated PostgreSQL cluster not configured')
class DiscoveryTest(unittest.TestCase):
    def test_new_relation_requires_approval_and_column_grants(self):
        admin = create_engine(os.environ['CONVERSATION_TEST_DATABASE_URL'])
        self.addCleanup(admin.dispose)
        with admin.begin() as conn:
            conn.exec_driver_sql('CREATE ROLE discovery_fixture_reader LOGIN')
            conn.execute(text("ALTER ROLE discovery_fixture_reader PASSWORD 'disposable-test-only'"))
            conn.exec_driver_sql('CREATE TABLE public.shipments (region text, private_note text)')
            conn.exec_driver_sql("INSERT INTO public.shipments VALUES ('west', 'withheld')")
            conn.exec_driver_sql('GRANT SELECT(region) ON public.shipments TO discovery_fixture_reader')
        def clean():
            with admin.begin() as conn:
                conn.exec_driver_sql('DROP TABLE public.shipments')
                conn.exec_driver_sql('DROP ROLE discovery_fixture_reader')
        self.addCleanup(clean)
        url = admin.url.set(username='discovery_fixture_reader',password='disposable-test-only')
        def reader():
            return create_engine(url)
        with patch('backend.database_discovery.reader_engine', side_effect=reader), \
             patch('backend.sql_executor.reader_engine', side_effect=reader), \
             patch.dict(os.environ, {'COPILOT_EXTRA_RELATIONS':'{}'}):
            self.assertEqual(discover_database()['tables'], {})
            self.assertEqual(execute_sql('SELECT region FROM shipments'), {'error':'invalid_sql'})
            with patch.dict(os.environ, {'COPILOT_EXTRA_RELATIONS':json.dumps({'shipments':['region']})}):
                catalog = discover_database(include_counts=True)
                self.assertEqual(catalog['tables']['shipments']['columns'], {'region':'TEXT'})
                self.assertEqual(catalog['row_counts_descending'], [{'table':'shipments','rows':1}])
                self.assertEqual(execute_sql('SELECT * FROM shipments')['rows'], [['west']])
                self.assertEqual(execute_sql('SELECT private_note FROM shipments'), {'error':'invalid_sql'})
            with patch.dict(os.environ, {'COPILOT_EXTRA_RELATIONS':json.dumps({'shipments':['region','private_note']})}):
                self.assertEqual(list(discover_database()['tables']['shipments']['columns']), ['region'])
                self.assertEqual(execute_sql('SELECT private_note FROM shipments'), {'error':'permission_denied'})
