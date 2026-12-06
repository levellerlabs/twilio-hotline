import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from twilio.request_validator import RequestValidator

import app

URL = 'wss://demo.example/api/ws'
TEST_TOKEN = 'local-fixture-not-a-credential'


class SecurityTests(unittest.TestCase):
    def setUp(self):
        settings = patch.dict('os.environ', {'TWILIO_AUTH_TOKEN': TEST_TOKEN, 'TWILIO_WEBSOCKET_URL': URL})
        settings.start()
        self.addCleanup(settings.stop)
        self.client = TestClient(app.app)
        self.signed_headers = {'x-twilio-signature': RequestValidator(TEST_TOKEN).compute_signature(URL, {})}

    def expect_rejected(self, headers=None, code=1008):
        with self.assertRaises(WebSocketDisconnect) as context:
            with self.client.websocket_connect('/api/ws', headers=dict(headers or {})):
                self.fail('Unexpected successful handshake')
        self.assertEqual(context.exception.code, code)

    def test_required_signature(self):
        self.expect_rejected()
        self.expect_rejected({'x-twilio-signature': 'invalid'})

    def test_concurrency_limit(self):
        with patch.object(app, 'MAX_SESSIONS', 0):
            self.expect_rejected(self.signed_headers, code=1013)

    def test_valid_call_and_message_size(self):
        with self.client.websocket_connect('/api/ws', headers=dict(self.signed_headers)) as ws:
            ws.send_json([])
            ws.send_json({'type': 'setup', 'customParameters': [1]})
            self.assertEqual(ws.receive_json()['type'], 'text')
            ws.send_json({'type': 'prompt', 'last': True, 'voicePrompt': 'hello'})
            self.assertEqual(ws.receive_json()['token'], 'You said: hello')
            ws.send_text('a' * (app.MAX_MESSAGE + 1))
            self.assertEqual(ws.receive()['code'], 1009)
        self.assertEqual(app.active_sessions, 0)

    def test_binary_rejected(self):
        with self.client.websocket_connect('/api/ws', headers=dict(self.signed_headers)) as ws:
            ws.send_bytes(b'fixture')
            self.assertEqual(ws.receive()['code'], 1003)

    def test_idle_cleanup(self):
        with patch.object(app, 'IDLE_SECONDS', 0.02):
            with self.client.websocket_connect('/api/ws', headers=dict(self.signed_headers)) as ws:
                self.assertEqual(ws.receive()['code'], 1000)
        self.assertEqual(app.active_sessions, 0)
