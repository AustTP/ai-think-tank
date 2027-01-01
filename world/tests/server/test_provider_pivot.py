"""Budget-aware provider pivot tests (operator, 2026-11-14; revised
2026-12-28, generalized 2026-12-29): paid tier calls pivot to the FIRST
leg in _PIVOT_LEGS preference order that has budget (readable balance
above zero, no local cap tripped) and carries the model in its synced
catalog -- the code names no vendor; straitly is exercised as the sample
leg because it is the preference order's head. Sublow never spends; the
JEV decisions lane is exempt. Everything network, .env, and DB shaped is
patched or redirected into a temp dir.

Run:
  cd /Users/poole86/ai-village-template/world
  python3 -m pytest tests/server/test_provider_pivot.py -q
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import serve


_MODULE_TMP_DIR = None
_MODULE_PATCHER = None


def setUpModule():
    global _MODULE_TMP_DIR, _MODULE_PATCHER
    _MODULE_TMP_DIR = tempfile.mkdtemp(prefix='think-tank-pivot-')
    _MODULE_PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_MODULE_TMP_DIR, 'test.db'),
        THINK_TANK_DIR=_MODULE_TMP_DIR,
        AGENTS_DIR=os.path.join(_MODULE_TMP_DIR, 'agents'),
        LIBRARY_DIR=os.path.join(_MODULE_TMP_DIR, 'library'),
        PASSPORT_PATH=os.path.join(_MODULE_TMP_DIR, 'library', '.passport.json'),
        _load_env=lambda key=None: {
            'OPENROUTER_API_KEY': 'test-or-key',
            'STRAITLY_API_KEY': 'test-straitly-key',
            'CHEAPER_INFERENCE_API_KEY': 'test-cheaper-key',
        },
        # The dial sites use the module constant resolved at import time (it
        # holds the operator's real key when serve imports with the real
        # .env); the tests must never see it in a captured request.
        OPENROUTER_API_KEY='test-or-key',
    )
    _MODULE_PATCHER.start()
    serve.init_db()


def tearDownModule():
    _MODULE_PATCHER.stop()
    shutil.rmtree(_MODULE_TMP_DIR, ignore_errors=True)


def _set_tier(band, slug, price=0.1):
    with serve._db() as conn:
        conn.execute(
            'INSERT OR REPLACE INTO model_tiers (band, slug, name, '
            'price_per_m, chosen_at, provider) VALUES (?, ?, ?, ?, ?, ?)',
            (band, slug, slug, price, 0.0, 'openrouter'))


def _clear_tier(band):
    with serve._db() as conn:
        conn.execute('DELETE FROM model_tiers WHERE band = ?', (band,))


class LegBudgetTests(unittest.TestCase):
    def setUp(self):
        serve._PROVIDER_BUDGET_CACHE.update({
            'openrouter': {'at': 9e9, 'remaining': None},
            'straitly': {'at': 9e9, 'remaining': None}})

    def test_gate_blocks_when_leg_balance_is_spent(self):
        # Operator policy 2026-12-28 on generic legs (2026-12-29): the dial
        # gate is the leg's OWN budget. A readable balance at or below zero
        # blocks the pivot; a positive one lets it through. The old
        # OpenRouter-floor gate is gone, and the credits pause latch is
        # enforced separately by _credits_pause_blocks in the dial path (it
        # self-heals on a positive live balance).
        with unittest.mock.patch.object(serve, '_provider_cap_exceeded',
                                        return_value=False), \
                unittest.mock.patch.object(serve, '_model_pool_cap_exceeded',
                                           return_value=False), \
                unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                           return_value=0.0):
            self.assertFalse(serve._leg_has_budget('straitly'))
        with unittest.mock.patch.object(serve, '_provider_cap_exceeded',
                                        return_value=False), \
                unittest.mock.patch.object(serve, '_model_pool_cap_exceeded',
                                           return_value=False), \
                unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                           return_value=0.01):
            self.assertTrue(serve._leg_has_budget('straitly'))

    def test_unknown_leg_fails_open(self):
        # A leg without a credits endpoint reads as an unreadable balance:
        # the caps are the gate, never the missing probe.
        with unittest.mock.patch.object(serve, '_provider_cap_exceeded',
                                        return_value=False), \
                unittest.mock.patch.object(serve, '_model_pool_cap_exceeded',
                                           return_value=False), \
                unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                           return_value=None):
            self.assertTrue(serve._leg_has_budget('cheaperinference'))

    def test_leg_budget_respects_local_caps_and_balance(self):
        with unittest.mock.patch.object(serve, '_provider_cap_exceeded',
                                        return_value=True):
            self.assertFalse(serve._leg_has_budget('straitly'))
        with unittest.mock.patch.object(serve, '_provider_cap_exceeded',
                                        return_value=False), \
                unittest.mock.patch.object(serve, '_model_pool_cap_exceeded',
                                           return_value=True):
            self.assertFalse(serve._leg_has_budget('straitly'))
        with unittest.mock.patch.object(serve, '_provider_cap_exceeded',
                                        return_value=False), \
                unittest.mock.patch.object(serve, '_model_pool_cap_exceeded',
                                           return_value=False), \
                unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                           side_effect=lambda n: 88.0
                                           if n == 'straitly' else 2.0):
            self.assertTrue(serve._leg_has_budget('straitly'))
        # Unreadable leg balance: the caps are the gate, not the balance.
        with unittest.mock.patch.object(serve, '_provider_cap_exceeded',
                                        return_value=False), \
                unittest.mock.patch.object(serve, '_model_pool_cap_exceeded',
                                           return_value=False), \
                unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                           return_value=None):
            self.assertTrue(serve._leg_has_budget('straitly'))


class LegPickTests(unittest.TestCase):
    def _install_catalog(self, rows, leg='straitly'):
        serve._LEG_CATALOG_CACHE[leg] = {'at': 9e9, 'rows': rows}

    def tearDown(self):
        serve._LEG_CATALOG_CACHE.clear()

    def test_exact_slug_wins(self):
        self._install_catalog([('inclusionai/ling-3.1-flash', 0.18),
                               ('z-ai/glm-5.3-flash', 0.1658)])
        self.assertEqual(serve._leg_pick_for('straitly', 'inclusionai/ling-3.1-flash', 0.4),
                         'inclusionai/ling-3.1-flash')

    def test_family_match_beats_scored_fallback(self):
        # The exact slug is NOT carried; the family normalizer (publisher
        # relay + quantization/censorship suffixes are noise, size tokens
        # kept) matches the carried glm flash relay even though another
        # model would score higher on the scored fallback.
        self._install_catalog([('z-ai/glm-5.3-flash', 0.1658),
                               ('deepseek/deepseek-v4-flash', 0.1374)])
        self.assertEqual(
            serve._leg_pick_for(
                'straitly', 'dealignai/glm-5.3-flash-uncensored-fp8', 0.5),
            'z-ai/glm-5.3-flash')

    def test_scored_fallback_respects_price_ceiling(self):
        self._install_catalog([('qwen/qwen3.7-flash', 0.0828),
                               ('deepseek/deepseek-v4-flash', 0.1374),
                               ('openai/gpt-oss-120b', 0.1242)])
        scored = [('qwen/qwen3.7-flash', '{"intelligence_index": {"score": 20}}'),
                  ('deepseek/deepseek-v4-flash', '{"intelligence_index": {"score": 40}}'),
                  ('openai/gpt-oss-120b', '{"intelligence_index": {"score": 35}}')]
        with unittest.mock.patch.object(
                serve, '_db') as db:
            conn = unittest.mock.MagicMock()
            conn.execute.return_value.fetchall.return_value = scored
            db.return_value.__enter__.return_value = conn
            pick = serve._leg_pick_for('straitly', 'somevendor/unheard-of-model', 0.168)
        self.assertEqual(pick, 'deepseek/deepseek-v4-flash')

    def test_scored_fallback_ceiling_excludes_pricey_models(self):
        self._install_catalog([('qwen/qwen3.7-flash', 0.0828),
                               ('deepseek/deepseek-v4-flash', 0.1374)])
        scored = [('qwen/qwen3.7-flash', '{"intelligence_index": {"score": 20}}'),
                  ('deepseek/deepseek-v4-flash', '{"intelligence_index": {"score": 40}}')]
        with unittest.mock.patch.object(serve, '_db') as db:
            conn = unittest.mock.MagicMock()
            conn.execute.return_value.fetchall.return_value = scored
            db.return_value.__enter__.return_value = conn
            # ceiling 0.084 (tier price 0.042 x 2): the deepseek pick is
            # priced out, qwen stays.
            pick = serve._leg_pick_for('straitly', 'somevendor/unheard-of-model', 0.084)
        self.assertEqual(pick, 'qwen/qwen3.7-flash')

    def test_zero_ceiling_is_a_real_ceiling(self):
        # DEV-563 (live 2027-01-01): a 0.0 ceiling used to read as "no
        # limit" and a freepool call pivoted onto the leg's best-scored
        # model at $28.8/M. Zero means only $0-priced leg models qualify.
        self._install_catalog([('claude-fable-5.2', 28.8),
                               ('qwen/qwen3.7-flash', 0.0828)])
        scored = [('claude-fable-5.2', '{"intelligence_index": {"score": 90}}'),
                  ('qwen/qwen3.7-flash', '{"intelligence_index": {"score": 20}}')]
        with unittest.mock.patch.object(serve, '_db') as db:
            conn = unittest.mock.MagicMock()
            conn.execute.return_value.fetchall.return_value = scored
            db.return_value.__enter__.return_value = conn
            pick = serve._leg_pick_for('straitly', 'somevendor/unheard-of-model', 0.0)
        self.assertIsNone(pick)

    def test_zero_ceiling_allows_free_leg_models(self):
        self._install_catalog([('gemini-free', 0.0),
                               ('claude-fable-5.2', 28.8)])
        scored = [('gemini-free', '{"intelligence_index": {"score": 30}}'),
                  ('claude-fable-5.2', '{"intelligence_index": {"score": 90}}')]
        with unittest.mock.patch.object(serve, '_db') as db:
            conn = unittest.mock.MagicMock()
            conn.execute.return_value.fetchall.return_value = scored
            db.return_value.__enter__.return_value = conn
            pick = serve._leg_pick_for('straitly', 'somevendor/unheard-of-model', 0.0)
        self.assertEqual(pick, 'gemini-free')


class LegPivotTests(unittest.TestCase):
    def tearDown(self):
        serve._LEG_CATALOG_CACHE.clear()
        _clear_tier('low')
        _clear_tier('sublow')

    def test_pivot_builds_first_leg_spec(self):
        _set_tier('low', 'inclusionai/ling-3.1-flash', 0.18)
        serve._LEG_CATALOG_CACHE.update(
            {'straitly': {'at': 9e9,
                          'rows': [('inclusionai/ling-3.1-flash', 0.18)]}})
        with unittest.mock.patch.object(serve, '_leg_has_budget',
                                        return_value=True):
            spec = serve._leg_pivot_provider('inclusionai/ling-3.1-flash')
        self.assertIsNotNone(spec)
        self.assertEqual(spec['provider'], 'straitly')
        self.assertEqual(spec['model'], 'inclusionai/ling-3.1-flash')
        self.assertEqual(spec['base_url'],
                         'https://api.straitly.ai/v1/chat/completions')
        self.assertEqual(spec['api_key_env'], 'STRAITLY_API_KEY')
        self.assertTrue(spec['is_custom'])

    def test_no_pivot_when_head_leg_dry_and_nothing_else_carries(self):
        _set_tier('low', 'inclusionai/ling-3.1-flash', 0.18)
        serve._LEG_CATALOG_CACHE.update(
            {'straitly': {'at': 9e9,
                          'rows': [('inclusionai/ling-3.1-flash', 0.18)]}})
        with unittest.mock.patch.object(serve, '_leg_has_budget',
                                        return_value=False):
            self.assertIsNone(
                serve._leg_pivot_provider('inclusionai/ling-3.1-flash'))

    def test_pivot_falls_to_next_leg_when_head_is_dry(self):
        # Generic-legs behavior (2026-12-29): the preference order is a
        # search, not a hardcoded vendor -- a dry head leg defers to the
        # next funded leg that carries the model.
        _set_tier('low', 'inclusionai/ling-3.1-flash', 0.18)
        serve._LEG_CATALOG_CACHE.update(
            {'straitly': {'at': 9e9,
                          'rows': [('inclusionai/ling-3.1-flash', 0.18)]},
             'cheaperinference': {'at': 9e9,
                                  'rows': [('inclusionai/ling-3.1-flash',
                                            0.19)]}})
        with unittest.mock.patch.object(
                serve, '_leg_has_budget',
                side_effect=lambda n: n != 'straitly'):
            spec = serve._leg_pivot_provider('inclusionai/ling-3.1-flash')
        self.assertIsNotNone(spec)
        self.assertEqual(spec['provider'], 'cheaperinference')
        self.assertEqual(spec['base_url'],
                         'https://api.cheaperinference.com/v1/chat/completions')
        self.assertEqual(spec['api_key_env'], 'CHEAPER_INFERENCE_API_KEY')

    def test_sublow_never_pivots(self):
        _set_tier('sublow', 'inclusionai/ling-3.0-flash', 0.084)
        serve._LEG_CATALOG_CACHE.update(
            {'straitly': {'at': 9e9,
                          'rows': [('inclusionai/ling-3.0-flash', 0.084)]}})
        with unittest.mock.patch.object(serve, '_leg_has_budget',
                                        return_value=True):
            self.assertIsNone(
                serve._leg_pivot_provider('inclusionai/ling-3.0-flash'))

    def test_freepool_slug_never_pivots(self):
        # DEV-563 (live 2027-01-01): freepool slugs carry no model_tiers
        # row, so band stayed None and the pivot sent 12 free-pool calls to
        # the funded leg's priciest model overnight. A freepool pick never
        # spends, tier row or not.
        serve._LEG_CATALOG_CACHE.update(
            {'straitly': {'at': 9e9,
                          'rows': [('claude-fable-5.2', 28.8)]}})
        with unittest.mock.patch.object(serve, '_leg_has_budget',
                                        return_value=True):
            self.assertIsNone(
                serve._leg_pivot_provider('@freepool:low:gemini-free'))

    def test_no_pivot_without_a_carried_model(self):
        _set_tier('high', 'z-ai/glm-5.3', 3.684)
        serve._LEG_CATALOG_CACHE.update(
            {'straitly': {'at': 9e9, 'rows': []}})
        with unittest.mock.patch.object(serve, '_leg_has_budget',
                                        return_value=True):
            self.assertIsNone(serve._leg_pivot_provider('z-ai/glm-5.3'))


class CallSitePivotTests(unittest.TestCase):
    def setUp(self):
        serve._PROVIDER_BUDGET_CACHE.update({
            'openrouter': {'at': 9e9, 'remaining': 2.27},
            'straitly': {'at': 9e9, 'remaining': 88.0}})
        _set_tier('low', 'inclusionai/ling-3.1-flash', 0.18)
        serve._LEG_CATALOG_CACHE.update(
            {'straitly': {'at': 9e9,
                          'rows': [('inclusionai/ling-3.1-flash', 0.18)]}})

    def tearDown(self):
        serve._LEG_CATALOG_CACHE.clear()
        _clear_tier('low')

    def _fake_post(self, capture, status=200):
        # _urlopen_with_resilience returns the raw response bytes; the POST
        # site wraps them in json.loads directly.
        def fake(req, timeout=30, **kwargs):
            capture['url'] = req.full_url
            capture['body'] = json.loads(req.data.decode('utf-8'))
            capture['auth'] = (req.headers.get('Authorization') or '')
            return json.dumps({
                'choices': [{'message': {'content': 'ok'}}],
                'usage': {'total_tokens': 1}}).encode('utf-8')
        return fake

    def test_call_pivots_to_funded_leg(self):
        capture = {}
        with unittest.mock.patch.object(serve, '_urlopen_with_resilience',
                                        side_effect=self._fake_post(capture)), \
                unittest.mock.patch.object(
                    serve, '_provider_remaining_usd',
                    side_effect=lambda n: 0.0 if n == 'openrouter' else 88.0):
            result = serve._call_openrouter_once_sync(
                'inclusionai/ling-3.1-flash',
                [{'role': 'user', 'content': 'hi'}], 10)
        self.assertEqual(capture['url'],
                         'https://api.straitly.ai/v1/chat/completions')
        self.assertEqual(capture['body']['model'],
                         'inclusionai/ling-3.1-flash')
        self.assertIn('test-straitly-key', capture['auth'])
        self.assertEqual(result['choices'][0]['message']['content'], 'ok')

    def test_call_falls_to_next_leg_when_head_is_dry(self):
        # Generic legs at the call site: a dry head leg must not kill the
        # pivot -- the next funded leg carries the call.
        serve._PROVIDER_BUDGET_CACHE.update({
            'straitly': {'at': 9e9, 'remaining': 0.0},
            'cheaperinference': {'at': 9e9, 'remaining': 88.0}})
        serve._LEG_CATALOG_CACHE.update(
            {'cheaperinference': {'at': 9e9,
                                  'rows': [('inclusionai/ling-3.1-flash',
                                            0.19)]}})
        capture = {}
        with unittest.mock.patch.object(
                serve, '_provider_remaining_usd',
                side_effect=lambda n: 0.0 if n == 'straitly' else 88.0), \
                unittest.mock.patch.object(serve, '_urlopen_with_resilience',
                                           side_effect=self._fake_post(capture)):
            result = serve._call_openrouter_once_sync(
                'inclusionai/ling-3.1-flash',
                [{'role': 'user', 'content': 'hi'}], 10)
        self.assertEqual(
            capture['url'],
            'https://api.cheaperinference.com/v1/chat/completions')
        self.assertIn('test-cheaper-key', capture['auth'])
        self.assertEqual(result['choices'][0]['message']['content'], 'ok')

    def test_call_keeps_openrouter_when_pivot_disallowed(self):
        capture = {}
        with unittest.mock.patch.object(serve, '_urlopen_with_resilience',
                                        side_effect=self._fake_post(capture)):
            serve._call_openrouter_once_sync(
                'inclusionai/ling-3.1-flash',
                [{'role': 'user', 'content': 'hi'}], 10,
                allow_provider_pivot=False)
        self.assertIn('openrouter.ai', capture['url'])
        self.assertIn('test-or-key', capture['auth'])

    def test_call_degrades_to_free_pool_when_no_pivot_model(self):
        # No pivot leg carries the slug: the pre-existing free-pool
        # degrade (paused account, no free route on the paid leg) still
        # gets its turn instead of the pivot.
        serve._LEG_CATALOG_CACHE.update({'straitly': {'at': 9e9, 'rows': []}})
        capture = {}
        with unittest.mock.patch.object(serve, '_urlopen_with_resilience',
                                        side_effect=self._fake_post(capture)), \
                unittest.mock.patch.object(
                    serve, 'credits_pause_active', return_value=True), \
                unittest.mock.patch.object(
                    serve, '_freepool_route_for_band',
                    return_value='@freepool:low:gemini-free') as pool, \
                unittest.mock.patch.object(
                    serve, '_freepool_provider_for',
                    return_value={'free': True, 'is_custom': True,
                                  'provider': 'gemini',
                                  'model': 'gemini/gemini-2.0-flash:free',
                                  'base_url': 'https://gemini.example/v1',
                                  'api_key_env': 'GEMINI_API_KEY',
                                  'price_per_m': 0, 'send_reasoning': False}):
            serve._call_openrouter_once_sync(
                'inclusionai/ling-3.1-flash',
                [{'role': 'user', 'content': 'hi'}], 10)
        self.assertIn('gemini.example', capture['url'])
        pool.assert_called()


class SublowFreeOnlyTests(unittest.TestCase):
    def tearDown(self):
        _clear_tier('sublow')

    def test_sublow_returns_none_without_free_route(self):
        # Operator directive 2026-11-14: sublow never spends. With no free
        # pool route the band fails closed instead of riding the paid leg.
        _set_tier('sublow', 'inclusionai/ling-3.0-flash', 0.084)
        with unittest.mock.patch.object(serve, '_freepool_route_for_band',
                                        return_value=None):
            self.assertIsNone(serve._sublow_tier_slug())

    def test_sublow_returns_free_route_when_pool_serves(self):
        with unittest.mock.patch.object(serve, '_freepool_route_for_band',
                                        return_value='@freepool:sublow:or-free'):
            self.assertEqual(serve._sublow_tier_slug(),
                             '@freepool:sublow:or-free')


class BalanceAwarePickTests(unittest.TestCase):
    """The pick layer reads live prepaid balances (operator, 2026-11-28):
    a provider at/below the pivot floor must not win the registry-order
    provider pick or donate listings to the union catalog -- the exact
    2026-11-17 morning state was tiers naming openrouter all day while the
    account sat at $0 and every band call remapped to straitly at dial
    time. An unreadable balance never blocks (fail-open), and the monthly
    spend cap stays the disaster brake."""

    def setUp(self):
        serve._PROVIDER_BALANCE_STATE.clear()

    def tearDown(self):
        serve._PROVIDER_BALANCE_STATE.clear()

    def test_exhausted_follows_readable_balance(self):
        with unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                        return_value=0.0):
            self.assertTrue(serve._provider_balance_exhausted('openrouter'))
        with unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                        return_value=5.01):
            self.assertFalse(serve._provider_balance_exhausted('straitly'))
        # Unreadable balance and unknown provider: never blocked.
        with unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                        return_value=None):
            self.assertFalse(serve._provider_balance_exhausted('openrouter'))
            self.assertFalse(serve._provider_balance_exhausted('nous'))

    def test_pick_provider_skips_drained_provider(self):
        # conftest trims the registry to openrouter by default; both
        # providers must be dialing for the skip to be observable.
        registry = {'openrouter': 'a', 'cheaperinference': 'b'}
        models = [{'id': 'x', 'pricing': {'prompt': '1e-7', 'completion': '1e-7'}}]
        per = {'openrouter': models, 'cheaperinference': list(models)}
        with unittest.mock.patch.object(serve, 'PROVIDER_CATALOGS', registry), \
                unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                           side_effect=lambda n: 0.0
                                           if n == 'openrouter' else 100.0):
            self.assertEqual(serve._pick_provider(per), 'cheaperinference')
        # Fail-open: when EVERY provider is drained the registry-first one
        # still wins so the bands keep picks (the transports gate per call).
        with unittest.mock.patch.object(serve, 'PROVIDER_CATALOGS', registry), \
                unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                           return_value=0.0):
            self.assertEqual(serve._pick_provider(per), 'openrouter')

    def test_cap_beats_balance_and_skips_first(self):
        # A capped provider is skipped before the balance check is even
        # consulted: the disaster brake outranks the balance read.
        registry = {'openrouter': 'a', 'cheaperinference': 'b'}
        models = [{'id': 'x', 'pricing': {'prompt': '1e-7', 'completion': '1e-7'}}]
        per = {'openrouter': models, 'cheaperinference': list(models)}
        with unittest.mock.patch.object(serve, 'PROVIDER_CATALOGS', registry), \
                unittest.mock.patch.object(serve, '_provider_cap_exceeded',
                                           side_effect=lambda n: n == 'openrouter'), \
                unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                           side_effect=lambda n: 100.0):
            self.assertEqual(serve._pick_provider(per), 'cheaperinference')

    def test_union_catalog_skips_drained_listings(self):
        or_models = [{'id': 'x', 'name': 'x',
                      'pricing': {'prompt': '5e-8', 'completion': '5e-8'},
                      'architecture': {'input_modalities': ['text'],
                                       'output_modalities': ['text']}}]
        ci_models = [dict(or_models[0])]
        ci_models[0] = dict(ci_models[0])
        ci_models[0]['pricing'] = {'prompt': '1e-7', 'completion': '1e-7'}
        per = {'openrouter': or_models, 'cheaperinference': ci_models}
        with unittest.mock.patch.object(serve, 'PROVIDER_CATALOGS',
                                        {'openrouter': 'a',
                                         'cheaperinference': 'b'}), \
                unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                           side_effect=lambda n: 0.0
                                           if n == 'openrouter' else 100.0):
            out = serve._union_dialing_catalog(per)
        # OpenRouter's cheaper listing is unusable ($0 account): the union
        # stamps the model with the provider that can actually pay.
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]['id'], 'x')
        self.assertEqual(out[0]['provider'], 'cheaperinference')
        self.assertEqual(out[0]['_dial_provider'], 'cheaperinference')

    def test_union_catalog_fail_open_when_all_drained(self):
        models = [{'id': 'x', 'name': 'x',
                   'pricing': {'prompt': '5e-8', 'completion': '5e-8'},
                   'architecture': {'input_modalities': ['text'],
                                    'output_modalities': ['text']}}]
        per = {'openrouter': [dict(models[0])],
               'cheaperinference': [dict(models[0])]}
        with unittest.mock.patch.object(serve, 'PROVIDER_CATALOGS',
                                        {'openrouter': 'a',
                                         'cheaperinference': 'b'}), \
                unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                           return_value=0.0):
            out = serve._union_dialing_catalog(per)
        self.assertEqual([m['provider'] for m in out], ['openrouter'])

    def test_balance_transition_seeds_then_fires(self):
        with unittest.mock.patch.object(serve, 'PROVIDER_CATALOGS',
                                        {'openrouter': 'a'}), \
                unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                           return_value=0.0):
            # First poll only seeds: a boot into an already-drained account
            # must not fire a spurious re-pick.
            self.assertEqual(serve._provider_balance_transitions_sync(), [])
            # Crossing back above the floor is a flip, either direction.
            with unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                            return_value=100.0):
                self.assertEqual(
                    serve._provider_balance_transitions_sync(),
                    [('openrouter', False)])
        # An unreadable balance contributes nothing and cannot fabricate a
        # crossing.
        with unittest.mock.patch.object(serve, 'PROVIDER_CATALOGS',
                                        {'openrouter': 'a'}), \
                unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                           return_value=None):
            self.assertEqual(serve._provider_balance_transitions_sync(), [])


class CreditsPivotWhenFreeGoneTests(unittest.TestCase):
    """Operator directive (2026-12-24): when the free-pool degrade finds
    no route and the call's own provider is credits-dry, pivot to the
    first funded leg that carries the model instead of parking the call.
    The leg that just proved dry is excluded from the search."""

    def test_pivots_to_funded_leg(self):
        spec = {'model': 'gemini-4-carbon', 'provider': 'straitly'}
        with unittest.mock.patch.object(
                serve, '_leg_pivot_provider', return_value=spec):
            result = serve._credits_pivot_when_free_gone(
                'hy4-flash', 'explabs')
        self.assertEqual(result, ('gemini-4-carbon', spec, True))

    def test_excludes_the_paused_leg(self):
        # The paused leg must not come back as the pivot target even when
        # funded and carrying: it just proved dry upstream.
        _set_tier('low', 'inclusionai/ling-3.1-flash', 0.18)
        serve._LEG_CATALOG_CACHE.update(
            {'straitly': {'at': 9e9,
                          'rows': [('inclusionai/ling-3.1-flash', 0.18)]}})
        serve._PROVIDER_BUDGET_CACHE.update(
            {'straitly': {'at': 9e9, 'remaining': 88.0}})
        try:
            self.assertIsNone(serve._credits_pivot_when_free_gone(
                'inclusionai/ling-3.1-flash', 'straitly'))
            result = serve._credits_pivot_when_free_gone(
                'inclusionai/ling-3.1-flash', 'explabs')
        finally:
            _clear_tier('low')
        self.assertEqual(result[0], 'inclusionai/ling-3.1-flash')
        self.assertEqual(result[2], True)

    def test_no_pivot_when_no_leg_is_funded(self):
        with unittest.mock.patch.object(
                serve, '_leg_pivot_provider', return_value=None):
            self.assertIsNone(
                serve._credits_pivot_when_free_gone('hy4-flash', 'explabs'))

    def test_sublow_never_pivots(self):
        with unittest.mock.patch.object(
                serve, '_leg_pivot_provider', return_value=None):
            self.assertIsNone(
                serve._credits_pivot_when_free_gone('ling-3.0-flash',
                                                    'explabs'))
