"""130_run_browser_act_sync network plumbing: the HTTP cache, resilient
urlopen, model circuit breaker, api-key auth health, plain-writing
directive, free-pool fallback slugs and the 413 degrade shrink."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve  # noqa: E402

_TMP = None
_PATCHER = None


class _FakeTime(object):
    def __init__(self):
        self.t = 10_000.0

    def time(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-act-net-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'net.db'),
        THINK_TANK_DIR=_TMP,
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


class HttpCacheText(unittest.TestCase):
    def tearDown(self):
        shutil.rmtree(serve.HTTP_CACHE_DIR, ignore_errors=True)

    def test_write_read_roundtrip(self):
        serve._write_http_cache('http://x/1', None, 'http://x/1',
                                'text/html', '<html/>', False,
                                'etag-1', 7.0, 300)
        meta = serve._read_http_cache('http://x/1')
        self.assertEqual(meta['body'], '<html/>')
        self.assertEqual(meta['final_url'], 'http://x/1')
        self.assertEqual(meta['etag'], 'etag-1')
        self.assertFalse(meta['truncated'])

    def test_missing_or_corrupt_cache_reads_as_none(self):
        self.assertIsNone(serve._read_http_cache('http://x/missing'))
        serve._write_http_cache('http://x/2', None, 'http://x/2', 't',
                                'b', False, '', 0, 10)
        meta_path, _body = serve._http_cache_paths('http://x/2')
        with open(meta_path, 'w') as fh:
            fh.write('{broken')
        self.assertIsNone(serve._read_http_cache('http://x/2'))

    def test_bytes_roundtrip_and_namespaced_keys(self):
        serve._write_http_cache_bytes('http://x/3', 'http://p', 'f', 'img',
                                      b'raw1', True, 'e2', 0, 500,
                                      namespace='ns1')
        meta = serve._read_http_cache_bytes('http://x/3', proxy='http://p',
                                            namespace='ns1')
        self.assertEqual(meta['raw'], b'raw1')
        self.assertTrue(meta['truncated'])
        other = serve._read_http_cache_bytes('http://x/3')
        self.assertIsNone(other)

    def test_ttl_from_headers(self):
        h = {'Cache-Control': 'no-store'}
        self.assertIsNone(serve._cache_ttl_from_headers(h))
        self.assertEqual(
            serve._cache_ttl_from_headers({'Cache-Control': 'no-cache'}), 0)
        self.assertEqual(
            serve._cache_ttl_from_headers(
                {'Cache-Control': 'max-age=120'}), 120)
        self.assertEqual(
            serve._cache_ttl_from_headers(
                {'Cache-Control': 'max-age=999999'}), 24 * 3600)
        self.assertEqual(serve._cache_ttl_from_headers({}),
                         serve.HTTP_CACHE_TTL_S)


class Resilience(unittest.TestCase):
    def setUp(self):
        self.ft = _FakeTime()
        self.p = unittest.mock.patch.object(serve, 'time', self.ft)
        self.p.start()
        self.addCleanup(self.p.stop)

    def _urlopen(self, side_effects):
        return unittest.mock.patch.object(
            serve.urllib.request, 'urlopen',
            side_effect=side_effects)

    def test_non_retryable_status_raises_immediately(self):
        err = serve.urllib.error.HTTPError('http://x', 400, 'bad', None,
                                           None)
        with self._urlopen(err), self.assertRaises(
                serve.urllib.error.HTTPError):
            serve._urlopen_with_resilience(
                serve.urllib.request.Request('http://x'), 5)
        self.assertEqual(self.ft.t, 10_000.0)  # no sleeps

    def test_retryable_then_success_returns_bytes(self):
        err = serve.urllib.error.HTTPError('http://x', 429, 'slow', None,
                                           None)

        class Resp(object):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b'payload'

        with self._urlopen([err, Resp()]):
            out = serve._urlopen_with_resilience(
                serve.urllib.request.Request('http://x'), 5)
        self.assertEqual(out, b'payload')
        self.assertEqual(self.ft.t, 10_000.5)  # one backoff sleep

    def test_all_attempts_retryable_raises_last(self):
        errs = [serve.urllib.error.HTTPError('http://x', 503, 'down', None,
                                             None) for _ in range(3)]
        with self._urlopen(errs), self.assertRaises(
                serve.urllib.error.HTTPError):
            serve._urlopen_with_resilience(
                serve.urllib.request.Request('http://x'), 5)
        self.assertEqual(round(self.ft.t - 10_000.0, 1), 1.5)

    def test_bare_timeout_gets_readable_wrap(self):
        with self._urlopen([
                __import__('socket').timeout()]), self.assertRaises(
                TimeoutError) as ctx:
            serve._urlopen_with_resilience(
                serve.urllib.request.Request('http://x/y'), 5,
                max_attempts=1)
        self.assertIn('http://x/y', str(ctx.exception))
        self.assertIn('timed out', str(ctx.exception))

    def test_descriptive_url_error_propagates(self):
        with self._urlopen([
                serve.urllib.error.URLError('net down')]), self.assertRaises(
                serve.urllib.error.URLError):
            serve._urlopen_with_resilience(
                serve.urllib.request.Request('http://x'), 5,
                max_attempts=1)


class ModelCircuit(unittest.TestCase):
    def setUp(self):
        self.ft = _FakeTime()
        self.p1 = unittest.mock.patch.object(serve, 'time', self.ft)
        self.p1.start()
        self.addCleanup(self.p1.stop)
        self._state = dict(serve._model_circuit_state)
        self.addCleanup(
            lambda: serve._model_circuit_state.clear()
            or serve._model_circuit_state.update(self._state))
        self.log = unittest.mock.MagicMock()
        self.p2 = unittest.mock.patch.object(serve, 'log_action', self.log)
        self.p2.start()
        self.addCleanup(self.p2.stop)

    def test_fresh_slug_is_closed(self):
        self.assertFalse(serve.is_model_circuit_broken('m-fresh'))

    def test_failures_open_then_probe_closes(self):
        for _ in range(serve.CIRCUIT_BREAKER_THRESHOLD):
            serve.record_model_result('m1', False)
        self.assertTrue(serve.is_model_circuit_broken('m1'))
        self.log.assert_called_once()
        self.assertEqual(self.log.call_args.args[1],
                         'model_circuit_broken')
        state = serve._model_circuit_state['m1']
        self.assertEqual(state['open_until'] - self.ft.t,
                         serve.CIRCUIT_BREAKER_COOLDOWN_S)
        # the streak is pinned at the threshold while OPEN
        serve.record_model_result('m1', False)
        self.assertEqual(state['consecutive_failures'],
                         serve.CIRCUIT_BREAKER_THRESHOLD)

    def test_freepool_cooldown_is_15_minutes(self):
        slug = '@freepool:low:groq-main'
        for _ in range(serve.CIRCUIT_BREAKER_THRESHOLD):
            serve.record_model_result(slug, False)
        state = serve._model_circuit_state[slug]
        self.assertAlmostEqual(state['open_until'] - self.ft.t,
                               serve.FREE_POOL_CIRCUIT_COOLDOWN_S)

    def test_half_open_allows_exactly_one_probe(self):
        serve.record_model_result('m2', False)
        serve.record_model_result('m2', False)
        serve.record_model_result('m2', False)
        self.ft.t += serve.CIRCUIT_BREAKER_COOLDOWN_S + 1
        self.assertFalse(serve.is_model_circuit_broken('m2'))  # probe
        self.assertTrue(serve.is_model_circuit_broken('m2'))  # no ride-along
        serve.record_model_result('m2', True)
        self.assertFalse(serve.is_model_circuit_broken('m2'))
        self.assertEqual(self.log.call_args.args[1],
                         'model_circuit_recovered')

    def test_victory_lap_clears_a_partial_streak(self):
        serve.record_model_result('m3', False)
        serve.record_model_result('m3', True)
        self.assertFalse(serve.is_model_circuit_broken('m3'))


class ApiKeyHealth(unittest.TestCase):
    def setUp(self):
        self._health = dict(serve._api_key_health)
        self.addCleanup(lambda: serve._api_key_health.clear()
                        or serve._api_key_health.update(self._health))
        serve._api_key_health.clear()
        self.log = unittest.mock.MagicMock()
        self.p = unittest.mock.patch.object(serve, 'log_action', self.log)
        self.p.start()
        self.addCleanup(self.p.stop)

    def test_key_scope_service_and_env(self):
        self.assertEqual(
            serve._provider_key_scope(
                {'service': 'gemini', 'api_key_env': 'G3'}),
            'gemini:G3')
        self.assertEqual(
            serve._provider_key_scope({'service': 'groq'}), 'groq')
        self.assertEqual(serve._provider_key_scope('nope'), 'unknown')
        self.assertEqual(serve._provider_key_scope(None), 'unknown')

    def test_streak_blocks_then_probe_and_recovery_work(self):
        serve._note_api_key_failure('kv', 403)
        self.assertFalse(serve._api_key_is_broken('kv'))  # one blip
        snap = serve._api_key_auth_failures_snapshot()
        self.assertNotIn('kv', snap)  # below threshold
        serve._note_api_key_failure('kv', 403)
        self.assertTrue(serve._api_key_is_broken('kv'))
        snap = serve._api_key_auth_failures_snapshot()
        self.assertTrue(snap['kv']['blocked'])
        self.assertEqual(snap['kv']['consecutive_failures'], 2)
        serve._note_api_key_success('kv')
        self.assertFalse(serve._api_key_is_broken('kv'))

    def test_half_open_probe_is_single_shot_and_rearms(self):
        for _ in range(serve.API_KEY_AUTH_FAILURE_THRESHOLD):
            serve._note_api_key_failure('kv', 401)
        entry = serve._api_key_health['kv']
        entry['blocked_until'] = time.time() - 1
        self.assertFalse(serve._api_key_is_broken('kv'))  # probe granted
        self.assertTrue(serve._api_key_is_broken('kv'))
        serve._note_api_key_failure('kv', 401)
        self.assertTrue(serve._api_key_is_broken('kv'))


class PlainWriting(unittest.TestCase):
    def test_directive_appends_to_first_system_message(self):
        msgs = [{'role': 'system', 'content': 'be terse'},
                {'role': 'user', 'content': 'hi'}]
        out = serve._apply_plain_writing(msgs)
        self.assertIsNot(out, msgs)
        self.assertIn('Write plainly', out[0]['content'])
        self.assertTrue(out[0]['content'].startswith('be terse'))
        self.assertEqual(out[1], msgs[1])

    def test_already_directived_system_is_untouched(self):
        import copy
        msgs = [{'role': 'system', 'content': 'Write plainly: \n x'}]
        out = serve._apply_plain_writing(msgs)
        # content identical (single directive) but the list is always a copy
        self.assertEqual(out, msgs)
        self.assertIsNot(out, msgs)
        self.assertEqual(out[0]['content'].count('Write plainly'), 1)

    def test_no_system_message_returns_the_list(self):
        msgs = [{'role': 'user', 'content': 'yo'}]
        self.assertEqual(serve._apply_plain_writing(msgs), msgs)
        self.assertEqual(serve._apply_plain_writing(None), [])

    def test_ban_list_is_injected(self):
        out = serve._apply_plain_writing([{'role': 'system', 'content': 's'}])
        self.assertIn(serve.PLAIN_WRITING_BAN_LIST[0].split()[0],
                      out[0]['content'])


class FreePoolFallbackSlugs(unittest.TestCase):
    def test_depth_cap_returns_empty(self):
        self.assertEqual(
            serve._free_pool_fallback_slugs(
                '@freepool:low:x', serve.TIER_FALLBACK_MAX_DEPTH), [])

    def test_failed_endpoint_names_are_deduped_and_band_scoped(self):
        cfg = {'bands': ['low'],
               'endpoints': [
                   {'name': 'failed-one', 'bands': ['low']},
                   {'name': 'failed-one', 'bands': ['low']},
                   {'name': 'coding-only', 'bands': ['coding']},
                   {'name': 'healthy', 'bands': ['low']}]}
        p = unittest.mock.patch.multiple(
            serve,
            _free_pool_cfg=lambda: cfg,
            _freepool_ready=lambda ep, band: ep['name'] == 'healthy',
            _freepool_paid_fallback=lambda model: None,
            _low_paid_blocked=lambda: False,
        )
        p.start()
        self.addCleanup(p.stop)
        out = serve._free_pool_fallback_slugs('@freepool:low:failed-one', 0)
        self.assertEqual(out, ['@freepool:low:healthy'])

    def test_paid_fallback_appends_without_free_eps(self):
        cfg = {'bands': ['low'],
               'endpoints': [{'name': 'a', 'bands': ['low']}]}
        p = unittest.mock.patch.multiple(
            serve,
            _free_pool_cfg=lambda: cfg,
            _freepool_ready=lambda ep, band: True,
            _freepool_paid_fallback=lambda model: '@provider:low',
            _low_paid_blocked=lambda: False,
        )
        p.start()
        self.addCleanup(p.stop)
        # the failed slug itself is in `tried`, so only the paid leg survives
        out = serve._free_pool_fallback_slugs('@freepool:low:a', 0)
        self.assertEqual(out, ['@provider:low'])

    def test_blocked_paid_route_is_skipped(self):
        p = unittest.mock.patch.multiple(
            serve,
            _freepool_route_for_band=lambda band, force=False:
                '@freepool:low:x',
            _low_paid_blocked=lambda: True,
        )
        p.start()
        self.addCleanup(p.stop)
        out = serve._free_pool_fallback_slugs('@provider:low', 0)
        self.assertEqual(out, [])


class DegradeFit(unittest.TestCase):
    def test_under_limit_returns_messages_unchanged(self):
        msgs = [{'role': 'user', 'content': 'hi'}]
        self.assertEqual(serve._degrade_fit_free_pool(msgs), msgs)

    def test_keeps_system_head_and_last_turns_trimmed(self):
        big = 'q' * 30000
        msgs = [{'role': 'system', 'content': big},
                {'role': 'user', 'content': 'turn1'},
                {'role': 'user', 'content': big},
                {'role': 'user', 'content': 'last question'}]
        out = serve._degrade_fit_free_pool(msgs, total_limit=50000,
                                           msg_limit=12000)
        self.assertEqual([m['role'] for m in out],
                         ['system', 'user', 'user', 'user'])
        self.assertIn('last question', out[-1]['content'])

    def test_non_dict_items_are_dropped(self):
        # under the size budget the original list (strays included) is kept
        msgs = ['stray', {'role': 'user', 'content': 'hi'}]
        self.assertEqual(serve._degrade_fit_free_pool(msgs), msgs)
        # past the budget the rebuild keeps dicts only
        big = 'z' * 30000
        out = serve._degrade_fit_free_pool(
            ['stray', None, {'role': 'user', 'content': 'x' + big}],
            total_limit=10000, msg_limit=12000)
        self.assertEqual([m['role'] for m in out], ['user'])
        self.assertIn('x', out[0]['content'])
        self.assertLess(len(out[0]['content']), 30000)


if __name__ == '__main__':
    unittest.main()
