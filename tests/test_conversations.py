"""Mocked HTTP checks for local conversation endpoints."""

import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from backend.main import app
from backend.conversations import _cursor_decode, _cursor_encode
from backend.session_auth import require_csrf, require_session


class ConversationsAPITest(unittest.TestCase):
    def setUp(self):
        self.client = self.enterContext(TestClient(app))
        self.addCleanup(app.dependency_overrides.clear)

    def test_authentication_and_csrf_required(self):
        self.assertEqual(self.client.get('/api/conversations').status_code, 401)
        self.assertEqual(self.client.post('/api/conversations', json={}).status_code, 403)
        self.assertEqual(self.client.patch(f'/api/conversations/{uuid4()}', json={'title': 'x'}).status_code, 403)
        self.assertEqual(self.client.delete(f'/api/conversations/{uuid4()}').status_code, 403)

    def test_safe_validation_and_storage_error(self):
        app.dependency_overrides[require_session] = lambda: 'local_user'
        app.dependency_overrides[require_csrf] = lambda: 'local_user'
        for body in ({'title': ' '}, {'title': 'x' * 121}, {'owner_id': 'other'}, {'title': 5}):
            self.assertEqual(self.client.post('/api/conversations', json=body).status_code, 422)
        for url in ('/api/conversations?limit=51', '/api/conversations?limit=0', '/api/conversations?cursor=bad', '/api/conversations/not-a-uuid'):
            self.assertEqual(self.client.get(url).status_code, 422)
        with patch('backend.conversations._connect', side_effect=OSError('dummy-secret')):
            response = self.client.get('/api/conversations')
            self.assertEqual(response.status_code, 503)
            self.assertNotIn('dummy-secret', response.text)

    def test_cursor_round_trip_and_malformed_fields(self):
        identifier = uuid4()
        token = _cursor_encode({'kind': 'conversations', 'time': '2025-01-01T00:00:00+00:00', 'id': str(identifier), 'search': '😀' * 120})
        self.assertLessEqual(len(token), 1024)
        self.assertEqual(_cursor_decode(token, 'conversations')['id'], identifier)
        app.dependency_overrides[require_session] = lambda: 'local_user'
        malformed = _cursor_encode({'kind': 'conversations', 'time': [], 'id': [], 'search': ''})
        self.assertEqual(self.client.get('/api/conversations', params={'cursor': malformed}).status_code, 422)


if __name__ == '__main__':
    unittest.main()
