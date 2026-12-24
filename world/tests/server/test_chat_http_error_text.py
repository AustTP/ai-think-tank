"""Upstream HTTPError text on the model-call lanes.

The OpenRouter POST path reads the error body for breaker/quota
bookkeeping and re-raises, so a downstream handler's own e.read() gets
an exhausted stream and used to surface {"error": ""} -- the live
2026-12-24 village drill hit exactly that with a provider 400 ("small
is not a valid model ID" arrived as an empty string). _http_error_text
falls back to the stashed decode, then to a non-empty generic message.
"""
import io
import os
import sys
import unittest
import urllib.error
from unittest import mock

from fastapi.testclient import TestClient

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import serve  # noqa: E402
import test_serve_helpers as _helpers  # noqa: E402


def setUpModule():
    _helpers.setUpModule()
    _helpers._AUTH_PATCHER = mock.patch.object(
        serve, '_valid_agent_key_presented', return_value=True)
    _helpers._AUTH_PATCHER.start()


def tearDownModule():
    _helpers._AUTH_PATCHER.stop()
    _helpers.tearDownModule()


def _consumed_http_error(code=400, stashed=''):
    """An HTTPError whose body stream an intermediate layer already read."""
    err = urllib.error.HTTPError('https://openrouter.ai/api/v1/chat/completions',
                                 code, 'Bad Request', {}, io.BytesIO(b''))
    err.read()  # consume: the downstream read now returns b''
    if stashed:
        err.read_body_text = stashed
    return err


class HttpErrorText(unittest.TestCase):
    def test_readable_stream_wins(self):
        err = urllib.error.HTTPError('http://x', 400, 'Bad', {},
                                     io.BytesIO(b'{"error":"nope"}'))
        self.assertEqual(serve._http_error_text(err), '{"error":"nope"}')

    def test_stashed_body_used_when_stream_consumed(self):
        err = _consumed_http_error(stashed='{"error":{"message":"bad model"}}')
        self.assertEqual(serve._http_error_text(err),
                         '{"error":{"message":"bad model"}}')

    def test_generic_fallback_never_empty(self):
        err = _consumed_http_error(code=400)
        self.assertEqual(serve._http_error_text(err), 'upstream 400 error')


class ChatErrorSurface(unittest.TestCase):
    def setUp(self):
        self._patches = mock.patch.multiple(
            serve,
            verify_agent_key=mock.Mock(return_value=True),
            OPENROUTER_API_KEY='sk-test',
            credits_pause_active=mock.Mock(return_value=False),
            log_action=mock.Mock(),
            check_rate_limit=mock.Mock(return_value=True),
        )
        self._patches.start()
        self.client = TestClient(serve.app)

    def tearDown(self):
        self._patches.stop()

    def _chat(self, call):
        with mock.patch.object(serve, '_call_openrouter_sync', side_effect=call):
            return self.client.post('/api/chat', json={
                'model': 'm', 'agentId': 'theo',
                'messages': [{'role': 'user', 'content': 'hi'}]},
                headers={'X-Agent-Key': 'k'})

    def test_consumed_body_surfaces_the_stashed_text(self):
        stashed = '{"error":{"message":"small is not a valid model ID","code":400}}'
        resp = self._chat(_consumed_http_error(400, stashed))
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json().get('error'), stashed)

    def test_consumed_body_without_stash_is_never_empty(self):
        resp = self._chat(_consumed_http_error(400))
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json().get('error'), 'upstream 400 error')


if __name__ == '__main__':
    unittest.main()
