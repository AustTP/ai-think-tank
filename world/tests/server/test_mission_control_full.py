"""Mission Control part tests (serve_parts/460_mission_control.py): the
pg_notify change router, subscription registry, the seal/ws endpoints,
the /mc page cache, /api/mc/status, and the gh-CI cache. Hermetic: no
Postgres, the realtime module calls are mocked where the listener path
needs them."""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve  # noqa: E402
import server.mc_realtime as mc_realtime  # noqa: E402
import server.mc_projection as mc_projection  # noqa: E402

_TMP = None
_PATCHER = None
_MC_SAVE_HOOK = []


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-mc-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
        COLAB_STANDBY_ENABLED=False,
    )
    _PATCHER.start()
    serve.init_db()
    # The part wrapped _save_state_to_db_sync with the projection hook at
    # exec time; capture the wrapper before tests patch the name.
    _MC_SAVE_HOOK.append(serve._save_state_to_db_sync)
    # Fresh module state per session.
    serve._MC_SUBS['by_fp'].clear()
    serve._MC_FAILURES.update({'seal': 0, 'ws': 0, 'notify': 0})


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


def _sub(fp='fp1', name='q', ws=None):
    ws = ws or unittest.mock.MagicMock()
    serve._mc_register(fp, name, {'x': 1}, ws)
    return ws


class ChangedTables(unittest.TestCase):
    def test_parse_and_bad_payloads(self):
        self.assertEqual(serve._mc_changed_tables(
            '{"tables": ["kv_state", "task_live", 3]}'),
            {'kv_state', 'task_live', '3'})
        self.assertEqual(serve._mc_changed_tables('{}'), set())
        self.assertEqual(serve._mc_changed_tables('not json'), set())
        self.assertEqual(serve._mc_changed_tables('null'), set())


class Registry(unittest.TestCase):
    def tearDown(self):
        serve._MC_SUBS['by_fp'].clear()

    def test_register_unregister_roundtrip(self):
        ws = unittest.mock.MagicMock()
        serve._mc_register('fpx', 'q1', {'a': 1}, ws)
        self.assertEqual(list(serve._MC_SUBS['by_fp']), ['fpx'])
        serve._mc_register('fpx', 'q1', {'a': 2}, ws)   # same socket: 1 sub
        self.assertEqual(len(serve._MC_SUBS['by_fp']['fpx']), 1)
        serve._mc_unregister('fpx', ws)
        self.assertNotIn('fpx', serve._MC_SUBS['by_fp'])

    def test_unregister_unknown_is_noop(self):
        ws = unittest.mock.MagicMock()
        serve._mc_unregister('never', ws)
        serve._mc_unregister('fpx', ws)
        self.assertNotIn('fpx', serve._MC_SUBS['by_fp'])

    def test_other_sockets_keep_subscription(self):
        ws1, ws2 = unittest.mock.MagicMock(), unittest.mock.MagicMock()
        serve._mc_register('fpx', 'q', {}, ws1)
        serve._mc_register('fpx', 'q', {}, ws2)
        serve._mc_unregister('fpx', ws1)
        self.assertEqual(len(serve._MC_SUBS['by_fp']['fpx']), 1)


class PushChanged(unittest.TestCase):
    def tearDown(self):
        serve._MC_SUBS['by_fp'].clear()

    def test_no_subscribers_is_noop(self):
        serve._mc_push_changed(['kv_state'], {})

    def test_table_mismatch_skips_query(self):
        ws = _sub('fpA', 'qA')
        with unittest.mock.patch.object(mc_realtime, 'query_tables',
                                        return_value=frozenset({'other'})):
            serve._mc_push_changed(['kv_state'], {})
        self.assertEqual(len(serve._MC_FAILURES), 3)   # unchanged keys
        with unittest.mock.patch.object(mc_realtime, 'run_query') as rq:
            serve._mc_push_changed(['kv_state'], {})
        rq.assert_not_called()
        _ = ws

    def test_debounce_suppresses_second_send(self):
        _sub('fpB', 'qB')
        rows_out = [{'k': 'v'}]
        last = {'fpB': serve.time.time()}   # just sent: within debounce
        sent = []
        loop = unittest.mock.MagicMock()
        loop.is_closed.return_value = False
        with unittest.mock.patch.object(
                mc_realtime, 'query_tables',
                return_value=frozenset({'kv_state'})), \
                unittest.mock.patch.object(mc_realtime, 'run_query',
                                           return_value=rows_out):
            with unittest.mock.patch.object(
                    loop, 'call_soon_threadsafe',
                    side_effect=lambda *a, **k:
                    sent.append((a, k))):
                serve._MC_SUBS['loop'] = loop
                serve._mc_push_changed(['kv_state'], last)
        self.assertEqual(sent, [])   # debounced
        serve._MC_SUBS['loop'] = None

    def test_successful_push_sends_payload(self):
        ws = _sub('fpC', 'qC')
        loop = unittest.mock.MagicMock()
        loop.is_closed.return_value = False
        with unittest.mock.patch.object(
                mc_realtime, 'query_tables',
                return_value=frozenset({'kv_state'})), \
                unittest.mock.patch.object(
                    mc_realtime, 'run_query',
                    return_value=[{'k': 1}]):
            serve._MC_SUBS['loop'] = loop
            serve._mc_push_changed(['kv_state'], {})
        # The push schedules send_text on the loop (args evaluated eagerly
        # by design -- the mock records the exact payload).
        ws.send_text.assert_called_once()
        payload = json.loads(ws.send_text.call_args[0][0])
        self.assertEqual(payload['type'], 'update')
        self.assertEqual(payload['fp'], 'fpC')
        self.assertEqual(payload['rows'], [{'k': 1}])
        loop.call_soon_threadsafe.assert_called_once()
        serve._MC_SUBS['loop'] = None

    def test_query_failure_counts_and_continues(self):
        _sub('fpD', 'qD')
        before = serve._MC_FAILURES['ws']
        with unittest.mock.patch.object(
                mc_realtime, 'query_tables',
                return_value=frozenset({'kv_state'})), \
                unittest.mock.patch.object(
                    mc_realtime, 'run_query',
                    side_effect=RuntimeError('pg down')):
            serve._mc_push_changed(['kv_state'], {})
        self.assertEqual(serve._MC_FAILURES['ws'], before + 1)

    def test_closed_loop_counts_failures(self):
        _sub('fpE', 'qE')
        before = serve._MC_FAILURES['ws']
        loop = unittest.mock.MagicMock()
        loop.is_closed.return_value = True
        with unittest.mock.patch.object(
                mc_realtime, 'query_tables',
                return_value=frozenset({'kv_state'})), \
                unittest.mock.patch.object(
                    mc_realtime, 'run_query', return_value=[]):
            serve._MC_SUBS['loop'] = loop
            serve._mc_push_changed(['kv_state'], {})
        serve._MC_SUBS['loop'] = None
        self.assertEqual(serve._MC_FAILURES['ws'], before + 1)

    def test_send_failure_counts(self):
        _sub('fpF', 'qF')
        before = serve._MC_FAILURES['ws']
        loop = unittest.mock.MagicMock()
        loop.is_closed.return_value = False
        loop.call_soon_threadsafe.side_effect = RuntimeError('loop dying')
        with unittest.mock.patch.object(
                mc_realtime, 'query_tables',
                return_value=frozenset({'kv_state'})), \
                unittest.mock.patch.object(
                    mc_realtime, 'run_query', return_value=[]):
            serve._MC_SUBS['loop'] = loop
            serve._mc_push_changed(['kv_state'], {})
        serve._MC_SUBS['loop'] = None
        self.assertEqual(serve._MC_FAILURES['ws'], before + 1)


class EnsureListener(unittest.TestCase):
    def test_no_postgres_no_thread(self):
        import db_backend
        with unittest.mock.patch.object(db_backend, 'is_postgres',
                                        return_value=False):
            thread_before = serve._MC_LISTENER['thread']
            serve._mc_ensure_listener()
            self.assertIs(serve._MC_LISTENER['thread'], thread_before)

    def test_existing_thread_is_never_restarted(self):
        sentinel = object()
        saved = serve._MC_LISTENER['thread']
        serve._MC_LISTENER['thread'] = sentinel
        try:
            serve._mc_ensure_listener()
        finally:
            serve._MC_LISTENER['thread'] = saved


class SealEndpoint(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(serve.app)
        self.sess = unittest.mock.patch.object(serve, 'verify_session',
                                               return_value=True)
        self.sess.start()
        self.addCleanup(self.sess.stop)

    def test_requires_session(self):
        with unittest.mock.patch.object(serve, 'verify_session',
                                        return_value=False):
            res = self.client.post('/api/mc/seal', json={})
        self.assertEqual(res.status_code, 401)

    def test_requires_json(self):
        res = self.client.post('/api/mc/seal', content=b'not json',
                               headers={'content-type': 'application/json'})
        self.assertEqual(res.status_code, 400)

    def test_unknown_query_404(self):
        with unittest.mock.patch.object(
                mc_realtime, 'seal', side_effect=KeyError('q')):
            res = self.client.post('/api/mc/seal', json={'query': 'q'})
        self.assertEqual(res.status_code, 404)

    def test_value_error_400(self):
        with unittest.mock.patch.object(
                mc_realtime, 'seal',
                side_effect=ValueError('too many params')):
            res = self.client.post('/api/mc/seal',
                                   json={'query': 'q', 'params': [1]})
        self.assertEqual(res.status_code, 400)

    def test_sealed_returns_bytes_body(self):
        from starlette.responses import PlainTextResponse
        with unittest.mock.patch.object(
                mc_realtime, 'seal',
                return_value=PlainTextResponse('CAP')):
            res = self.client.post('/api/mc/seal',
                                   json={'query': 'q', 'params': []})
        self.assertEqual(res.text, 'CAP')


class StatusAndPage(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(serve.app)
        self.sess = unittest.mock.patch.object(serve, 'verify_session',
                                               return_value=True)
        self.sess.start()
        self.addCleanup(self.sess.stop)

    def test_status_shape(self):
        serve._MC_SUBS['by_fp'].clear()
        _sub('fpS', 'qS')
        res = self.client.get('/api/mc/status').json()
        self.assertTrue(res['enabled'])
        self.assertIn('actions', res['queries'])
        self.assertIn('failures', res)
        self.assertIn('subscriptions', res)

    def test_page_served_from_disk(self):
        res = self.client.get('/mc')
        self.assertEqual(res.status_code, 200)
        self.assertIn('text/html', res.headers['content-type'])
        res2 = self.client.get('/mc')
        self.assertEqual(res2.status_code, 200)   # cache path

    def test_page_missing_raises_404(self):
        fake_root = tempfile.mkdtemp(prefix='tt-nomc-')
        self.addCleanup(shutil.rmtree, fake_root, ignore_errors=True)
        with unittest.mock.patch.object(serve, 'ROOT', fake_root):
            res = self.client.get('/mc')
        self.assertEqual(res.status_code, 404)


class CiEndpoint(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(serve.app)
        self.sess = unittest.mock.patch.object(serve, 'verify_session',
                                               return_value=True)
        self.sess.start()
        self.addCleanup(self.sess.stop)
        serve._MC_CI.update({'at': 0.0, 'data': None})

    def tearDown(self):
        serve._MC_CI.update({'at': 0.0, 'data': None})

    def test_runs_and_caches(self):
        runs = [{'databaseId': 1, 'status': 'completed'}]

        def fake_run(*a, **k):
            out = unittest.mock.MagicMock()
            out.returncode = 0
            out.stdout = json.dumps(runs)
            return out
        with unittest.mock.patch.object(subprocess, 'run',
                                        side_effect=fake_run):
            first = self.client.get('/api/mc/ci').json()
            second = self.client.get('/api/mc/ci').json()
        self.assertTrue(first['ok'])
        self.assertEqual(first['runs'], runs)
        self.assertEqual(second, {'ok': True, 'runs': runs})

    def test_gh_failure_is_soft(self):
        def fake_run(*a, **k):
            out = unittest.mock.MagicMock()
            out.returncode = 1
            out.stdout = ''
            return out
        with unittest.mock.patch.object(subprocess, 'run',
                                        side_effect=fake_run):
            data = self.client.get('/api/mc/ci').json()
        self.assertFalse(data['ok'])
        self.assertEqual(data['runs'], [])

    def test_exception_is_soft(self):
        with unittest.mock.patch.object(
                subprocess, 'run', side_effect=OSError('no gh')):
            data = self.client.get('/api/mc/ci').json()
        self.assertFalse(data['ok'])
        self.assertIn('no gh', data['error'])


class SaveProjectionHook(unittest.TestCase):
    def test_projection_failure_is_counted(self):
        hook = _MC_SAVE_HOOK[0]
        calls = []
        with unittest.mock.patch.object(
                mc_projection, 'sync',
                side_effect=RuntimeError('pg down')), \
                unittest.mock.patch.object(
                    mc_projection, 'count_failure') as cf, \
                unittest.mock.patch.object(
                    serve, '_mc_orig_save',
                    side_effect=lambda data: calls.append(data)):
            hook({'agents': {}})
        self.assertEqual(calls, [{'agents': {}}])
        cf.assert_called_once()

    def test_projection_success_not_counted(self):
        hook = _MC_SAVE_HOOK[0]
        with unittest.mock.patch.object(mc_projection, 'sync') as sync, \
                unittest.mock.patch.object(
                    mc_projection, 'count_failure') as cf, \
                unittest.mock.patch.object(serve, '_mc_orig_save',
                                           side_effect=lambda d: None):
            hook(None)
        # Non-dict state projects as an empty payload (pinned behavior).
        sync.assert_called_once_with({})
        cf.assert_not_called()
