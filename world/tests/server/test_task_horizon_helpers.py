"""Task-horizon helpers (420): fix-spiral loop detection over the action
log, chiefless-village extraction, self-base-URL derivation, and the
loopback _http_json transport (timeouts, error shapes, credits-pause)."""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import unittest.mock
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402

_TMP_DIR = None
_PATCHER = None


def setUpModule():
    global _TMP_DIR, _PATCHER
    _TMP_DIR = tempfile.mkdtemp(prefix='think-tank-horizon-h-')
    _PATCHER = unittest.mock.patch.object(
        serve, 'DB_PATH', os.path.join(_TMP_DIR, 'test.db'))
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP_DIR, ignore_errors=True)


def _log_task(title, tid, age_s=60.0):
    with serve._db() as conn:
        conn.execute(
            'INSERT INTO action_log (ts, agent_id, action, details,'
            ' authorized) VALUES (?, "sim", "task_assigned", ?, 1)',
            (time.time() - age_s, json.dumps({'title': title,
                                              'taskId': tid})))


class FixSpirals(unittest.TestCase):
    def setUp(self):
        with serve._db() as conn:
            conn.execute('DELETE FROM action_log WHERE action ='
                         ' "task_assigned"')

    def test_three_retries_of_one_root_is_a_spiral(self):
        for i in range(3):
            _log_task(f'Fix: Act on mail (trudy-{i})', f't{i}', age_s=i * 60)
        out = serve._task_fix_spirals(time.time())
        self.assertEqual(out, {'spirals': 1, 'tasks': 3})

    def test_case_prefix_and_agent_suffix_reduce_to_one_root(self):
        _log_task('FIX:  ship it  (a)', 't1')
        _log_task('fix: SHIP IT (b)', 't2')
        _log_task('Fix: ship it', 't3')
        out = serve._task_fix_spirals(time.time())
        self.assertEqual(out['spirals'], 1)

    def test_non_fix_titles_and_malformed_rows_never_spiral(self):
        _log_task('Deploy the thing', 'd1')
        _log_task('Fix: but only once', 's1')
        _log_task('Fix: but only once', 's2')
        with serve._db() as conn:
            conn.execute(
                'INSERT INTO action_log (ts, agent_id, action, details,'
                ' authorized) VALUES (?, "sim", "task_assigned", ?, 1)',
                (time.time(), 'not json at all'))
            conn.execute(
                'INSERT INTO action_log (ts, agent_id, action, details,'
                ' authorized) VALUES (?, "sim", "task_assigned", ?, 1)',
                (time.time(), json.dumps({'title': 'Fix: x'})))   # no tid
            conn.execute(
                'INSERT INTO action_log (ts, agent_id, action, details,'
                ' authorized) VALUES (?, "sim", "task_assigned", ?, 1)',
                (time.time(), json.dumps({'taskId': 't9'})))      # no title
        out = serve._task_fix_spirals(time.time())
        self.assertEqual(out, {'spirals': 0, 'tasks': 0})

    def test_two_roots_count_separately_and_min_tasks_filters(self):
        for i in range(3):
            _log_task(f'Fix: root one (a{i})', f'r1-{i}')
        for i in range(2):
            _log_task(f'Fix: root two (b{i})', f'r2-{i}')
        out = serve._task_fix_spirals(time.time())
        self.assertEqual(out, {'spirals': 1, 'tasks': 3})
        out = serve._task_fix_spirals(time.time(), min_tasks=2)
        self.assertEqual(out['spirals'], 2)
        self.assertEqual(out['tasks'], 5)


class Chiefless(unittest.TestCase):
    def _patch_rows(self, rows):
        return unittest.mock.patch.object(
            serve, '_extracted_rows_load_locked', return_value=rows)

    def test_no_villages_and_exception_shapes(self):
        self.assertEqual(serve._chiefless_villages({}), [])
        self.assertEqual(serve._chiefless_villages({'villages': []}), [])
        with unittest.mock.patch.object(
                serve, '_extracted_rows_load_locked',
                side_effect=RuntimeError('extracted store gone')):
            self.assertEqual(
                serve._chiefless_villages({'villages': [{'id': 'v'}]}), [])

    def test_flagged_chiefs_are_not_chiefless(self):
        rows = {'r1': (0, {'villageChief': True,
                           'chiefOfVillage': 'v1'}),
                'r2': (0, {'villageChief': True,
                           'chiefOfVillage': 'v3'})}
        with self._patch_rows(rows):
            out = serve._chiefless_villages(
                {'villages': [{'id': 'v1'}, {'id': 'v2'}, {'id': 'v3'}]})
        self.assertEqual(out, ['v2'])


class DeriveSelfBase(unittest.TestCase):
    def test_wildcard_binds_map_to_loopback(self):
        url, is_env = serve._derive_self_base_url('0.0.0.0', 8000,
                                                  'http://127.0.0.1:8000')
        self.assertEqual((url, is_env), ('http://127.0.0.1:8000', True))
        url, _ = serve._derive_self_base_url('::', 8001)
        self.assertEqual(url, 'http://127.0.0.1:8001')

    def test_explicit_host_passes_through_and_env_mismatch(self):
        with unittest.mock.patch.object(serve, 'SELF_BASE_URL',
                                        'http://ts-host:9000'):
            url, is_env = serve._derive_self_base_url('ts-host', 9000)
            self.assertEqual((url, is_env), ('http://ts-host:9000', True))
            url, is_env = serve._derive_self_base_url('127.0.0.1', 9000)
            self.assertEqual((url, is_env), ('http://127.0.0.1:9000', False))


class HttpJson(unittest.TestCase):
    def _resp(self, payload):
        class _R(object):
            def __init__(self):
                self.body = payload

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return self.body
        return _R()

    def _http_error(self, payload, code=500):
        return urllib.error.HTTPError(
            'http://x/y', code, 'boom', {}, self._resp(payload))

    def test_success_shapes(self):
        with unittest.mock.patch('urllib.request.urlopen',
                                 return_value=self._resp(b'{"a": 1}')):
            self.assertEqual(
                serve._http_json('GET', 'http://x', '/api/ok'), {'a': 1})
        with unittest.mock.patch('urllib.request.urlopen',
                                 return_value=self._resp(b'')):
            self.assertEqual(
                serve._http_json('GET', 'http://x', '/api/ok'), {})
        with unittest.mock.patch('urllib.request.urlopen',
                                 return_value=self._resp(b'saved')):
            out = serve._http_json('POST', 'http://x', '/api/library/file')
            self.assertEqual(out, {'_raw': 'saved'})

    def test_http_error_shapes_and_credits_pause(self):
        with unittest.mock.patch('urllib.request.urlopen',
                                 side_effect=self._http_error(
                                     b'{"error": "bad"}', 500)):
            out = serve._http_json('GET', 'http://x', '/api/ok')
            self.assertEqual(out, {'error': 'bad'})
        with unittest.mock.patch('urllib.request.urlopen',
                                 side_effect=self._http_error(b'', 502)):
            out = serve._http_json('GET', 'http://x', '/api/ok')
            self.assertEqual(out, {'error': 'HTTP 502'})
        with unittest.mock.patch('urllib.request.urlopen',
                                 side_effect=self._http_error(b'plain')):
            out = serve._http_json('GET', 'http://x', '/api/ok')
            self.assertIn('HTTP 500: plain', out['error'])
        with unittest.mock.patch('urllib.request.urlopen',
                                 side_effect=self._http_error(
                                     b'{"creditsPaused": true,'
                                     b' "error": "no credits"}')):
            with self.assertRaises(serve.OpenRouterCreditsPaused):
                serve._http_json('GET', 'http://x', '/api/ok')

    def test_transport_failure_is_a_reason_never_a_raise(self):
        with unittest.mock.patch('urllib.request.urlopen',
                                 side_effect=RuntimeError('reset')):
            out = serve._http_json('GET', 'http://x', '/api/ok')
        self.assertEqual(out, {'error': 'request failed: reset'})

    def test_chat_paths_use_the_runtime_ceiling_and_observe(self):
        seen = {}
        with unittest.mock.patch('urllib.request.urlopen',
                                 return_value=self._resp(b'{}')), \
            unittest.mock.patch.object(
                serve.runtime_limits, 'transport',
                return_value=120) as transport, \
            unittest.mock.patch.object(
                serve.runtime_limits, 'observe') as observe:
            serve._http_json('POST', 'http://x', '/api/chat',
                             timeout=10, header='k',
                             extra_headers={'X-Remediation': 'r'})
        transport.assert_called_once()
        self.assertEqual(
            transport.call_args.args[0], '/api/chat')
        observe.assert_called_once()
        # the non-chat path keeps the caller timeout untouched
        with unittest.mock.patch('urllib.request.urlopen',
                                 return_value=self._resp(b'{}')), \
            unittest.mock.patch.object(
                serve.runtime_limits, 'transport') as transport:
            serve._http_json('GET', 'http://x', '/api/ok', timeout=7)
        transport.assert_not_called()


if __name__ == '__main__':
    unittest.main()
