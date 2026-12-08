"""Regressions for the orchestration path used by both HTTP endpoints."""

import json
import os
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from backend.conversation_context import _tool_reminder
from backend.sql_validator import validate_sql, SQLValidationError
from backend.tool_copilot import ask_copilot, Reply


class ToolCopilotTest(unittest.TestCase):
    def test_operator_approved_columns_only(self):
        with patch.dict(os.environ, {'COPILOT_EXTRA_RELATIONS': '{"shipments":["region"]}'}):
            sql = validate_sql('SELECT * FROM shipments')
            self.assertIn('"region"', sql)
            self.assertNotIn('*', sql)
            for query in ('SELECT private_note FROM shipments', 'SELECT * FROM conversation_sessions',
                          'DELETE FROM shipments', 'SELECT * FROM pg_catalog.pg_class'):
                with self.assertRaises(SQLValidationError):
                    validate_sql(query)
        for bad in ('not-json', '{"conversation_messages":["content"]}', '{"customers":["password"]}'):
            with patch.dict(os.environ, {'COPILOT_EXTRA_RELATIONS': bad}), self.assertRaises(SQLValidationError):
                validate_sql('SELECT 1')

    def test_domain_redirect_uses_model_wording(self):
        reply = Reply(basis='outside_domain', focused_table=None, period=None,
                      answer='My remit here is data engineering. I can help investigate the order pipeline.')
        with patch.dict(os.environ, {'OPENAI_API_KEY': 'test-key'}), patch('backend.tool_copilot.OpenAI') as client:
            parse = client.return_value.__enter__.return_value.responses.parse
            parse.return_value = SimpleNamespace(output=[], output_parsed=reply)
            result = ask_copilot('What is the capital of France?')
        self.assertEqual(result['status'], 'unsupported')
        self.assertEqual(result['message'], reply.answer)
        self.assertIn('For outside_domain', Reply.model_fields['answer'].description)

    def test_reminder_preserves_catalog_filters_and_results_as_complete_json(self):
        catalog = {'database': 'example', 'schema': 'public', 'tables': {
            'shipments': {'columns': {'region': 'TEXT'}, 'row_count': 7}}}
        def reminder(name, args, result):
            raw = _tool_reminder(1, {'tool': name, 'arguments': args, 'result': result})
            self.assertLessEqual(len(raw.encode()), 1800)
            return json.loads(raw)
        saved = reminder('discover_database', {}, catalog)['observations']
        self.assertEqual(saved['tables']['shipments'], {'columns': ['region'], 'rows': 7})
        self.assertEqual(saved['database'], 'example')
        sql = 'SELECT region FROM shipments WHERE region = \'east\''
        query = reminder('query_database', {'proposed_sql': sql}, {'columns':['region'], 'rows':[['east']]})
        self.assertEqual(query['arguments']['proposed_sql'], sql)
        self.assertEqual(query['observations']['first_rows'], [['east']])
        large = reminder('query_database', {}, {'rows': [['x' * 3000]]})
        self.assertTrue(large['details_omitted'])

    def test_document_answer_must_select_retrieved_citation(self):
        call = SimpleNamespace(type='function_call', name='search_documentation', call_id='id',
                               arguments='{"question":"How is revenue defined?"}')
        doc = {'chunk_id':'d1', 'source_path':'docs/business_metrics.md', 'heading_path':'Revenue'}
        reply = Reply(basis='current_evidence', focused_table=None, period=None, answer='Count each order once.')
        def response(final):
            return SimpleNamespace(output=[], output_parsed=final)
        from backend.tool_copilot import DocumentSearch
        with patch.dict(os.environ, {'OPENAI_API_KEY':'test-key'}), patch('backend.tool_copilot.OpenAI') as client, \
             patch.dict('backend.tool_copilot.TOOLS', {'search_documentation': (
                 DocumentSearch, lambda question: {'results':[doc]}, 'Search docs')}):
            parse = client.return_value.__enter__.return_value.responses.parse
            parse.side_effect = [SimpleNamespace(output=[call]), response(reply),
                                 response(reply.model_copy(update={'cited_chunks':['d1']}))]
            result = ask_copilot('How is revenue defined?')
        self.assertEqual(result['status'], 'ok')
        self.assertIn('docs/business_metrics.md — Revenue', result['message'])
        self.assertEqual(parse.call_count, 3)
