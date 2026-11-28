import unittest
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import UUID

from sqlalchemy.exc import DBAPIError

from backend.sql_executor import _serialize, execute_sql


class SQLExecutorTest(unittest.TestCase):
    def setUp(self):
        self.env = patch('backend.sql_executor.dotenv_values', return_value={
            'POSTGRES_DB': 'dataops', 'TEXT_TO_SQL_READER_PASSWORD': 'test-secret'})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.factory = patch('backend.sql_executor.create_engine')
        self.create_engine = self.factory.start()
        self.addCleanup(self.factory.stop)
        self.engine = self.create_engine.return_value
        self.connection = self.engine.connect.return_value.__enter__.return_value
        self.result = self.connection.exec_driver_sql.return_value.__enter__.return_value
        self.result.keys.return_value = ['value']
        self.result.fetchmany.return_value = [(i,) for i in range(101)]

    def test_cap_and_restricted_engine(self):
        result = execute_sql('SELECT customer_name FROM customers')
        self.assertEqual(result['row_count'], 100)
        self.assertTrue(result['truncated'])
        self.assertIn('LIMIT 101', result['executed_sql'])
        self.assertEqual(self.create_engine.call_args.args[0].username, 'text_to_sql_reader')
        self.result.fetchmany.assert_called_once_with(101)
        self.engine.dispose.assert_called_once()

    def test_smaller_limit_preserved(self):
        self.result.fetchmany.return_value = [('x',)]
        result = execute_sql('SELECT customer_name FROM customers LIMIT 1')
        self.assertIn('LIMIT 1', result['executed_sql'])
        self.assertFalse(result['truncated'])

    def test_unsafe_sql_does_not_connect(self):
        for query in ('SELECT * FROM ingestion_batches', 'DELETE FROM customers',
                      'SELECT * FROM customers; DROP TABLE customers'):
            self.assertEqual(execute_sql(query), {'error': 'invalid_sql'})
        self.create_engine.assert_not_called()

    def test_safe_database_errors(self):
        for code, expected in [('42501', 'permission_denied'), ('57014', 'timeout'),
                               ('08006', 'database_unavailable')]:
            with self.subTest(code=code):
                error = Exception('test-secret')
                error.sqlstate = code
                self.connection.exec_driver_sql.side_effect = DBAPIError('secret', {}, error)
                self.assertEqual(execute_sql('SELECT 1'), {'error': expected})
        self.engine.dispose.assert_called()

    def test_json_safe_values(self):
        self.assertIsNone(_serialize(None))
        self.assertEqual(_serialize(Decimal('1.20')), '1.20')
        self.assertEqual(_serialize(date(2020, 1, 2)), '2020-01-02')
        self.assertEqual(_serialize(datetime(2020, 1, 2, 3, 4)), '2020-01-02T03:04:00')
        self.assertEqual(_serialize(UUID(int=0)), '00000000-0000-0000-0000-000000000000')


if __name__ == '__main__':
    unittest.main()
