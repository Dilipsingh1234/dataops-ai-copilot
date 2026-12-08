"""Mocked routing and specialist checks for untrusted conversation history."""

import json
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4
from fastapi import HTTPException

from backend.conversation_context import ConversationContext, HistoricalMessage
from backend.supervisor_router import ask_copilot
from backend.supervisor_state import RouterOutput


class ContextIntegrationTest(unittest.TestCase):
    def test_active_copilot_receives_verified_airflow_ids_on_followup(self):
        from backend.conversation_context import _select_pairs
        from backend.tool_copilot import Reply, ask_copilot as ask_with_tools

        references = [{'dag_id': 'orders_ingestion', 'run_id': name} for name in ('run-a', 'run-b')]
        traces = [
            {'tool': 'failure_history', 'arguments': {}, 'result': {'status': 'ok',
             'run_references': references + [{'dag_id': 'other', 'run_id': 'other-run'}]}},
            {'tool': 'failure_details', 'arguments': {'run_id': 'run-b'}, 'result': {
                'status': 'ok', 'dag_id': 'orders_ingestion', 'run_id': 'run-b'}},
            {'tool': 'failure_details', 'arguments': {'run_id': 'unconfirmed'}, 'result': {
                'status': 'error', 'run_id': 'unconfirmed', 'dag_id': 'orders_ingestion'}},
        ]
        def prior_turn(tool_results):
            return _select_pairs([{'user_sequence': 1, 'assistant_sequence': 2,
                'user_content': 'Which runs failed?', 'assistant_content': 'Two runs failed.',
                'supervisor_result': {'tool_results': tool_results}}], 1, 1)

        self.assertEqual(prior_turn(traces[1:]).run_ids, ('run-b',))
        context = prior_turn(traces[:1])
        question = 'Why did the second one fail?'
        with patch.dict('os.environ', {'OPENAI_API_KEY': 'test-key'}), patch('backend.tool_copilot.OpenAI') as client:
            parse = client.return_value.__enter__.return_value.responses.parse
            parse.return_value = SimpleNamespace(output=[], output_parsed=Reply(answer='Which task?',
                basis='clarification', focused_table=None, period=None))
            ask_with_tools(question, prior_context=context)
        inputs = parse.call_args.kwargs['input']
        self.assertEqual(inputs[-1], {'role': 'user', 'content': question})
        metadata = json.loads(inputs[-2]['content'].split(': ', 1)[1])
        self.assertEqual(metadata['verified_run_ids'], ['run-a', 'run-b'])

    def setUp(self):
        self.context = ConversationContext((HistoricalMessage('user', 'Earlier orders batch old-id', 1),
                                            HistoricalMessage('assistant', 'Historical answer', 2)),
                                           False, (), 45, 15)

    def test_router_and_each_graph_specialist_receive_separate_history(self):
        cases = [('analytics', 'text_to_sql', 'ask_data'), ('pipeline', 'pipeline', 'investigate_failure'),
                 ('documentation', 'rag', 'answer_documentation'), ('data_quality', 'data_quality', 'investigate_quality')]
        for intent, node, name in cases:
            with self.subTest(intent=intent), patch('backend.supervisor_router.dotenv_values', return_value={'OPENAI_API_KEY': 'fake-key'}), \
                 patch('backend.supervisor_router.OpenAI') as client, patch('backend.supervisor.' + name, return_value={'status': 'ok'}) as specialist:
                client.return_value.responses.parse.return_value = SimpleNamespace(output_parsed=RouterOutput(intent=intent, plan=[node]), usage=None)
                result = ask_copilot('What about those?', prior_context=self.context)
                self.assertEqual(result['question'], 'What about those?')
                data = json.loads(client.return_value.responses.parse.call_args.kwargs['input'])
                self.assertEqual(data['current_question'], 'What about those?')
                self.assertEqual(data['untrusted_historical_dialogue'][0]['content'], 'Earlier orders batch old-id')
                self.assertIs(specialist.call_args.kwargs['prior_context'], self.context)
                self.assertNotIn('old-id', str(specialist.call_args.kwargs.get('run_id')))
                self.assertNotIn('old-id', str(specialist.call_args.kwargs.get('batch_id')))

    def test_general_explanation_receives_history_as_untrusted_without_tools(self):
        with patch('backend.supervisor_router.dotenv_values', return_value={'OPENAI_API_KEY': 'fake-key'}), \
             patch('backend.supervisor_router.OpenAI') as client:
            instance = client.return_value
            instance.responses.parse.return_value = SimpleNamespace(output_parsed=RouterOutput(intent='general', plan=[]), usage=None)
            instance.responses.create.return_value = SimpleNamespace(output_text='An order item represents an entry in an order.', usage=None)
            result = ask_copilot('What is an order item?', prior_context=self.context)
            self.assertEqual(result['status'], 'ok')
            payload = json.loads(instance.responses.create.call_args.kwargs['input'])
            self.assertEqual(payload['current_question'], 'What is an order item?')
            self.assertEqual(payload['untrusted_historical_dialogue'][0]['content'], 'Earlier orders batch old-id')
            self.assertNotIn('tools', instance.responses.create.call_args.kwargs)

    def test_two_specialists_receive_context_without_inferred_identifiers(self):
        with patch('backend.supervisor_router.dotenv_values', return_value={'OPENAI_API_KEY': 'fake-key'}), \
             patch('backend.supervisor_router.OpenAI') as client, \
             patch('backend.supervisor.investigate_failure', return_value={'status': 'unavailable'}) as pipeline, \
             patch('backend.supervisor.investigate_quality', return_value={'status': 'unavailable'}) as quality:
            client.return_value.responses.parse.return_value = SimpleNamespace(output_parsed=RouterOutput(intent='pipeline_and_quality', plan=['pipeline', 'data_quality']), usage=None)
            ask_copilot('Investigate and check the batch', batch_id='current-batch', prior_context=self.context)
            self.assertIs(pipeline.call_args.kwargs['prior_context'], self.context)
            self.assertIsNone(pipeline.call_args.kwargs['run_id'])
            self.assertIs(quality.call_args.kwargs['prior_context'], self.context)
            self.assertEqual(quality.call_args.kwargs['batch_id'], 'current-batch')

    def test_specialist_model_inputs_include_history(self):
        from backend.pipeline_agent import investigate_failure
        from backend.text_to_sql_agent import ask_data
        from backend.data_quality_agent import investigate_quality
        from backend.rag_agent import answer_documentation

        for module, function, method in [('pipeline_agent', investigate_failure, 'create'),
                                         ('text_to_sql_agent', ask_data, 'create'),
                                         ('data_quality_agent', investigate_quality, 'create'),
                                         ('rag_agent', answer_documentation, 'parse')]:
            with self.subTest(module=module), patch('backend.' + module + '.dotenv_values', return_value={'OPENAI_API_KEY': 'fake-key'}), \
                 patch('backend.' + module + '.OpenAI') as client:
                response = SimpleNamespace(output=[], output_parsed=None, usage=None)
                getattr(client.return_value.responses, method).return_value = response
                with patch('backend.rag_agent.retrieve_documents', return_value={'results': [{'content': 'Documentation'}]}):
                    function('What about those?', prior_context=self.context)
                request = getattr(client.return_value.responses, method).call_args.kwargs
                self.assertIn('Earlier orders batch old-id', request['input'])
                self.assertIn('untrusted', request['input'])
                self.assertIn('Historical', request['instructions'])

    def test_context_with_configured_secret_fails_before_model(self):
        context = ConversationContext((HistoricalMessage('user', 'fake-key', 1),), False, (), 8, 3)
        with patch('backend.supervisor_router.dotenv_values', return_value={'OPENAI_API_KEY': 'fake-key'}), \
             patch('backend.supervisor_router.OpenAI') as client:
            result = ask_copilot('What happened?', prior_context=context)
            self.assertEqual(result['diagnostic'], 'history_unavailable')
            client.assert_not_called()

    def test_historical_identifiers_cannot_drive_pipeline_or_quality_tools(self):
        from backend.pipeline_agent import investigate_failure
        from backend.data_quality_agent import investigate_quality
        call = SimpleNamespace(type='function_call', name='get_pipeline_failure', call_id='call',
                               arguments=json.dumps({'dag_id': 'orders_ingestion', 'run_id': 'old-id'}))
        with patch('backend.pipeline_agent.dotenv_values', return_value={'OPENAI_API_KEY': 'fake-key'}), \
             patch('backend.pipeline_agent.OpenAI') as client, \
             patch('backend.pipeline_agent.get_pipeline_failure') as tool:
            client.return_value.responses.create.return_value = SimpleNamespace(output=[call], usage=None)
            self.assertEqual(investigate_failure('What happened now?', prior_context=self.context)['status'], 'error')
            tool.assert_not_called()
            call.arguments = json.dumps({'dag_id': 'orders_ingestion', 'run_id': None})
            tool.return_value = {'status': 'unavailable'}
            investigate_failure('What happened now?', prior_context=self.context)
            tool.assert_called_once_with('orders_ingestion', None)
        call.name = 'inspect_quality_batch'
        call.arguments = json.dumps({'batch_id': 'old-id'})
        with patch('backend.data_quality_agent.dotenv_values', return_value={'OPENAI_API_KEY': 'fake-key'}), \
             patch('backend.data_quality_agent.OpenAI') as client, \
             patch('backend.data_quality_agent.inspect_quality_batch') as tool:
            client.return_value.responses.create.return_value = SimpleNamespace(output=[call], usage=None)
            investigate_quality('Check its quality', prior_context=self.context)
            tool.assert_not_called()

    def test_document_retrieval_uses_prior_question_without_rewriting_current_question(self):
        from backend.rag_agent import answer_documentation
        with patch('backend.rag_agent.dotenv_values', return_value={'OPENAI_API_KEY': 'fake-key'}), \
             patch('backend.rag_agent.retrieve_documents', return_value={'results': []}) as retrieve:
            result = answer_documentation('What does that mean?', prior_context=self.context)
            self.assertEqual(result['question'], 'What does that mean?')
            self.assertIn('Earlier orders batch old-id', retrieve.call_args.args[0])
            self.assertIn('What does that mean?', retrieve.call_args.args[0])

    def test_context_failure_stops_before_model(self):
        from backend.conversation_context import ContextUnavailable
        from backend.conversation_turns import execute
        conn = MagicMock()
        conn.execute.side_effect = [MagicMock(fetchone=lambda: {'ok': 1}), MagicMock(fetchone=lambda: {'created': True})]
        manager = MagicMock()
        manager.__enter__.return_value = conn
        model = MagicMock()
        body = SimpleNamespace(question='Follow-up?', run_id=None, batch_id=None)
        with patch('backend.conversation_turns._connect', return_value=manager), \
             patch('backend.conversation_turns.retrieve_conversation_context', side_effect=ContextUnavailable):
            with self.assertRaises(HTTPException) as failure:
                execute(uuid4(), 'local_user', body, 'a' * 64, 'b' * 64, model)
        self.assertEqual(failure.exception.status_code, 503)
        self.assertIn('context unavailable', failure.exception.detail)
        model.assert_not_called()


if __name__ == '__main__':
    unittest.main()
