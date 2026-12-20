"""scripts/pair_chat.py: the pairing CLI's POST transport, history resume,
reply/handoff rendering, and the no-key guard (pair_chat.py)."""
import io
import json
import os
import sys
import unittest
import unittest.mock
import urllib.error
import contextlib

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))), 'scripts'))
import pair_chat  # noqa: E402


class _FakeResp(object):
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status = status

    def read(self):
        return json.dumps(self._payload).encode('utf-8')

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeErrorResp(object):
    def __init__(self, payload):
        self._payload = payload

    def read(self):
        return json.dumps(self._payload).encode('utf-8')


class Post(unittest.TestCase):
    def test_happy_path_builds_request_shape(self):
        seen = {}

        def fake_urlopen(req, timeout=None):
            seen['url'] = req.full_url
            seen['headers'] = dict(req.headers)
            seen['body'] = json.loads(req.data.decode('utf-8'))
            return _FakeResp({'ok': True})

        with unittest.mock.patch.object(
                pair_chat.urllib.request, 'urlopen', fake_urlopen):
            status, data = pair_chat.post(
                'http://host:1/', 'KEY', 't9', 'hello')
        self.assertEqual(status, 200)
        self.assertEqual(data, {'ok': True})
        self.assertEqual(
            seen['url'], 'http://host:1/api/pair/message')
        self.assertEqual(seen['body'], {'text': 'hello', 'threadId': 't9'})
        self.assertEqual(seen['headers'].get('X-pair-key'), 'KEY')

    def test_thread_id_omitted_when_empty(self):
        seen = {}

        def fake_urlopen(req, timeout=None):
            seen['body'] = json.loads(req.data.decode('utf-8'))
            return _FakeResp({'ok': True})

        with unittest.mock.patch.object(
                pair_chat.urllib.request, 'urlopen', fake_urlopen):
            pair_chat.post('http://host', 'K', None, 'hi')
        self.assertEqual(seen['body'], {'text': 'hi'})

    def test_http_error_returns_code_and_payload(self):
        err = urllib.error.HTTPError('http://x', 403, 'forbidden',
                                     None, io.BytesIO(b'{"bad": "key"}'))
        with unittest.mock.patch.object(
                pair_chat.urllib.request, 'urlopen', side_effect=err):
            status, data = pair_chat.post('http://x', 'K', None, 'hi')
        self.assertEqual(status, 403)
        self.assertEqual(data, {'bad': 'key'})

    def test_http_error_with_unreadable_body_falls_back(self):
        err = urllib.error.HTTPError('http://x', 500, 'boom', None,
                                     io.BytesIO(b'<html>'))
        with unittest.mock.patch.object(
                pair_chat.urllib.request, 'urlopen', side_effect=err):
            status, data = pair_chat.post('http://x', 'K', None, 'hi')
        self.assertEqual(status, 500)
        self.assertEqual(data, {'error': 'HTTP 500'})

    def test_transport_failure_reports_zero_status(self):
        with unittest.mock.patch.object(
                pair_chat.urllib.request, 'urlopen',
                side_effect=ConnectionError('refused')):
            status, data = pair_chat.post('http://x', 'K', None, 'hi')
        self.assertEqual(status, 0)
        self.assertIn('refused', data['error'])


class Main(unittest.TestCase):
    def _run(self, argv, inputs, key_env=True):
        out, err = io.StringIO(), io.StringIO()
        argv_patch = unittest.mock.patch.object(sys, 'argv', argv)
        env_patch = unittest.mock.patch.dict(
            os.environ, {'PAIR_KEY': 'K'} if key_env else {}, clear=False)
        input_patch = unittest.mock.patch('builtins.input',
                                          side_effect=list(inputs))
        buf_out = contextlib.redirect_stdout(out)
        buf_err = contextlib.redirect_stderr(err)
        with argv_patch, env_patch, input_patch, buf_out, buf_err:
            code = pair_chat.main()
        return code, out.getvalue(), err.getvalue()

    def test_no_key_anywhere_returns_1(self):
        code, _out, err = self._run(['pair_chat.py'], [EOFError()],
                                    key_env=False)
        self.assertEqual(code, 1)
        self.assertIn('no --key', err)

    def test_exit_on_empty_line(self):
        code, out, _err = self._run(['pair_chat.py', '--key', 'K'], [''])
        self.assertEqual(code, 0)
        self.assertIn('new', out)

    def test_eof_exits_cleanly(self):
        code, _out, _err = self._run(
            ['pair_chat.py', '--key', 'K'], [EOFError()])
        self.assertEqual(code, 0)

    def test_turn_renders_reply_and_tracks_thread(self):
        posted = []

        def fake_post(url, key, thread_id, text, timeout=180):
            posted.append((url, key, thread_id, text))
            return 200, {'ok': True, 'threadId': 't2', 'reply': 'hi there'}

        out_patch = unittest.mock.patch.object(pair_chat, 'post', fake_post)
        with out_patch:
            code, out, _err = self._run(
                ['pair_chat.py', '--key', 'K', '--url', 'http://h:5'],
                ['hello', EOFError()])
        self.assertEqual(code, 0)
        self.assertEqual(posted[0], ('http://h:5', 'K', None, 'hello'))
        self.assertIn('theo> hi there', out)
        self.assertIn('new', out)

    def test_non_ok_reply_goes_to_stderr(self):
        fake = unittest.mock.patch.object(
            pair_chat, 'post', return_value=(500, {'error': 'boom'}))
        with fake:
            code, out, err = self._run(
                ['pair_chat.py', '--key', 'K'], ['x', EOFError()])
        self.assertEqual(code, 0)
        self.assertIn('boom', err)
        self.assertNotIn('theo>', out)

    def test_empty_reply_with_mailed_handoff(self):
        fake = unittest.mock.patch.object(
            pair_chat, 'post', return_value=(200, {'ok': True,
                'reply': '',
                'handoff': {'mailed': True, 'to': 'ruth',
                            'request': 'do X'}}))
        with fake:
            code, out, _err = self._run(
                ['pair_chat.py', '--key', 'K'], ['x', EOFError()])
        self.assertEqual(code, 0)
        self.assertIn('passed to ruth: do X', out)

    def test_failed_handoff_warns_on_stderr(self):
        fake = unittest.mock.patch.object(
            pair_chat, 'post', return_value=(200, {'ok': True,
                'reply': 'ok', 'handoff': {'mailed': False,
                    'error': 'smtp down', 'request': 'do X'}}))
        with fake:
            code, out, err = self._run(
                ['pair_chat.py', '--key', 'K'], ['x', EOFError()])
        self.assertEqual(code, 0)
        self.assertIn('HANDOFF FAILED (smtp down)', err)
        self.assertEqual(out.count('theo> ok'), 1)

    def test_resume_thread_prints_history_and_uses_thread_id(self):
        seen_urls = []

        def fake_urlopen(req, timeout=None):
            seen_urls.append(req.full_url)
            return _FakeResp({'messages': [
                {'role': 'player', 'text': 'q1'},
                {'role': 'assistant', 'text': 'a1'}]})

        url_patch = unittest.mock.patch.object(
            pair_chat.urllib.request, 'urlopen', fake_urlopen)
        post_patch = unittest.mock.patch.object(
            pair_chat, 'post', return_value=(200, {'ok': True,
                'reply': 'continuing'}))
        with url_patch, post_patch:
            code, out, _err = self._run(
                ['pair_chat.py', '--key', 'K', '--thread', 't7'],
                ['go on', EOFError()])
        self.assertEqual(code, 0)
        self.assertIn('/api/pair/history?threadId=t7', seen_urls[0])
        self.assertIn('[you] q1', out)
        self.assertIn('[theo] a1', out)
        self.assertIn('resumed above history', out)

    def test_unreachable_history_returns_1(self):
        url_patch = unittest.mock.patch.object(
            pair_chat.urllib.request, 'urlopen',
            side_effect=OSError('timeout'))
        with url_patch:
            code, _out, err = self._run(
                ['pair_chat.py', '--key', 'K', '--thread', 't7'], [])
        self.assertEqual(code, 1)
        self.assertIn('cannot reach thread', err)


if __name__ == '__main__':
    unittest.main()
