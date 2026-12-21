"""Free-pool reconcile-pass tests (serve_parts/055_free_pool.py): the
/models listing URL, the pinned-model matcher, health persistence, and
the reconcile pass (ok / missing-streak / stale / unverified paths)."""
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-fprecon-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
        LIBRARY_DIR=os.path.join(_TMP, 'library'),
        PASSPORT_PATH=os.path.join(_TMP, 'library', '.passport.json'),
        _load_env=lambda key=None: {'GROQ_API_KEY': 'test-groq-key'},
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


def _reset_health():
    serve._freepool_health_state.update({'loaded': False, 'endpoints': {}})
    with serve._db() as conn:
        conn.execute("DELETE FROM settings WHERE key = 'freepoolEndpointHealth'")


class UrlAndMatcher(unittest.TestCase):
    def test_models_url_strips_chat_completions(self):
        self.assertEqual(serve._freepool_models_url(
            'https://api.x/v1/chat/completions'), 'https://api.x/v1/models')
        self.assertEqual(serve._freepool_models_url(
            'https://api.x/v1/chat/completions/'),
            'https://api.x/v1/models')
        self.assertEqual(serve._freepool_models_url(
            'https://api.x/v1/'), 'https://api.x/v1/models')
        self.assertEqual(serve._freepool_models_url(''),
                         '/models')

    def test_model_missing_exact_and_variants(self):
        ep = {'model': 'vendor/big-slug:free'}
        self.assertFalse(serve._freepool_model_missing(
            ep, ['vendor/big-slug:free', 'other']))
        self.assertFalse(serve._freepool_model_missing(
            ep, ['renamed/big-slug']))          # basename variant
        self.assertFalse(serve._freepool_model_missing(
            ep, ['vendor/big-slug']))           # suffix dropped
        self.assertFalse(serve._freepool_model_missing(
            ep, ['vendor/big-slug:batch']))     # :batch variant
        self.assertTrue(serve._freepool_model_missing(
            ep, ['vendor/renamed-slug', 'other']))
        self.assertFalse(serve._freepool_model_missing(
            {'model': ''}, []))                 # no pin: never missing


class HealthStore(unittest.TestCase):
    def tearDown(self):
        _reset_health()

    def test_load_ignores_bad_json(self):
        serve._set_setting('freepoolEndpointHealth', '{not json')
        serve._freepool_health_load()
        self.assertEqual(serve._freepool_health_state['endpoints'], {})

    def test_load_restores_saved_health(self):
        serve._freepool_health_state['endpoints'] = {
            'ep1': {'stale': True}}
        serve._freepool_health_state['loaded'] = False
        serve._freepool_health_save()
        serve._freepool_health_state.update(
            {'loaded': False, 'endpoints': {}})
        serve._freepool_health_load()
        self.assertEqual(
            serve._freepool_health_state['endpoints']['ep1']['stale'], True)


class Reconcile(unittest.TestCase):
    def setUp(self):
        _reset_health()
        with serve._db() as conn:
            conn.execute('DELETE FROM health_alerts')

    def tearDown(self):
        _reset_health()

    def _cfg(self, eps):
        return {'mode': 'free-first', 'endpoints': eps}

    def _listing(self, ids):
        body = json.dumps({'data': [{'id': i} for i in ids]}).encode()

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                return body
        return Resp

    def test_auto_endpoints_are_skipped(self):
        cfg = self._cfg([
            {'name': 'or-free', 'service': 'openrouter',
             'openrouter_free': True, 'model': 'x', 'api_key_env': ''},
            {'name': 'gem-auto', 'service': 'gemini', 'model': 'auto',
             'api_key_env': ''},
        ])
        with unittest.mock.patch.object(serve, '_free_pool_cfg',
                                        return_value=cfg):
            out = serve._freepool_reconcile()
        self.assertEqual(out, {})

    def test_ok_pass_clears_state(self):
        cfg = self._cfg([
            {'name': 'groq-x', 'service': 'groq', 'model': 'm1',
             'api_key_env': 'GROQ_API_KEY',
             'base_url': 'https://groq.example/openai/v1/chat/completions'},
        ])
        with unittest.mock.patch.object(serve, '_free_pool_cfg',
                                        return_value=cfg), \
                unittest.mock.patch.object(
                    serve, '_safe_urlopen',
                    side_effect=lambda req, **k:
                    self._listing(['m1', 'm2'])()):
            out = serve._freepool_reconcile()
        self.assertEqual(out, {'groq-x': ('ok', '')})
        rec = serve._freepool_health_state['endpoints']['groq-x']
        self.assertFalse(rec['stale'])
        self.assertEqual(rec['missing_streak'], 0)

    def test_missing_twice_marks_stale_and_alerts(self):
        cfg = self._cfg([
            {'name': 'groq-x', 'service': 'groq', 'model': 'gone',
             'api_key_env': 'GROQ_API_KEY',
             'base_url': 'https://groq.example/v1/chat/completions'},
        ])
        urlopen = unittest.mock.patch.object(
            serve, '_safe_urlopen',
            side_effect=lambda req, **k: self._listing(['m1', 'm2'])())
        with unittest.mock.patch.object(serve, '_free_pool_cfg',
                                        return_value=cfg), \
                unittest.mock.patch.object(serve, 'log_action') as la:
            with urlopen:
                serve._freepool_reconcile()
            with urlopen:
                serve._freepool_reconcile()
        rec = serve._freepool_health_state['endpoints']['groq-x']
        self.assertTrue(rec['stale'])
        self.assertEqual(rec['missing_streak'], 2)
        la.assert_called_once()
        self.assertEqual(la.call_args[0][1], 'freepool_model_stale')
        with serve._db() as conn:
            rows = conn.execute(
                "SELECT COUNT(*) FROM health_alerts WHERE"
                " category = 'free-pool'").fetchone()
        # Two alerts: the staleness transition AND the midnight reminder
        # (2026-12-21: a stale endpoint must re-alert once per UTC day -- the
        # 2026-12-14 nous flag fired once and sat silent for a week).
        self.assertEqual(rows[0], 2)
        self.assertEqual(rec['remind_day'], serve._utc_today())

    def test_unverified_leaves_streak_untouched(self):
        cfg = self._cfg([
            {'name': 'groq-x', 'service': 'groq', 'model': 'gone',
             'api_key_env': 'GROQ_API_KEY',
             'base_url': 'https://groq.example/v1/chat/completions'},
        ])
        with unittest.mock.patch.object(serve, '_free_pool_cfg',
                                        return_value=cfg), \
                unittest.mock.patch.object(
                    serve, '_safe_urlopen',
                    side_effect=urllib.error.HTTPError(
                        'u', 403, 'forbidden', None, None)):
            out = serve._freepool_reconcile()
        self.assertEqual(out['groq-x'][0], 'unverified')
        self.assertIn('HTTP 403', out['groq-x'][1])
        rec = serve._freepool_health_state['endpoints']['groq-x']
        self.assertEqual(rec.get('missing_streak', 0), 0)
        self.assertFalse(rec.get('stale', False))

    def test_generic_exception_is_unverified(self):
        cfg = self._cfg([
            {'name': 'groq-x', 'service': 'groq', 'model': 'm1',
             'api_key_env': 'GROQ_API_KEY',
             'base_url': 'https://groq.example/v1/chat/completions'},
        ])
        with unittest.mock.patch.object(serve, '_free_pool_cfg',
                                        return_value=cfg), \
                unittest.mock.patch.object(
                    serve, '_safe_urlopen',
                    side_effect=OSError('no route')):
            out = serve._freepool_reconcile()
        self.assertEqual(out['groq-x'][0], 'unverified')
        self.assertIn('no route', out['groq-x'][1])
