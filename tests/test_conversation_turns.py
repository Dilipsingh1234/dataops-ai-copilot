"""Mocked HTTP checks for durable turn admission and timeout handling."""

from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from backend.main import app, SUPERVISOR_SLOT
from backend.session_auth import require_csrf
from backend.conversation_turns import response_text


class ConversationResponseTextTest(unittest.TestCase):
    def test_store_breakdown_falls_back_to_verified_counts(self):
        result = {'specialist': 'text_to_sql', 'specialist_result': {'status': 'partial',
                  'columns': ['store_id', 'store_name', 'order_count'],
                  'rows': [['a', 'Philadelphia', 40813], ['b', 'Brooklyn', 22355]]}}
        self.assertEqual(response_text(result), 'Philadelphia: 40,813 orders\nBrooklyn: 22,355 orders')

    def test_quality_summary_uses_selected_deterministic_count(self):
        result = {'specialist': 'data_quality', 'specialist_result': {
            'grounded_explanation': 'Rule loaded.duplicate_ids returned pass.',
            'evidence_references': [{'rule_id': 'loaded.duplicate_ids'}],
            'deterministic_findings': [{'rule_id': 'loaded.duplicate_ids', 'affected_count': 0}]}}
        self.assertEqual(response_text(result), 'The duplicate IDs check found 0 affected records.')
    def test_rag_answers_and_missing_evidence_remain_truthful(self):
        for status in ('ok', 'partial'):
            self.assertEqual(response_text({'specialist': 'rag', 'status': status, 'specialist_result': {'answer': 'A documented explanation.'}}), 'A documented explanation.')
        self.assertEqual(response_text({'specialist': 'rag', 'status': 'partial', 'specialist_result': {'answer': '', 'limitations': ['No documentation evidence was found.']}}), 'No documentation evidence was found.')
        self.assertEqual(response_text({'status': 'clarification_required', 'specialist_result': {'message': 'Which period should I check?'}}), 'Which period should I check?')
        self.assertNotIn('stored evidence', response_text({'status': 'unavailable'}))

    def test_combined_investigation_includes_existing_limitations(self):
        result = {'sections': [
            {'specialist': 'pipeline', 'result': {'answer': {'likely_cause': 'The task failed.', 'suggested_fix': 'Inspect the input.', 'evidence_limitations': 'Logs are partial.'}}},
            {'specialist': 'data_quality', 'result': {'grounded_explanation': 'The batch has a missing field.'}},
        ], 'limitations': ['The run and batch relationship is unverified.']}
        answer = response_text(result)
        self.assertIn('The task failed.', answer)
        self.assertIn('The batch has a missing field.', answer)
        self.assertIn('relationship is unverified', answer)


class ConversationTurnAPITest(unittest.TestCase):
    def setUp(self):
        self.client = self.enterContext(TestClient(app))
        self.addCleanup(app.dependency_overrides.clear)
        app.dependency_overrides[require_csrf] = lambda: 'local_user'
        self.url = f'/api/conversations/{uuid4()}/turns'
        self.body = {'api_version': '1', 'question': 'How many orders?'}
        self.headers = {'Idempotency-Key': 'abcdefghijklmnop'}

    def test_replay_and_invalid_key_do_not_dispatch(self):
        existing = {'turn_id': str(uuid4()), 'status': 'pending', 'created': False,
                    'assistant_status': None, 'assistant_content': None, 'evidence': None}
        with patch('backend.main.lookup_turn', return_value=existing), patch('backend.main.execute_turn') as execute:
            response = self.client.post(self.url, json=self.body, headers=self.headers)
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json()['created'])
            self.assertEqual(self.client.post(self.url, json=self.body).status_code, 422)
            execute.assert_not_called()

    def test_authentication_and_origin_are_required(self):
        app.dependency_overrides.clear()
        with patch('backend.main.lookup_turn') as lookup:
            self.assertEqual(self.client.post(self.url, json=self.body, headers=self.headers).status_code, 403)
            self.assertEqual(self.client.post(self.url, json=self.body, headers={**self.headers, 'Origin': 'http://127.0.0.1:5173'}).status_code, 403)
            self.assertEqual(self.client.post(self.url, json=self.body, headers={**self.headers, 'Origin': 'http://evil.test', 'X-CSRF-Token': 'invalid'}).status_code, 403)
            lookup.assert_not_called()

    def test_saturation_does_not_reserve(self):
        with patch('backend.main.lookup_turn', return_value=None), patch('backend.main.execute_turn') as execute:
            self.assertTrue(SUPERVISOR_SLOT.acquire(blocking=False))
            try:
                self.assertEqual(self.client.post(self.url, json=self.body, headers=self.headers).status_code, 429)
            finally:
                SUPERVISOR_SLOT.release()
            execute.assert_not_called()

    def test_startup_failure_releases_slot_and_sanitizes(self):
        with patch('backend.main.lookup_turn', return_value=None), \
             patch('backend.main.SUPERVISOR_EXECUTOR.submit', side_effect=RuntimeError('dummy-secret')):
            response = self.client.post(self.url, json=self.body, headers=self.headers)
            self.assertEqual(response.status_code, 503)
            self.assertNotIn('dummy-secret', response.text)
            self.assertTrue(SUPERVISOR_SLOT.acquire(blocking=False))
            SUPERVISOR_SLOT.release()

    def test_timeout_retains_slot_until_worker_finishes(self):
        entered, release, finished = Event(), Event(), Event()
        def work(*args):
            entered.set()
            release.wait(5)
            finished.set()
            return {'turn_id': str(uuid4()), 'status': 'completed', 'created': True,
                    'assistant_status': 'completed', 'assistant_content': 'answer', 'evidence': {}}
        with patch('backend.main.lookup_turn', return_value=None), patch('backend.main.execute_turn', side_effect=work), \
             patch('backend.main.settings', SimpleNamespace(response_wait_seconds=0.05)):
            try:
                self.assertEqual(self.client.post(self.url, json=self.body, headers=self.headers).status_code, 504)
                self.assertTrue(entered.is_set())
                self.assertEqual(self.client.post(self.url, json=self.body, headers=self.headers).status_code, 429)
            finally:
                release.set()
                self.assertTrue(finished.wait(5))


if __name__ == '__main__':
    unittest.main()
