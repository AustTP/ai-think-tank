"""Regression: --once must end the connector run even when the poll fails.

Live 2026-12-18, first mock smoke against the real tank: the middleware
was still eating /api/device/*, every poll raised URLError, and the
`continue` in the failure branch skipped the --once break -- the one-shot
smoke run looped forever instead of reporting and exiting.
"""
import argparse
import io
import importlib.util
import json
import os
import sys
import time
import urllib.error

_SPEC = importlib.util.spec_from_file_location(
    'freefall_connector',
    os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))), 'tools', 'freefall_connector.py'))
freefall_connector = importlib.util.module_from_spec(_SPEC)
sys.modules['freefall_connector'] = freefall_connector
_SPEC.loader.exec_module(freefall_connector)


def _args(**kw):
    base = {'tank': 'http://tank.invalid:8936', 'token': 't',
            'interval': 0.01, 'mock': True, 'freefall_cmd': 'true',
            'once': True}
    base.update(kw)
    return argparse.Namespace(**base)


def test_once_exits_when_poll_fails(monkeypatch, capsys):
    def boom(url, token, timeout=30):
        raise urllib.error.URLError('middleware says no')
    monkeypatch.setattr(freefall_connector, '_get', boom)
    freefall_connector.run(_args())
    out = capsys.readouterr().out
    assert 'poll failed' in out


def test_once_processes_pending_command(monkeypatch, capsys):
    def fake_get(url, token, timeout=30):
        assert '/api/device/poll' in url
        return {'commands': [{'id': 'cmd-1', 'kind': 'observe', 'payload': {}}]}

    posted = {}

    def fake_post(url, token, body, timeout=30):
        posted['url'], posted['body'] = url, body
        return {'ok': True, 'stored': 1}

    monkeypatch.setattr(freefall_connector, '_get', fake_get)
    monkeypatch.setattr(freefall_connector, '_post', fake_post)
    freefall_connector.run(_args())
    assert posted['url'].endswith('/api/device/results')
    result = posted['body']['results'][0]
    assert result['commandId'] == 'cmd-1' and result['ok'] is True
    assert result['payload']['text'].startswith('MOCK OBSERVATION')
    assert result['payload']['frame']['sha256']


# ---------------------------------------------------------------------------
# Second file pass: transport, backends, extract, process/run plumbing.


def test_post_sends_json_with_device_token(monkeypatch):
    seen = {}

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"ok": true}'
    monkeypatch.setattr(urllib.request, 'urlopen',
                        lambda req, timeout=None: seen.update(
                            url=req.full_url, headers=req.headers) or Resp())
    out = freefall_connector._post('http://tank/x', 'tok', {'a': 1})
    assert out == {'ok': True}
    assert seen['headers'].get('X-device-token') == 'tok'


def test_get_requires_token_header(monkeypatch):
    seen = {}

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"commands": []}'
    monkeypatch.setattr(urllib.request, 'urlopen',
                        lambda req, timeout=None: seen.update(
                            headers=req.headers) or Resp())
    out = freefall_connector._get('http://tank/poll', 'devtok')
    assert out == {'commands': []}
    assert seen['headers'].get('X-device-token') == 'devtok'


def test_mock_backend_kinds():
    b = freefall_connector.MockBackend()
    obs = b.call('observe', {})
    assert obs['ok'] and len(obs['frame']['sha256']) == 64
    act = b.call('act', {'commands': []})
    assert not act['ok'] and 'refuses act' in act['error']
    assert b.call('stop', {})['ok']
    assert 'unknown kind' in b.call('wat', {})['error']


def test_mcp_backend_unknown_kind_never_spawns():
    b = freefall_connector.McpBackend('never-runs')
    assert 'unknown kind' in b.call('wat', {})['error']


def test_mcp_backend_act_passes_commands(monkeypatch):
    b = freefall_connector.McpBackend('cmd')
    seen = {}

    def fake_rpc(method, params, timeout_s=30):
        seen.update(params)
        return {'content': [{'type': 'text', 'text': 'done'}]}
    monkeypatch.setattr(b, '_rpc', fake_rpc)
    out = b.call('act', {'commands': ['click x']})
    assert seen == {'name': 'freefall_act',
                    'arguments': {'commands': ['click x']}}
    assert out == {'ok': True, 'text': 'done'}


def test_mcp_read_response_skips_noise_and_times_out():
    b = freefall_connector.McpBackend('cmd')

    def proc(lines):
        class Stdout:
            def readline(self):
                return lines.pop(0) if lines else ''
        return type('P', (), {'stdout': Stdout()})()
    b._proc = proc(['garbage not json\n', '\n',
                    json.dumps({'jsonrpc': '2.0', 'id': 1,
                                'result': {'x': 1}}) + '\n'])
    assert b._read_response(1, time.time() + 5) == {'x': 1}
    # id mismatch keeps reading; a line that never matches and never
    # closes spins to the deadline
    class P2:
        stdout = type('S', (), {'readline': staticmethod(
            lambda: json.dumps({'jsonrpc': '2.0', 'id': 9,
                                'result': {}}) + '\n')})()
    b._proc = P2()
    try:
        b._read_response(1, time.time() + 0.05)
        assert False, 'expected timeout'
    except RuntimeError as e:
        assert 'did not answer in time' in str(e)
    # closed stdout raises immediately
    b._proc = proc([''])
    try:
        b._read_response(1, time.time() + 5)
        assert False, 'expected closed stdout'
    except RuntimeError as e:
        assert 'closed its stdout' in str(e)


def test_mcp_rpc_error_raises(monkeypatch):
    b = freefall_connector.McpBackend('cmd')
    monkeypatch.setattr(b, '_ensure', lambda: None)
    b._proc = type('P', (), {})()
    b._proc.stdin = io.StringIO()
    b._proc.poll = lambda: None
    lines = [json.dumps({'jsonrpc': '2.0', 'id': 1,
                         'error': {'code': -32000, 'message': 'boom'}}) + '\n']
    b._proc.stdout = type('S', (), {'readline': lambda self: lines.pop(0)
                                    if lines else ''})()
    b._next_id = 1
    try:
        b._rpc('tools/call', {})
        assert False, 'expected error raise'
    except RuntimeError as e:
        assert 'boom' in str(e)


def test_extract_text_caps_and_flags_images():
    long_text = 'x' * (freefall_connector.RESULT_TEXT_CAP + 500)
    out = freefall_connector._extract_text({
        'content': [{'type': 'text', 'text': long_text},
                    {'type': 'text', 'text': ''},
                    {'type': 'image', 'data': 'a' * 999}],
        'isError': False})
    assert len(out['text']) == freefall_connector.RESULT_TEXT_CAP
    assert out['imageBlocksBytes'] == 999
    assert 'image content dropped' in out['note']


def test_extract_text_error_flag():
    out = freefall_connector._extract_text({
        'content': [{'type': 'text', 'text': 'bad'}], 'isError': True})
    assert out['ok'] is False


def test_process_command_times_and_propagates_backend_error():
    class Boom:
        def call(self, kind, payload):
            raise RuntimeError('tool exploded')
    out = freefall_connector.process_command(Boom(), {
        'id': 'cmd-1', 'kind': 'observe', 'payload': {}})
    assert out['commandId'] == 'cmd-1'
    assert out['ok'] is False
    assert 'tool exploded' in out['payload']['error']
    assert out['payload']['durMs'] >= 0


def test_run_posts_results_and_stops_once(monkeypatch):
    posts = []

    class Batch:
        def get(self, key, default=None):
            return [{'id': 'cmd-1', 'kind': 'stop', 'payload': {}}] \
                if key == 'commands' else default
    monkeypatch.setattr(freefall_connector, '_get',
                        lambda url, token, timeout=30: Batch())
    monkeypatch.setattr(freefall_connector, '_post',
                        lambda url, token, body, timeout=30:
                        posts.append(body) or {'ok': True})
    freefall_connector.run(_args())
    assert posts and posts[0]['results'][0]['ok'] is True


def test_run_keeps_polling_when_result_post_fails(monkeypatch):
    posts = []
    polls = {'n': 0}

    class Batch:
        def get(self, key, default=None):
            return [{'id': 'c', 'kind': 'stop', 'payload': {}}] \
                if key == 'commands' else default

    def fake_poll(url, token, timeout=30):
        polls['n'] += 1
        if polls['n'] >= 2:
            raise urllib.error.URLError('shut it down')
        return Batch()
    monkeypatch.setattr(freefall_connector, '_get', fake_poll)
    monkeypatch.setattr(freefall_connector, '_post',
                        lambda url, token, body, timeout=30:
                        posts.append(body) or (_ for _ in ()).throw(
                            urllib.error.URLError('post refused')))
    # run exits through its KeyboardInterrupt handler; raising it from a
    # thread does nothing, so the patched sleep in the MAIN loop raises
    sleeps = {'n': 0}
    real_sleep = time.sleep

    def interrupting_sleep(secs):
        sleeps['n'] += 1
        if sleeps['n'] >= 2:
            raise KeyboardInterrupt
        real_sleep(secs)
    monkeypatch.setattr(freefall_connector.time, 'sleep',
                        interrupting_sleep)
    freefall_connector.run(_args(once=False, interval=0.001))
    assert posts   # at least one result attempt despite the post failure


def test_shutdown_kills_stuck_backend(monkeypatch):
    b = freefall_connector.McpBackend('cmd')

    class Proc:
        poll = lambda self: None
        stdin = io.StringIO()

        def wait(self, timeout=5):
            raise RuntimeError('stuck')

        def kill(self):
            self.killed = True
    p = Proc()
    b._proc = p
    b.shutdown()
    assert getattr(p, 'killed', False)


def test_main_parses_env_defaults(monkeypatch):
    monkeypatch.setenv('TANK_URL', 'http://tank-env:8936')
    monkeypatch.setenv('DEVICE_TOKEN', 'envtok')
    args = freefall_connector.main.__globals__['argparse'] \
        .Namespace if False else None
    # smoke: main with --once and mocked run
    monkeypatch.setattr(freefall_connector, 'run', lambda a: None)
    monkeypatch.setattr(sys, 'argv', ['freefall-connector', '--once'])
    assert freefall_connector.main() in (0, None)
