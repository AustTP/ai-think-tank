"""Device bridge (427, 2026-12-18): contract tests.

The bridge is the tank's hands on the operator's machines via a call-home
connector. Its invariants:
- The device token authorizes poll/results; nothing else does.
- act is not reachable from an agent path in v1 (operator session only for
  /api/device/request, and only devices whose capabilities grant act).
- The observe round trip goes pending -> claimed -> done and the wait
  helper degrades gracefully when the connector is offline.
- The connector's mock backend answers observe with text + frame digest and
  refuses act.
"""
import importlib.util
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402


def _load_connector():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))), 'tools', 'freefall_connector.py')
    spec = importlib.util.spec_from_file_location('freefall_connector', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeRequest:
    def __init__(self, body=None, cookies=None, headers=None, query=None):
        self._body = body or {}
        self.cookies = cookies or {}
        # Starlette Headers are case-insensitive; plain dicts are not. The
        # bridge reads header names in lowercase, so normalize here to model
        # the real header object faithfully.
        self.headers = {str(k).lower(): v for k, v in (headers or {}).items()}
        self.query_params = query or {}

    async def json(self):
        return self._body


class DeviceBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_file = os.path.join(self.tmp.name, 'devices_test.db')
        self.conn = sqlite3.connect(self.db_file)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.addCleanup(self.tmp.cleanup)
        ctx = mock.patch.object(serve, 'DB_PATH', self.db_file)
        ctx.start()
        self.addCleanup(ctx.stop)
        serve._device_ensure()

    def _read(self, sql, *params):
        return self.conn.execute(sql, params).fetchall()

    def test_register_returns_token_once_and_rotates(self):
        with mock.patch.object(serve, 'verify_session', return_value=True), \
                mock.patch.object(serve, 'log_action'):
            out1 = serve.asyncio.run(serve.device_register(_FakeRequest(
                {'deviceId': 'mac1', 'capabilities': ['observe']})))
            token1 = serve.json.loads(out1.body)['token']
            out2 = serve.asyncio.run(serve.device_register(_FakeRequest(
                {'deviceId': 'mac1', 'capabilities': ['observe']})))
            token2 = serve.json.loads(out2.body)['token']
        self.assertTrue(token1 and token2)
        self.assertNotEqual(token1, token2, 're-registering rotates the token')
        rows = self._read('SELECT token FROM devices WHERE id = ?', 'mac1')
        self.assertEqual(rows[0]['token'], token2)

    def test_poll_requires_device_token(self):
        out = serve.asyncio.run(serve.device_poll(
            _FakeRequest(headers={}), ))
        self.assertEqual(out.status_code, 403)

    def test_observe_lifecycle_round_trip(self):
        with mock.patch.object(serve, 'verify_session', return_value=True), \
                mock.patch.object(serve, 'log_action'):
            out = serve.asyncio.run(serve.device_register(_FakeRequest(
                {'deviceId': 'mac2', 'capabilities': ['observe',
                                                      'act']})))
        token = serve.json.loads(out.body)['token']
        with mock.patch.object(serve, 'log_action'):
            command_id, error = serve._device_enqueue(
                'observe', 'mac2', {'question': 'deploy log?'},
                'player')
        self.assertIsNone(error)
        # Connector claims it.
        with mock.patch.object(serve, 'log_action'):
            poll = serve.asyncio.run(serve.device_poll(
                _FakeRequest(headers={'X-Device-Token': token})))
        commands = serve.json.loads(poll.body)['commands']
        self.assertEqual(len(commands), 1)
        self.assertEqual(commands[0]['kind'], 'observe')
        # Connector posts the result.
        with mock.patch.object(serve, 'log_action'):
            posted = serve.asyncio.run(serve.device_results(_FakeRequest(
                {'results': [{'commandId': commands[0]['id'], 'ok': True,
                              'payload': {'ok': True, 'text': 'screen text',
                                          'frame': {'sha256': 'ab' * 16}}}]},
                headers={'X-Device-Token': token})))
        self.assertEqual(serve.json.loads(posted.body)['stored'], 1)
        result = serve._device_wait_result(commands[0]['id'], timeout_s=1)
        self.assertTrue(result['ok'])
        self.assertEqual(result['text'], 'screen text')
        self.assertEqual(result['frame']['sha256'], 'ab' * 16)

    def test_wait_degrades_when_connector_offline(self):
        with mock.patch.object(serve, 'verify_session', return_value=True), \
                mock.patch.object(serve, 'log_action'):
            out = serve.asyncio.run(serve.device_register(_FakeRequest(
                {'deviceId': 'mac4', 'capabilities': ['observe']})))
            self.assertEqual(out.status_code, 200)
            command_id, error = serve._device_enqueue(
                'observe', 'mac4', {}, 'player')
        self.assertIsNone(error)
        result = serve._device_wait_result(command_id, timeout_s=0.5)
        self.assertFalse(result['ok'])
        self.assertIn('did not answer', result['error'])

    def test_enqueue_rejects_act_without_capability(self):
        with mock.patch.object(serve, 'verify_session', return_value=True), \
                mock.patch.object(serve, 'log_action'):
            serve.asyncio.run(serve.device_register(_FakeRequest(
                {'deviceId': 'mac3', 'capabilities': ['observe']})))
        command_id, error = serve._device_enqueue(
            'act', 'mac3', {'commands': ['click 100 100']}, 'player')
        self.assertIsNone(command_id)
        self.assertIn('does not grant act', error)

    def test_agent_observe_needs_agent_key(self):
        out = serve.asyncio.run(serve.device_agent_observe(_FakeRequest(
            {}, query={'agentId': 'nora'}, headers={})))
        self.assertEqual(out.status_code, 401)

    def test_connector_mock_backend_observes_and_refuses_act(self):
        conn_mod = _load_connector()
        backend = conn_mod.MockBackend()
        result = backend.call('observe', {})
        self.assertTrue(result['ok'])
        self.assertTrue(result['text'])
        self.assertTrue(result['frame']['sha256'])
        act_result = backend.call('act', {'commands': ['click 1 1']})
        self.assertFalse(act_result['ok'])

    def test_connector_drops_image_blocks(self):
        conn_mod = _load_connector()
        mcp_result = {'content': [
            {'type': 'text', 'text': 'a label'},
            {'type': 'image', 'data': 'X' * 50000},
        ]}
        out = conn_mod._extract_text(mcp_result)
        self.assertEqual(out['text'], 'a label')
        self.assertEqual(out['imageBlocksBytes'], 50000)
        self.assertIn('dropped', out['note'])


if __name__ == '__main__':
    unittest.main()
