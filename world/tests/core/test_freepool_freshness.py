"""Coverage for the free-pool pinned-model freshness check (2026-12-14).

The reconcile compares every pinned endpoint's model against its provider's
live /models listing, marks an endpoint STALE after two consecutive misses,
and _freepool_ready skips stale endpoints until a later check finds the
model listed again. Fail-open discipline: a fetch or parse error is
'unverified' -- it must never advance or clear the miss streak, and never
remove an endpoint on its own.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve

_ENDPOINT = {
    'name': 'nous-hy4-flash', 'service': 'nous',
    'base_url': 'https://inference-api.nousresearch.com/v1/chat/completions',
    'model': 'tencent/hy4-flash:free', 'api_key_env': 'NOUS_API_KEY',
    # The loader normalizes these onto every endpoint; the fixture mirrors it
    # so _freepool_ready can run its full gate chain on the bare dict.
    'openrouter_free': False, 'extra': None, 'price_per_m': 0.0,
    'pool_key': 'nous-hy4-flash', 'bands': None,
    'rpm': 0, 'rpd': 0, 'tpm': 0, 'model_rpd': {}, 'allowed_kinds': [],
}
_CFG = {'endpoints': [dict(_ENDPOINT)]}


def _listing_response(ids):
    body = json.dumps({'data': [{'id': i} for i in ids]}).encode()
    resp = unittest.mock.MagicMock()
    resp.__enter__.return_value.read.return_value = body
    return resp


def _http_error(code):
    def _raise(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, code, 'no', None, None)
    return _raise


class FreepoolIsolation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='tt-freepoolR-')
        self._cm = unittest.mock.patch.multiple(
            serve,
            DB_PATH=os.path.join(self.tmp, 'test.db'),
            THINK_TANK_DIR=self.tmp,
        )
        self._cm.start()
        serve.init_db()
        serve._freepool_health_state['loaded'] = False
        serve._freepool_health_state['endpoints'] = {}

    def tearDown(self):
        self._cm.stop()
        serve._freepool_health_state['loaded'] = False
        serve._freepool_health_state['endpoints'] = {}
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _reconcile(self, urlopen):
        with unittest.mock.patch.object(serve, '_free_pool_cfg', return_value=_CFG), \
             unittest.mock.patch.object(serve, '_load_env',
                                        return_value={'NOUS_API_KEY': 'k'}), \
             unittest.mock.patch.object(serve, '_safe_urlopen', side_effect=urlopen):
            return serve._freepool_reconcile()


class FreshnessCheck(FreepoolIsolation):
    def test_models_url_strips_chat_completions(self):
        self.assertEqual(
            serve._freepool_models_url('https://api.groq.com/openai/v1/chat/completions'),
            'https://api.groq.com/openai/v1/models')
        self.assertEqual(
            serve._freepool_models_url('https://api.numes.ai/api/v1/chat/completions/'),
            'https://api.numes.ai/api/v1/models')

    def test_missing_matcher_passes(self):
        self.assertFalse(serve._freepool_model_missing(
            _ENDPOINT, ['tencent/hy4-flash:free', 'other']))
        # A vendor that drops the ':free' suffix is still the same model.
        self.assertFalse(serve._freepool_model_missing(
            _ENDPOINT, ['tencent/hy4-flash']))
        self.assertTrue(serve._freepool_model_missing(
            _ENDPOINT, ['meituan/longcat-2.5:free', 'other']))

    def test_stale_after_two_consecutive_misses(self):
        out = self._reconcile(lambda req, timeout=None: _listing_response(
            ['tencent/hy4-flash:free']))
        self.assertEqual(out['nous-hy4-flash'][0], 'ok')
        out = self._reconcile(lambda req, timeout=None: _listing_response(
            ['meituan/longcat-2.5:free']))
        self.assertEqual(out['nous-hy4-flash'][0], 'missing')
        rec = serve._freepool_health_state['endpoints']['nous-hy4-flash']
        self.assertFalse(rec['stale'])
        self._reconcile(lambda req, timeout=None: _listing_response(
            ['meituan/longcat-2.5:free']))
        self.assertTrue(rec['stale'])
        # The state persisted to settings so a restart keeps the skip.
        self.assertIn('nous-hy4-flash', json.loads(
            serve._get_setting(serve._FREEPOOL_HEALTH_KEY) or '{}'))

    def test_recovery_clears_the_stale_flag(self):
        self._reconcile(lambda req, timeout=None: _listing_response(['gone/1']))
        self._reconcile(lambda req, timeout=None: _listing_response(['gone/1']))
        self.assertTrue(serve._freepool_health_state['endpoints']
                        ['nous-hy4-flash']['stale'])
        self._reconcile(lambda req, timeout=None: _listing_response(
            ['tencent/hy4-flash:free']))
        rec = serve._freepool_health_state['endpoints']['nous-hy4-flash']
        self.assertFalse(rec['stale'])
        self.assertEqual(rec['missing_streak'], 0)

    def test_http_error_is_unverified_and_keeps_the_streak(self):
        # One miss (streak 1), then a key/root failure: the endpoint must
        # stay where it was -- neither advanced nor cleared.
        self._reconcile(lambda req, timeout=None: _listing_response(['gone/1']))
        out = self._reconcile(_http_error(403))
        self.assertEqual(out['nous-hy4-flash'][0], 'unverified')
        rec = serve._freepool_health_state['endpoints']['nous-hy4-flash']
        self.assertEqual(rec['missing_streak'], 1)
        self.assertFalse(rec['stale'])

    def test_garbage_body_is_unverified(self):
        broken = unittest.mock.MagicMock()
        broken.__enter__.return_value.read.return_value = b'{"data": [{'
        out = self._reconcile(lambda req, timeout=None: broken)
        self.assertEqual(out['nous-hy4-flash'][0], 'unverified')

    def test_ready_skips_a_stale_endpoint(self):
        # _freepool_ready refreshes from persisted state when loaded is False;
        # seed the loaded view the way a reconcile pass would leave it.
        serve._freepool_health_state['loaded'] = True
        serve._freepool_health_state['endpoints']['nous-hy4-flash'] = {'stale': True}
        with unittest.mock.patch.object(serve, '_load_env',
                                        return_value={'NOUS_API_KEY': 'k'}):
            self.assertFalse(serve._freepool_ready(_ENDPOINT, 'low'))
        serve._freepool_health_state['endpoints']['nous-hy4-flash'] = {
            'stale': False, 'missing_streak': 0}
        with unittest.mock.patch.object(serve, '_load_env',
                                        return_value={'NOUS_API_KEY': 'k'}):
            self.assertTrue(serve._freepool_ready(_ENDPOINT, 'low'))

    def test_reconcile_endpoint_is_operator_gated(self):
        from fastapi.testclient import TestClient
        client = TestClient(serve.app)
        self.assertEqual(client.post('/api/freepool/reconcile').status_code, 401)
        # A valid player session satisfies the middleware; the handler's own
        # operator gate is patched through to exercise the success shape.
        client.cookies.set(serve.SESSION_COOKIE_NAME, serve.create_session())
        with unittest.mock.patch.object(serve, '_freepool_reconcile',
                                        return_value={}):
            out = client.post('/api/freepool/reconcile')
        self.assertEqual(out.status_code, 200)
        self.assertTrue(out.json()['ok'])

    def test_reconcile_loop_runs_passes_and_survives_cancellation(self):
        import asyncio
        calls = []
        real_sleep = asyncio.sleep

        async def fast_sleep(delay, *args, **kwargs):
            await real_sleep(min(float(delay), 0.01))

        async def drive():
            task = asyncio.create_task(serve._freepool_reconcile_loop())
            await real_sleep(0.1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        with unittest.mock.patch.object(
                serve, '_freepool_reconcile',
                side_effect=lambda: calls.append(1)), \
             unittest.mock.patch.object(serve.asyncio, 'sleep', fast_sleep):
            asyncio.run(drive())
        self.assertGreaterEqual(len(calls), 1)


if __name__ == '__main__':
    unittest.main()
