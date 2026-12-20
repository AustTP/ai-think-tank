"""freefall_connector tests: mock backend, MCP stdio backend over fakes,
text extraction with image-block dropping, command dispatch, and one
poll/result loop with the HTTP surface mocked."""
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import unittest
import unittest.mock
import urllib.error

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location(
    'freefall_connector',
    os.path.join(_HERE, '..', '..', 'tools', 'freefall_connector.py'))
ffc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ffc)


class MockBackend(unittest.TestCase):
    def test_observe_has_frame_digest_but_no_frame(self):
        out = ffc.MockBackend().call('observe', {})
        self.assertTrue(out['ok'])
        self.assertIn('MOCK OBSERVATION', out['text'])
        self.assertEqual(len(out['frame']['sha256']), 64)
        self.assertNotIn('raw', out)

    def test_act_refuses_and_stop_acknowledges(self):
        self.assertFalse(ffc.MockBackend().call('act', {})['ok'])
        self.assertTrue(ffc.MockBackend().call('stop', {})['ok'])
        self.assertIn('unknown kind',
                      ffc.MockBackend().call('other', {})['error'])


class ExtractText(unittest.TestCase):
    def test_text_only(self):
        out = ffc._extract_text({'content': [
            {'type': 'text', 'text': 'hello'},
            {'type': 'text', 'text': 'world'}]})
        self.assertTrue(out['ok'])
        self.assertEqual(out['text'], 'hello\nworld')

    def test_image_blocks_dropped_and_counted(self):
        out = ffc._extract_text({'content': [
            {'type': 'text', 'text': 'seen'},
            {'type': 'image', 'data': 'x' * 500}]})
        self.assertTrue(out['ok'])
        self.assertEqual(out['text'], 'seen')
        self.assertEqual(out['imageBlocksBytes'], 500)
        self.assertIn('dropped', out['note'])

    def test_is_error_flagged(self):
        out = ffc._extract_text({'content': [], 'isError': True})
        self.assertFalse(out['ok'])

    def test_none_result(self):
        self.assertEqual(ffc._extract_text(None),
                         {'ok': True, 'text': ''})


class McpBackend(unittest.TestCase):
    def _fake_proc(self, responses):
        # responses: list of (id, result_or_error) pairs; id must match the
        # request the backend assigns (initialize=1, then calls from 2).
        proc = unittest.mock.MagicMock()
        proc.poll.return_value = None
        lines = []
        for rid, res in responses:
            msg = {'jsonrpc': '2.0', 'id': rid}
            if 'error' in res:
                msg['error'] = res['error']
            else:
                msg['result'] = res
            lines.append(json.dumps(msg) + '\n')
        proc.stdout.readline.side_effect = (
            lambda: lines.pop(0) if lines else '')
        return proc

    def test_unknown_kind(self):
        b = ffc.McpBackend('freefall mcp')
        self.assertIn('unknown kind', b.call('nope', {})['error'])

    def test_call_roundtrip(self):
        b = ffc.McpBackend('freefall mcp')
        proc = self._fake_proc([
            (1, {}),
            (2, {'content': [{'type': 'text', 'text': 'observed'}]}),
        ])
        with unittest.mock.patch.object(subprocess, 'Popen',
                                        return_value=proc):
            out = b.call('observe', {})
        self.assertTrue(out['ok'])
        self.assertEqual(out['text'], 'observed')
        sent = proc.stdin.write.call_args_list[-1][0][0]
        msg = json.loads(sent)
        self.assertEqual(msg['method'], 'tools/call')
        self.assertEqual(msg['params']['name'], 'freefall_observe')

    def test_rpc_error_bubbles(self):
        # An MCP-level error raises; process_command is what converts it
        # into a {'ok': False, 'error': ...} payload.
        b = ffc.McpBackend('freefall mcp')
        proc = self._fake_proc([
            (1, {}),
            (2, {'error': {'code': -32601, 'message': 'no such tool'}}),
        ])
        with unittest.mock.patch.object(subprocess, 'Popen',
                                        return_value=proc):
            with self.assertRaises(RuntimeError) as ctx:
                b.call('act', {'commands': ['ls']})
        self.assertIn('no such tool', str(ctx.exception))

    def test_shutdown_kills_when_close_fails(self):
        b = ffc.McpBackend('freefall mcp')
        proc = unittest.mock.MagicMock()
        proc.poll.return_value = None
        proc.stdin.close.side_effect = OSError('dead pipe')
        b._proc = proc
        b.shutdown()
        proc.kill.assert_called_once()


class ProcessCommand(unittest.TestCase):
    def test_success_wraps_result(self):
        out = ffc.process_command(ffc.MockBackend(),
                                  {'id': 'c1', 'kind': 'observe',
                                   'payload': {}})
        self.assertTrue(out['ok'])
        self.assertEqual(out['commandId'], 'c1')
        self.assertIn('durMs', out['payload'])

    def test_backend_exception_is_captured(self):
        class Boom:
            def call(self, kind, payload):
                raise RuntimeError('mac fell over')
        out = ffc.process_command(Boom(), {'id': 'c2', 'kind': 'observe',
                                           'payload': {}})
        self.assertFalse(out['ok'])
        self.assertIn('mac fell over', out['payload']['error'])


class RunLoop(unittest.TestCase):
    def test_once_loop_polls_processes_posts(self):
        args = unittest.mock.MagicMock()
        args.mock = True
        args.once = True
        args.interval = 0.1
        args.tank = 'https://tank.example/'
        args.token = 'tok'
        batch = {'commands': [{'id': 'c1', 'kind': 'observe',
                               'payload': {}}]}
        posts = []
        with unittest.mock.patch.object(ffc, '_get',
                                        return_value=batch) as get, \
                unittest.mock.patch.object(ffc, '_post',
                                           side_effect=lambda url, tok,
                                           body, **k:
                                           posts.append((url, body))):
            ffc.run(args)
        self.assertIn('/api/device/poll', get.call_args[0][0])
        self.assertEqual(len(posts), 1)
        self.assertIn('/api/device/results', posts[0][0])
        self.assertEqual(posts[0][1]['results'][0]['commandId'], 'c1')

    def test_poll_failure_breaks_once(self):
        args = unittest.mock.MagicMock()
        args.mock = True
        args.once = True
        args.tank = 'https://tank.example'
        args.token = 'tok'
        args.interval = 0.1
        with unittest.mock.patch.object(
                ffc, '_get',
                side_effect=urllib.error.URLError('no route')):
            ffc.run(args)   # returns promptly; nothing raised


class ArgParsing(unittest.TestCase):
    def test_missing_tank_and_token_errors(self):
        with unittest.mock.patch.object(sys, 'argv',
                                        ['freefall_connector.py']):
            with self.assertRaises(SystemExit):
                ffc.main()

    def test_env_defaults_satisfy(self):
        argv = ['freefall_connector.py', '--once']
        env = {'TANK_URL': 'https://tank.example',
               'DEVICE_TOKEN': 't'}
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch.object(sys, 'argv', argv), \
                unittest.mock.patch.object(ffc, 'run') as run:
            ffc.main()
        self.assertTrue(run.call_args[0][0].once)
        self.assertFalse(run.call_args[0][0].mock)
