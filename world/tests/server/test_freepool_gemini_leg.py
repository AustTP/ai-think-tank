"""Free-pool Gemini leg tests (serve_parts/055_free_pool.py): the live
models gather with its one-hour cache, band rotation order, per-model
daily caps, and the small time helpers."""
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


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-freepool-gem-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


def _reset():
    with serve._free_pool_lock:
        serve._free_pool_state['gem_models'].clear()


def _cfg(**over):
    ep = {'name': 'gem-a', 'service': 'gemini', 'model': 'auto',
          'api_key_env': 'GEM_KEY'}
    ep.update(over)
    return {'mode': 'free-first', 'endpoints': [ep]}


class ModelsGather(unittest.TestCase):
    def setUp(self):
        _reset()

    def tearDown(self):
        _reset()

    def _listing(self, models):
        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({'models': models}).encode()
        return Resp()

    def test_filters_to_text_chat_workhorses(self):
        ep = _cfg()['endpoints'][0]
        with unittest.mock.patch.object(serve, '_load_env',
                                        return_value={
                                            'GEM_KEY': 'gk'}), \
                unittest.mock.patch.object(
                    serve.urllib.request, 'urlopen',
                    return_value=self._listing([
                        {'name': 'models/gemini-flash-x',
                         'supportedGenerationMethods':
                         ['generateContent']},
                        {'name': 'models/gemini-tts-a',
                         'supportedGenerationMethods':
                         ['generateContent']},
                        {'name': 'models/gemini-embed-b',
                         'supportedGenerationMethods': ['embedContent']},
                        {'name': 'models/gemini-no-methods', },
                    ])) as url:
            names = serve._freepool_gemini_models(ep)
        self.assertEqual(names, ['gemini-flash-x'])
        self.assertIn('pageSize=1000', url.call_args[0][0])

    def test_cache_holds_for_an_hour(self):
        ep = _cfg()['endpoints'][0]
        with unittest.mock.patch.object(serve, '_load_env',
                                        return_value={'GEM_KEY': 'gk'}), \
                unittest.mock.patch.object(
                    serve.urllib.request, 'urlopen',
                    return_value=self._listing([
                        {'name': 'models/gem-flash',
                         'supportedGenerationMethods':
                         ['generateContent']}])):
            serve._freepool_gemini_models(ep)
        with unittest.mock.patch.object(serve.urllib.request, 'urlopen',
                                        side_effect=AssertionError(
                                            'no refetch')):
            self.assertEqual(serve._freepool_gemini_models(ep),
                             ['gem-flash'])

    def test_no_key_keeps_last_known_good(self):
        ep = _cfg()['endpoints'][0]
        with unittest.mock.patch.object(serve, '_load_env',
                                        return_value={'GEM_KEY': 'gk'}), \
                unittest.mock.patch.object(
                    serve.urllib.request, 'urlopen',
                    return_value=self._listing([
                        {'name': 'models/gem-flash',
                         'supportedGenerationMethods':
                         ['generateContent']}])):
            serve._freepool_gemini_models(ep)
        # expire the cache, then fail the gather: last-known-good wins
        with serve._free_pool_lock:
            serve._free_pool_state['gem_models']['GEM_KEY']['at'] = 0.0
        with unittest.mock.patch.object(serve, '_load_env',
                                        return_value={}), \
                unittest.mock.patch.object(serve.urllib.request, 'urlopen',
                                           side_effect=OSError('down')):
            self.assertEqual(serve._freepool_gemini_models(ep),
                             ['gem-flash'])


class Candidates(unittest.TestCase):
    def setUp(self):
        _reset()
        with serve._db() as conn:
            conn.execute('DELETE FROM model_benchmark_scores')
            for name, score in (('google/gem-a', 50.0),
                                ('google/gem-b', 30.0),
                                ('google/gem-c', 40.0),
                                ('google/gem-think', 90.0)):
                conn.execute(
                    'INSERT INTO model_benchmark_scores (model_id,'
                    ' benchmark, score, checked_at) VALUES (?,?,?,?)',
                    (name, 'intelligence_index', score, time.time()))

    def tearDown(self):
        _reset()
        with serve._db() as conn:
            conn.execute('DELETE FROM model_benchmark_scores')

    def _ep(self, names):
        return _cfg(model_family=['gem'])[ 'endpoints'][0], names

    def test_sublow_weakest_first_others_strongest(self):
        ep, names = self._ep(['gem-a', 'gem-b', 'gem-c'])
        with unittest.mock.patch.object(serve,
                                        '_freepool_gemini_models',
                                        return_value=names):
            sub = serve._freepool_gemini_candidates('sublow', ep)
            low = serve._freepool_gemini_candidates('low', ep)
        self.assertEqual(sub, ['gem-b', 'gem-c', 'gem-a'])
        self.assertEqual(low, ['gem-a', 'gem-c', 'gem-b'])

    def test_family_filter_and_reasoning_skip(self):
        ep, names = self._ep(['gem-a', 'gem-think'])
        with unittest.mock.patch.object(serve,
                                        '_freepool_gemini_models',
                                        return_value=names):
            self.assertEqual(
                serve._freepool_gemini_candidates('low', ep), ['gem-a'])
        # no family restriction -> reasoning models are still skipped
        ep2 = _cfg()['endpoints'][0]
        with unittest.mock.patch.object(serve,
                                        '_freepool_gemini_models',
                                        return_value=['gem-think']):
            self.assertEqual(
                serve._freepool_gemini_candidates('low', ep2), [])

    def test_unscored_models_never_qualify(self):
        ep, names = self._ep(['gem-unknown', 'gem-a'])
        with unittest.mock.patch.object(serve,
                                        '_freepool_gemini_models',
                                        return_value=names):
            self.assertEqual(
                serve._freepool_gemini_candidates('low', ep), ['gem-a'])


class Caps(unittest.TestCase):
    def test_longest_key_wins(self):
        ep = {'rpd': 5, 'model_rpd': {'flash': 100, 'flash-lite': 20}}
        self.assertEqual(
            serve._freepool_model_cap(ep, 'gemini-2.5-flash-lite'), 20)
        self.assertEqual(
            serve._freepool_model_cap(ep, 'gemini-2.5-flash'), 100)
        self.assertEqual(
            serve._freepool_model_cap(ep, 'gemini-pro'),
            5)   # unlisted -> endpoint-level rpd
        self.assertEqual(
            serve._freepool_model_cap({'rpd': 0}, 'x'), 0)


class TimeHelpers(unittest.TestCase):
    def test_minute_bucket_is_stable_within_a_minute(self):
        # anchor to a minute boundary: +30s stays inside the bucket,
        # +90s rolls to the next one
        now = int(time.time()) // 60 * 60 + 1
        self.assertEqual(serve._freepool_minute_bucket(now),
                         serve._freepool_minute_bucket(now + 30))
        self.assertNotEqual(serve._freepool_minute_bucket(now),
                            serve._freepool_minute_bucket(now + 90))

    def test_next_utc_midnight_rolls(self):
        base = 1700000000.0   # some UTC afternoon
        nxt = serve._next_utc_midnight(base)
        self.assertGreater(nxt, base)
        self.assertLess(nxt - base, 86400.0 + 1)
        import datetime
        self.assertEqual(
            datetime.datetime.utcfromtimestamp(nxt).strftime('%H:%M'),
            '00:00')


if __name__ == '__main__':
    unittest.main()
