"""Free-provider pool tests: config validation, quota-aware picking, the
team/global policy switches, and the call-layer fallback behavior. Everything
that would touch the network, the real operator config, or the real
think_tank.db is patched or redirected into a temp dir.

Run:
  cd /Users/poole86/ai-village-template/world
  python3 -m unittest tests.server.test_serve_free_pool -v
"""
import io
import json
import calendar
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
import unittest.mock
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import serve


_MODULE_TMP_DIR = None
_MODULE_PATCHER = None


def setUpModule():
    global _MODULE_TMP_DIR, _MODULE_PATCHER
    _MODULE_TMP_DIR = tempfile.mkdtemp(prefix='think-tank-free-pool-')
    _MODULE_PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_MODULE_TMP_DIR, 'test.db'),
        THINK_TANK_DIR=_MODULE_TMP_DIR,
        AGENTS_DIR=os.path.join(_MODULE_TMP_DIR, 'agents'),
        LIBRARY_DIR=os.path.join(_MODULE_TMP_DIR, 'library'),
        PASSPORT_PATH=os.path.join(_MODULE_TMP_DIR, 'library', '.passport.json'),
        # This suite exercises the pool on purpose: keep its hermeticity gate
        # satisfied while every other path stays patched to the temp dir.
        _FREE_POOL_PROJECT_ROOT=_MODULE_TMP_DIR,
        # Vendor-key tests must not inherit the operator's real .env keys
        # (previously they passed only on machines whose .env had them).
        _load_env=lambda key=None: {
            'GEMINI_API_KEY': 'test-gemini-key',
            'GROQ_API_KEY': 'test-groq-key',
        },
    )
    _MODULE_PATCHER.start()
    serve.init_db()


def tearDownModule():
    _MODULE_PATCHER.stop()
    shutil.rmtree(_MODULE_TMP_DIR, ignore_errors=True)


CFG_GEMINI = 'https://gemini.example/v1beta/openai/chat/completions'
CFG_GROQ = 'https://groq.example/openai/v1/chat/completions'

_POOL_CONFIG = {
    'enabled': True,
    'bands': ['low'],
    'mode': 'free-first',
    'endpoints': [
        {'name': 'gemini-x', 'service': 'gemini', 'base_url': CFG_GEMINI,
         'model': 'gemini-x-model', 'api_key_env': 'GEMINI_API_KEY',
         'price_per_m': 0, 'rpm': 2, 'rpd': 5, 'tpm': 100000},
        {'name': 'groq-x', 'service': 'groq', 'base_url': CFG_GROQ,
         'model': 'groq-x-model', 'api_key_env': 'GROQ_API_KEY',
         'price_per_m': 0, 'pool_key': 'groq', 'rpm': 3, 'rpd': 4, 'tpm': 0},
        {'name': 'openrouter-free', 'service': 'openrouter',
         'openrouter_free': True, 'price_per_m': 0, 'rpm': 0, 'rpd': 0, 'tpm': 0},
    ],
}


def _write_pool_config(cfg):
    path = os.path.join(_MODULE_TMP_DIR, 'model_providers.json')
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump({'default': None, 'tiers': {}, 'free_pool': cfg}, fh)
    patcher = unittest.mock.patch.object(serve, '_FREE_POOL_PROVIDERS_PATH', path)
    patcher.start()
    serve._reload_free_pool_config()
    return patcher


def _reset_pool_state():
    with serve._free_pool_lock:
        serve._free_pool_state['rpm'].clear()
        serve._free_pool_state['rpd'].clear()
        serve._free_pool_state['tpm'].clear()
        serve._free_pool_state['cooldown'].clear()
        serve._free_pool_state['or_free_banned'].clear()
        serve._free_pool_state['or_free_chosen'] = None
        serve._free_pool_state['gem_models'].clear()
    # Model circuit state is module-global and survives between tests; the
    # breaker tests open circuits ON PURPOSE, so every suite must start with
    # closed circuits or leaked OPEN state poisons the next test's picks.
    with serve._model_circuit_lock:
        serve._model_circuit_state.clear()
    # API-key breaker state is module-global too; credential tests OPEN the
    # gemini key on purpose and that leak skips the pinned gemini endpoints
    # here, so every suite must start with closed key breakers as well.
    with serve._api_key_health_lock:
        serve._api_key_health.clear()
    # Pinned-model freshness (init 2026-12-14, midnight scan 2026-12-21) is
    # module-global as well: a reconcile test that marks an endpoint STALE
    # would silently skip it for every later picker assertion.
    with serve._freepool_health_lock:
        serve._freepool_health_state['endpoints'] = {}
        serve._freepool_health_state['loaded'] = True
    serve._FREE_POOL_ACTOR_TEAM.set(None)
    serve._invalidate_free_pool_policy_cache()


def _seed_db():
    import sqlite3
    with sqlite3.connect(serve.DB_PATH) as conn:
        now = time.time()
        conn.execute("INSERT OR REPLACE INTO model_tiers (band, slug, name, price_per_m, chosen_at) "
                     "VALUES ('low', 'paid/low-model', 'Paid Low', 0.3, ?)", (now,))
        conn.execute("INSERT OR REPLACE INTO model_catalog (model_id, name, prompt_price, "
                     "completion_price, price_per_m, image_capable, scores, first_seen, last_seen) "
                     "VALUES ('goodmodel:free', 'Good Free', 0, 0, 0, 0, NULL, ?, ?)", (now, now))
        conn.execute("INSERT OR REPLACE INTO model_benchmark_scores (model_id, benchmark, score, "
                     "evaluator, checked_at) VALUES ('goodmodel:free', 'intelligence_index', 20, "
                     "'artificial_analysis', ?)", (now,))


class FreePoolConfigTests(unittest.TestCase):
    def setUp(self):
        _reset_pool_state()

    def test_valid_config_parses(self):
        _write_pool_config(_POOL_CONFIG)
        cfg = serve._load_free_pool_config()
        self.assertEqual(cfg['mode'], 'free-first')
        self.assertEqual([e['name'] for e in cfg['endpoints']],
                         ['gemini-x', 'groq-x', 'openrouter-free'])
        self.assertEqual(cfg['endpoints'][1]['pool_key'], 'groq')
        self.assertEqual(cfg['endpoints'][2]['service'], 'openrouter')

    def test_disabled_or_missing_returns_none(self):
        _write_pool_config({**_POOL_CONFIG, 'enabled': False})
        self.assertIsNone(serve._load_free_pool_config())
        _write_pool_config(None)
        self.assertIsNone(serve._load_free_pool_config())

    def test_bad_mode_rejected(self):
        _write_pool_config({**_POOL_CONFIG, 'mode': 'whenever'})
        self.assertIsNone(serve._load_free_pool_config())

    def test_bad_name_and_url_dropped(self):
        cfg = {**_POOL_CONFIG, 'endpoints': _POOL_CONFIG['endpoints'] + [
            {'name': 'bad name', 'base_url': CFG_GEMINI, 'model': 'm'},
            {'name': 'badurl', 'base_url': 'ftp://x', 'model': 'm'},
            {'name': 'noslug', 'service': 'gemini'},
        ]}
        _write_pool_config(cfg)
        names = [e['name'] for e in serve._load_free_pool_config()['endpoints']]
        self.assertNotIn('bad name', names)
        self.assertNotIn('badurl', names)
        self.assertNotIn('noslug', names)


class FreePoolPickerTests(unittest.TestCase):
    def setUp(self):
        _reset_pool_state()
        _write_pool_config(_POOL_CONFIG)
        # Config-independent OR-free readiness: picker tests stub the catalog
        # pick so 'openrouter-free' behaves like any other endpoint; the real
        # catalog pick has its own test in FreePoolProviderTests.
        or_free = unittest.mock.patch.object(serve, '_freepool_openrouter_free_model',
                                             return_value='goodmodel:free')
        or_free.start()
        self.addCleanup(or_free.stop)

    def test_order_and_key_requirement(self):
        with unittest.mock.patch.object(serve, '_load_env', return_value={}):
            self.assertEqual(serve._freepool_route_for_band('low'),
                             '@freepool:low:openrouter-free')
        with unittest.mock.patch.object(serve, '_load_env',
                                        return_value={'GEMINI_API_KEY': 'k',
                                                      'GROQ_API_KEY': 'g'}):
            self.assertEqual(serve._freepool_route_for_band('low'),
                             '@freepool:low:gemini-x')

    def test_allowed_kinds_scope_gates_the_picker(self):
        """2026-10-30: the operator's second Gemini key is scoped to the ask
        lane only. An endpoint with allowed_kinds serves ONLY those kinds;
        the ambient default kind is 'work', so scoped endpoints are invisible
        to any path that never opted in."""
        scoped = {**_POOL_CONFIG, 'endpoints': [
            {**_POOL_CONFIG['endpoints'][0], 'allowed_kinds': ['ask']},
            _POOL_CONFIG['endpoints'][1],
        ]}
        _write_pool_config(scoped)
        with unittest.mock.patch.object(
                serve, '_load_env',
                return_value={'GEMINI_API_KEY': 'k', 'GROQ_API_KEY': 'g'}):
            # ambient default (no kind set) = 'work' -> scoped endpoint skipped
            self.assertEqual(serve._freepool_route_for_band('low'),
                             '@freepool:low:groq-x')
            # explicitly work -> still skipped
            serve._set_free_pool_kind('work')
            try:
                self.assertEqual(serve._freepool_route_for_band('low'),
                                 '@freepool:low:groq-x')
                # ask -> scoped endpoint becomes first in line
                serve._set_free_pool_kind('ask')
                self.assertEqual(serve._freepool_route_for_band('low'),
                                 '@freepool:low:gemini-x')
            finally:
                serve._set_free_pool_kind(None)

    def test_unscoped_endpoints_serve_every_kind(self):
        unscoped = {**_POOL_CONFIG, 'endpoints': [
            {**_POOL_CONFIG['endpoints'][0], 'allowed_kinds': []},
        ]}
        _write_pool_config(unscoped)
        with unittest.mock.patch.object(serve, '_load_env',
                                        return_value={'GEMINI_API_KEY': 'k'}):
            for kind in (None, 'work', 'ask', 'future-kind'):
                serve._set_free_pool_kind(kind)
                try:
                    self.assertEqual(serve._freepool_route_for_band('low'),
                                     '@freepool:low:gemini-x')
                finally:
                    serve._set_free_pool_kind(None)

    def test_rpm_exhaustion_moves_to_next(self):
        with serve._free_pool_lock:
            serve._free_pool_state['rpm']['gemini-x'] = {
                'minute': serve._freepool_minute_bucket(),
                'stamps': [time.time()] * 2}
        self.assertEqual(serve._freepool_route_for_band('low'),
                         '@freepool:low:groq-x')

    def test_least_utilized_endpoint_wins(self):
        # Operations-research pass (2026-11-21): the picker no longer serves
        # the first READY endpoint in declaration order; it serves the LEAST
        # utilized one. With gemini-x half-through its rpm window and groq-x
        # untouched, the pick must move to groq-x even though gemini-x is
        # still ready.
        with serve._free_pool_lock:
            serve._free_pool_state['rpm']['gemini-x'] = {
                'minute': serve._freepool_minute_bucket(),
                'stamps': [time.time()] * 1}  # 1 of rpm=2 used
        self.assertEqual(serve._freepool_route_for_band('low'),
                         '@freepool:low:groq-x')
        # Reversed: groq-x fully spent, gemini-x idle -> gemini-x wins
        # despite being second in declaration order.
        _reset_pool_state()
        with serve._free_pool_lock:
            serve._free_pool_state['rpm']['groq-x'] = {
                'minute': serve._freepool_minute_bucket(),
                'stamps': [time.time()] * 3}  # 3 of rpm=3 used
        self.assertEqual(serve._freepool_route_for_band('low'),
                         '@freepool:low:gemini-x')

    def test_idle_tie_breaks_by_declaration_order(self):
        # Two untouched endpoints: utilization ties at 0.0, the stable
        # min() comparison keeps the first-declared endpoint.
        self.assertEqual(serve._freepool_route_for_band('low'),
                         '@freepool:low:gemini-x')

    def test_rpd_pacing_deprioritizes_ahead_of_schedule(self):
        # Budget pacing: an endpoint that spent more of its daily allowance
        # than the elapsed UTC-day fraction justifies takes the +0.25
        # penalty and loses the pick to a sibling on pace. The clock is
        # frozen at 02:00 UTC so the pace target is 2.5/5 for gemini-x and
        # 0.2/4 for groq-x: gemini-x (5/5, spent) and groq-x (2/4, ahead of
        # pace) BOTH take the penalty, leaving openrouter-free (640/1000,
        # 6.4x ahead of the 100-call pace but far enough under its ceiling
        # that 0.64 + 0.25 stays the winner) -- no, the point is groq-x must
        # LOSE to the sibling with the smaller ratio. With all three ahead
        # of pace at 02:00 UTC, groq-x loses on the ratio ordering alone:
        # openrouter 0.64 < groq 0.5+0.25=0.75 < gemini 1.0+0.25. Assert the
        # pick lands on the least-penalized endpoint, openrouter-free.
        frozen = calendar.timegm((2026, 11, 21, 2, 0, 0)) + 0.5
        with serve._free_pool_lock:
            serve._free_pool_state['rpd']['gemini-x'] = {
                'date': serve._utc_today(), 'count': 5}  # cap 5, ratio 1.0
            serve._free_pool_state['rpd']['groq-x'] = {
                'date': serve._utc_today(), 'count': 2}  # cap 4, ratio 0.5
            serve._free_pool_state['rpd']['openrouter-free'] = {
                'date': serve._utc_today(), 'count': 640}  # cap 1000, ratio 0.64
        with unittest.mock.patch.object(serve.time, 'time', return_value=frozen):
            self.assertEqual(serve._freepool_route_for_band('low'),
                             '@freepool:low:openrouter-free')

    def test_rpd_exhaustion_skips_endpoint_for_the_day(self):
        with serve._free_pool_lock:
            serve._free_pool_state['rpd']['gemini-x'] = {
                'date': serve._utc_today(), 'count': 5}
            serve._free_pool_state['rpd']['groq-x'] = {
                'date': serve._utc_today(), 'count': 4}
        self.assertEqual(serve._freepool_route_for_band('low'),
                         '@freepool:low:openrouter-free')

    def test_tpm_exhaustion_skips_pool(self):
        with serve._free_pool_lock:
            serve._free_pool_state['tpm']['gemini-x'] = {
                'minute': serve._freepool_minute_bucket(), 'tokens': 100000}
        self.assertEqual(serve._freepool_route_for_band('low'),
                         '@freepool:low:groq-x')

    def test_cooldown_skips_endpoint(self):
        with serve._free_pool_lock:
            serve._free_pool_state['cooldown']['gemini-x'] = time.time() + 120
        self.assertEqual(serve._freepool_route_for_band('low'),
                         '@freepool:low:groq-x')

    def test_all_exhausted_returns_none(self):
        with unittest.mock.patch.object(serve, '_load_env', return_value={}):
            with unittest.mock.patch.object(serve, '_freepool_openrouter_free_model',
                                            return_value=None):
                self.assertIsNone(serve._freepool_route_for_band('low'))
    def test_band_not_in_pool_returns_none(self):
        self.assertIsNone(serve._freepool_route_for_band('high'))

    def test_budget_only_mode_waits_for_pause(self):
        _write_pool_config({**_POOL_CONFIG, 'mode': 'budget-only'})
        self.assertIsNone(serve._freepool_route_for_band('low'))
        with unittest.mock.patch.object(serve, 'credits_pause_active',
                                        return_value=True):
            self.assertEqual(serve._freepool_route_for_band('low'),
                             '@freepool:low:gemini-x')

    def test_paid_first_mode_pays_but_force_assists(self):
        _write_pool_config({**_POOL_CONFIG, 'mode': 'paid-first'})
        self.assertIsNone(serve._freepool_route_for_band('low'))
        self.assertEqual(serve._freepool_route_for_band('low', force=True),
                         '@freepool:low:gemini-x')

    def test_free_first_overflow_to_paid_when_pool_used_up(self):
        # Standing policy (2026-11-07): the village ALWAYS observes the free
        # providers' rate limits, paid credits or not. In free-first mode a
        # fully quota-exhausted pool (every endpoint's RPD spent) yields no
        # route, and the caller's normal paid pick takes the overflow -- the
        # operator's paid credits serve exactly when the free minute/day
        # windows are used up, never instead of them. Wait for the caller-side
        # contract: credits_pause_active() False here, so only quota state
        # decides.
        _write_pool_config(_POOL_CONFIG)
        with serve._free_pool_lock:
            today = serve._utc_today()
            for name in ('gemini-x', 'groq-x'):
                serve._free_pool_state['rpd'][name] = {
                    'date': today, 'count': 99}
            # openrouter-free ships no local rpd cap; model the provider's own
            # reported daily exhaustion instead.
            serve._free_pool_state['rpd']['openrouter-free'] = {
                'date': today, 'count': 99, 'exhausted': True}
        self.assertIsNone(serve._freepool_route_for_band('low'),
                          'a used-up pool must hand the call to paid, not 429')

    def test_free_pool_rpd_counters_reset_next_day(self):
        # The day boundary is the recovery path when paid is also dry: a pool
        # exhausted today must be servable again tomorrow without a restart.
        _write_pool_config(_POOL_CONFIG)
        with serve._free_pool_lock:
            serve._free_pool_state['rpd']['gemini-x'] = {
                'date': '2000-01-01', 'count': 99}
        self.assertEqual(serve._freepool_route_for_band('low'),
                         '@freepool:low:gemini-x',
                         'yesterday-s RPD exhaustion must not block today')

    def test_shipped_config_mode_is_free_first(self):
        # Guard the operator's standing decision in the shipped config: the
        # village runs free-first (free models first within their published
        # rate limits, paid credits as the overflow when the windows are
        # spent). A config drift to 'paid-first' would burn credits on every
        # call; 'budget-only' would park work while paid credits sit unused.
        import json as _json
        with open(os.path.join(os.path.dirname(serve.__file__),
                               'model_providers.json'), encoding='utf-8') as fh:
            pool = (_json.load(fh) or {}).get('free_pool') or {}
        self.assertEqual(pool.get('mode'), 'free-first')
        # Operator directive (2026-12-21, revised same day): free models are
        # band-bounded ONLY while free is being relied on (paid turned off,
        # or no funds). While paid is live with funds, NO band scope: any
        # band may use the key's daily allowance, vision included -- when
        # paid is available, vision calls ride the paid picks anyway. The
        # re-apply condition (re-add bands:['vision'] when free is being
        # relied on and the allowance becomes the strained vision resource)
        # is recorded in the config comment.
        main = [e for e in (pool.get('endpoints') or [])
                if e.get('name') == 'gemini-free'][0]
        self.assertIsNone(main.get('bands'))

    def test_openrouter_free_model_picked_from_catalog(self):
        _seed_db()
        self.assertEqual(serve._freepool_openrouter_free_model('low'),
                         'goodmodel:free')

class FreePoolPolicyTests(unittest.TestCase):
    def setUp(self):
        _reset_pool_state()
        _write_pool_config(_POOL_CONFIG)

    def _state(self, policy):
        return {'freePoolPolicy': policy}

    def test_global_switch_skips_service(self):
        with unittest.mock.patch.object(
                serve, 'get_state_from_db',
                return_value=self._state({'globalDisabled': {'gemini': True},
                                          'teams': {}})):
            self.assertEqual(serve._freepool_route_for_band('low'),
                             '@freepool:low:groq-x')

    def test_team_switch_skips_service_for_that_team_only(self):
        # An actor with no resolvable team is governed by the global switches
        # only: a team switch must not block an unattributed pick.
        with unittest.mock.patch.object(
                serve, 'get_state_from_db',
                return_value=self._state({'globalDisabled': {},
                                          'teams': {'t1': {'groq': True}}})):
            serve._set_free_pool_actor('ada')  # temp state has no roster
            self.assertIsNone(serve._FREE_POOL_ACTOR_TEAM.get())
            self.assertEqual(serve._freepool_route_for_band('low'),
                             '@freepool:low:gemini-x')
        # A stamped actor from team t1 sees the groq endpoints blocked while
        # every other service stays available.
        serve._FREE_POOL_ACTOR_TEAM.set('t1')
        with unittest.mock.patch.object(
                serve, 'get_state_from_db',
                return_value=self._state({'globalDisabled': {},
                                          'teams': {'t1': {'groq': True}}})):
            groq = serve._free_pool_cfg()['endpoints'][1]
            self.assertEqual(serve._freepool_service_blocked(groq), 'team')
            self.assertFalse(serve._freepool_ready(groq, 'low'))
            self.assertEqual(serve._freepool_route_for_band('low'),
                             '@freepool:low:gemini-x')

    def test_global_overrides_team(self):
        serve._FREE_POOL_ACTOR_TEAM.set('t1')
        with unittest.mock.patch.object(
                serve, 'get_state_from_db',
                return_value=self._state({'globalDisabled': {'groq': True},
                                          'teams': {'t1': {'groq': False}}})):
            self.assertFalse(serve._freepool_ready(
                serve._free_pool_cfg()['endpoints'][1], 'low'))

    def test_cache_invalidation_lands_write(self):
        with unittest.mock.patch.object(
                serve, 'get_state_from_db',
                return_value=self._state({'globalDisabled': {}, 'teams': {}})):
            self.assertEqual(serve._freepool_route_for_band('low'),
                             '@freepool:low:gemini-x')
            serve._invalidate_free_pool_policy_cache()
        with unittest.mock.patch.object(
                serve, 'get_state_from_db',
                return_value=self._state({'globalDisabled': {'gemini': True},
                                          'teams': {}})):
            serve._invalidate_free_pool_policy_cache()
            self.assertEqual(serve._freepool_route_for_band('low'),
                             '@freepool:low:groq-x')

    def test_ttc_recognizes_freepool_low(self):
        with unittest.mock.patch.multiple(
                serve, TTC_ENABLED=True,
                _high_tier_slug=lambda: 'paid/high-model',
                _coding_tier_slug=lambda: 'paid/coding-model',
                _reasoning_tier_slug=lambda: 'paid/reasoning-model',
                _low_tier_slug=lambda: '@freepool:low:gemini-x',
                _mid_tier_slug=lambda: 'paid/mid-model'):
            self.assertTrue(serve._ttc_should_deliberate('@freepool:low:gemini-x'))
            self.assertFalse(serve._ttc_should_deliberate('@freepool:high:gemini-x'))


class FreePoolProviderTests(unittest.TestCase):
    def setUp(self):
        _reset_pool_state()
        _write_pool_config(_POOL_CONFIG)

    def test_provider_shape(self):
        prov = serve._freepool_provider_for('@freepool:low:groq-x')
        self.assertEqual(prov['model'], 'groq-x-model')
        self.assertTrue(prov['is_custom'])
        self.assertTrue(prov['free'])
        self.assertEqual(prov['service'], 'groq')
        self.assertEqual(prov['pool_key'], 'groq')

    def test_unknown_slug_returns_none(self):
        self.assertIsNone(serve._freepool_provider_for('@freepool:low:nonexistent'))
        self.assertIsNone(serve._freepool_provider_for('@freepool:low'))
        self.assertIsNone(serve._freepool_provider_for('openai/gpt-x'))

    def test_openrouter_free_is_not_custom(self):
        _seed_db()
        prov = serve._freepool_provider_for('@freepool:low:openrouter-free')
        self.assertFalse(prov['is_custom'])
        self.assertEqual(prov['model'], 'goodmodel:free')
        self.assertTrue(prov['openrouter_free'])

    def test_slug_band_and_paid_fallback(self):
        _seed_db()
        self.assertEqual(serve._freepool_slug_band('@freepool:low:groq-x'), 'low')
        self.assertIsNone(serve._freepool_slug_band('paid/low-model'))
        self.assertEqual(serve._freepool_paid_fallback('@freepool:low:groq-x'),
                         'paid/low-model')

    def test_rejected_openrouter_free_model_is_banned(self):
        _seed_db()
        first = serve._freepool_openrouter_free_model('low')
        serve._freepool_note_rejected({'free': True, 'openrouter_free': True,
                                       'model': first})
        self.assertNotEqual(serve._freepool_openrouter_free_model('low'), first)


    def test_or_free_floor_drops_models_below_it(self):
        _seed_db()
        now = time.time()
        with serve._db() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO model_catalog (model_id, name, prompt_price, "
                "completion_price, price_per_m, image_capable, scores, first_seen, "
                "last_seen) VALUES ('weakmodel:free', 'Weak', 0, 0, 0, 0, NULL, ?, ?)",
                (now, now))
            conn.execute(
                "INSERT OR REPLACE INTO model_benchmark_scores (model_id, benchmark, "
                "score, evaluator, checked_at) VALUES ('weakmodel:free', "
                "'intelligence_index', 15, 'aa', ?)", (now,))
        # Default floor is 20: the 15-score model is skipped even though it is
        # the only other zero-price candidate.
        self.assertEqual(serve._freepool_openrouter_free_model('low'),
                         'goodmodel:free')

    def test_or_free_floor_config_override(self):
        _seed_db()
        _write_pool_config({**_POOL_CONFIG, 'or_free_min_score': 30})
        # goodmodel:free scores 20, below a raised floor: nothing qualifies.
        self.assertIsNone(serve._freepool_openrouter_free_model('low'))


class FreePoolQuotaTests(unittest.TestCase):
    def setUp(self):
        _reset_pool_state()
        _write_pool_config(_POOL_CONFIG)

    # The quota helpers observe PROVIDER specs (they carry free/name/pool_key);
    # the call layers build those from endpoints, so the tests do the same.
    _prov = {'free': True, 'name': 'gemini-x', 'service': 'gemini',
             'pool_key': 'gemini-x'}

    def test_call_fills_windows(self):
        serve._note_free_pool_call(self._prov, {'usage': {'prompt_tokens': 100,
                                                          'completion_tokens': 50}})
        with serve._free_pool_lock:
            self.assertEqual(len(serve._free_pool_state['rpm']['gemini-x']['stamps']), 1)
            self.assertEqual(serve._free_pool_state['tpm']['gemini-x']['tokens'], 150)
            self.assertEqual(serve._free_pool_state['rpd']['gemini-x']['count'], 1)

    def test_rate_limit_sets_cooldown(self):
        serve._note_free_pool_rate_limited(self._prov, 'rate limit exceeded', retry_after=90)
        with serve._free_pool_lock:
            until = serve._free_pool_state['cooldown']['gemini-x']
        self.assertGreater(until, time.time() + 60)

    def test_default_cooldown_jitter(self):
        # Operations-research pass (2026-11-21): the default 60s refill
        # cooldown jitters +/-20% (48-72s) so throttled endpoints do not all
        # wake on the same instant and burst-rethrottle together. Retry-After
        # windows (above) and daily-limit windows stay exact.
        values = []
        for _ in range(40):
            serve._note_free_pool_rate_limited(self._prov, 'rate limit exceeded')
            with serve._free_pool_lock:
                until = serve._free_pool_state['cooldown']['gemini-x']
            value = until - time.time()
            self.assertGreaterEqual(value, 47.0)
            self.assertLessEqual(value, 73.0)
            values.append(value)
        self.assertLess(min(values), 55.0)
        self.assertGreater(max(values), 65.0)

    def test_daily_limit_cools_until_utc_midnight(self):
        serve._note_free_pool_rate_limited(self._prov, 'requests per day limit reached')
        with serve._free_pool_lock:
            until = serve._free_pool_state['cooldown']['gemini-x']
        self.assertGreater(until, serve._next_utc_midnight() - 60)


_GOOD_RESULT = {'choices': [{'message': {'content': 'ok'}, 'finish_reason': 'stop'}],
                'usage': {'cost': 0.0, 'total_tokens': 10}}
_STARVED_RESULT = {'choices': [{'message': {'content': None}, 'finish_reason': 'length'}],
                   'usage': {'cost': 0.0}}


class _CallLayerBase(unittest.TestCase):
    def setUp(self):
        _reset_pool_state()
        _seed_db()
        _write_pool_config(_POOL_CONFIG)
        self.patches = [
            unittest.mock.patch.object(serve, 'credits_pause_active', return_value=False),
            unittest.mock.patch.object(serve, '_think_tank_spend_cap_exceeded', return_value=False),
            unittest.mock.patch.object(serve, '_api_key_is_broken', return_value=False),
        ]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self.patches])


class CallLayerTests(_CallLayerBase):
    def test_free_route_allowed_during_credits_pause(self):
        with unittest.mock.patch.object(serve, 'credits_pause_active',
                                        return_value=True), \
             unittest.mock.patch.object(serve, '_openrouter_chat_post',
                                        return_value=_GOOD_RESULT):
            result = serve._call_openrouter_once_sync('@freepool:low:gemini-x',
                                                      [{'role': 'user', 'content': 'hi'}],
                                                      64)
        self.assertEqual(result['choices'][0]['message']['content'], 'ok')

    def test_free_route_allowed_over_spend_cap(self):
        with unittest.mock.patch.object(serve, '_think_tank_spend_cap_exceeded',
                                        return_value=True), \
             unittest.mock.patch.object(serve, '_openrouter_chat_post',
                                        return_value=_GOOD_RESULT):
            result = serve._call_openrouter_once_sync('@freepool:low:groq-x',
                                                      [{'role': 'user', 'content': 'hi'}],
                                                      64)
        self.assertEqual(result['choices'][0]['message']['content'], 'ok')

    def test_paid_slug_still_blocked_over_spend_cap(self):
        with unittest.mock.patch.object(serve, '_think_tank_spend_cap_exceeded',
                                        return_value=True):
            with self.assertRaises(RuntimeError):
                serve._call_openrouter_once_sync('paid/low-model',
                                                 [{'role': 'user', 'content': 'hi'}], 64)

    def test_free_429_falls_through_to_paid(self):
        import urllib.error
        err = urllib.error.HTTPError('http://x', 429, 'quota', {}, None)
        called = []

        def fake_post(body, provider=None):
            called.append(body['model'])
            if body['model'].startswith('@freepool:'):
                raise err
            return _GOOD_RESULT

        with unittest.mock.patch.object(serve, '_openrouter_chat_post',
                                        side_effect=fake_post), \
             unittest.mock.patch.object(serve, 'log_action'):
            result = serve._call_openrouter_once_sync('@freepool:low:gemini-x',
                                                      [{'role': 'user', 'content': 'hi'}],
                                                      64)
        self.assertEqual(result['choices'][0]['message']['content'], 'ok')
        # The fake sees the REWRITTEN body: the free slug became the concrete
        # free model, then the fallback ran the band's paid pick.
        # The patched _openrouter_chat_post sees the RAW body. The cascade
        # tries the other free endpoints before spending money: failed
        # gemini-x -> healthy groq-x -> or-free -> the band's paid pick.
        self.assertEqual(called, ['@freepool:low:gemini-x',
                                  '@freepool:low:groq-x',
                                  '@freepool:low:openrouter-free',
                                  'paid/low-model'])

    def test_free_starvation_falls_through_to_paid(self):
        def fake_post(body, provider=None):
            if body['model'].startswith('@freepool:'):
                return dict(_STARVED_RESULT)
            return _GOOD_RESULT

        with unittest.mock.patch.object(serve, '_openrouter_chat_post',
                                        side_effect=fake_post), \
             unittest.mock.patch.object(serve, 'log_action'):
            result = serve._call_openrouter_once_sync('@freepool:low:gemini-x',
                                                      [{'role': 'user', 'content': 'hi'}],
                                                      64)
        self.assertEqual(result['choices'][0]['message']['content'], 'ok')

    def test_paid_low_failure_assists_with_free(self):
        def fake_post(body, provider=None):
            if body['model'] == 'paid/low-model':
                raise RuntimeError('paid endpoint down')
            return _GOOD_RESULT

        with unittest.mock.patch.object(serve, '_openrouter_chat_post',
                                        side_effect=fake_post), \
             unittest.mock.patch.object(serve, 'log_action'):
            result = serve._call_openrouter_once_sync('paid/low-model',
                                                      [{'role': 'user', 'content': 'hi'}],
                                                      64)
        self.assertEqual(result['choices'][0]['message']['content'], 'ok')


class PaidSwitchTests(_CallLayerBase):
    """The 'paid' policy switch: with it on, the LOW band's paid leg refuses
    unless the pool serves, and every budget band's paid leg (mid/high/
    vision/coding, operator directive 2026-12-21) either rides its OWN free
    route or fails visibly -- it never silently spends. Scoped global/team
    like the free switches, global overriding team."""

    def _policy_state(self, policy):
        return {'freePoolPolicy': policy}

    def test_global_paid_block_raises_for_low_leg_only(self):
        # With no free endpoint ready (route patched to None) the switch
        # fails visibly instead of spending. When a route IS ready the leg
        # dials the pool -- covered by the budget-band tests below.
        with unittest.mock.patch.object(
                serve, 'get_state_from_db',
                return_value=self._policy_state({'globalDisabled': {'paid': True},
                                                 'teams': {}})), \
             unittest.mock.patch.object(serve, '_freepool_route_for_band',
                                        return_value=None):
            serve._invalidate_free_pool_policy_cache()
            with self.assertRaisesRegex(RuntimeError,
                                        'paid low tier is switched off by the global'):
                serve._call_openrouter_once_sync('paid/low-model',
                                                 [{'role': 'user', 'content': 'hi'}], 64)
            # The mid band is untouched by the low-scoped switch.
            with unittest.mock.patch.object(serve, '_openrouter_chat_post',
                                            return_value=_GOOD_RESULT):
                result = serve._call_openrouter_once_sync(
                    'paid/mid-model', [{'role': 'user', 'content': 'hi'}], 64)
            self.assertEqual(result['choices'][0]['message']['content'], 'ok')
            # And the free pool itself keeps serving.
            with unittest.mock.patch.object(serve, '_openrouter_chat_post',
                                            return_value=_GOOD_RESULT):
                result = serve._call_openrouter_once_sync(
                    '@freepool:low:gemini-x', [{'role': 'user', 'content': 'hi'}], 64)
            self.assertEqual(result['choices'][0]['message']['content'], 'ok')

    def test_team_paid_block_scoped_to_actor(self):
        # No free endpoint ready: the switch's fail-visible path (the
        # with-a-route dial is covered by the budget-band tests below).
        with unittest.mock.patch.object(
                serve, 'get_state_from_db',
                return_value=self._policy_state({'globalDisabled': {},
                                                 'teams': {'t1': {'paid': True}}})), \
             unittest.mock.patch.object(serve, '_freepool_route_for_band',
                                        return_value=None):
            serve._invalidate_free_pool_policy_cache()
            serve._FREE_POOL_ACTOR_TEAM.set('t1')
            with self.assertRaisesRegex(RuntimeError, 'team policy switch'):
                serve._call_openrouter_once_sync('paid/low-model',
                                                 [{'role': 'user', 'content': 'hi'}], 64)
            # Unattributed calls (player chat, JEV quorum) are governed by the
            # global switch only.
            serve._FREE_POOL_ACTOR_TEAM.set(None)
            with unittest.mock.patch.object(serve, '_openrouter_chat_post',
                                            return_value=_GOOD_RESULT):
                result = serve._call_openrouter_once_sync(
                    'paid/low-model', [{'role': 'user', 'content': 'hi'}], 64)
            self.assertEqual(result['choices'][0]['message']['content'], 'ok')

    def test_global_overrides_team_for_paid(self):
        serve._FREE_POOL_ACTOR_TEAM.set('t1')
        with unittest.mock.patch.object(
                serve, 'get_state_from_db',
                return_value=self._policy_state({'globalDisabled': {'paid': True},
                                                 'teams': {'t1': {'paid': False}}})), \
             unittest.mock.patch.object(serve, '_freepool_route_for_band',
                                        return_value=None):
            serve._invalidate_free_pool_policy_cache()
            with self.assertRaisesRegex(RuntimeError, 'global policy switch'):
                serve._call_openrouter_once_sync('paid/low-model',
                                                 [{'role': 'user', 'content': 'hi'}], 64)

    def test_provider_pin_low_leg_is_blocked_too(self):
        with unittest.mock.patch.object(
                serve, 'get_state_from_db',
                return_value=self._policy_state({'globalDisabled': {'paid': True},
                                                 'teams': {}})), \
             unittest.mock.patch.object(serve, '_freepool_route_for_band',
                                        return_value=None), \
             unittest.mock.patch.object(serve, 'MODEL_PROVIDER_OVERRIDES',
                                        {'tiers': {'low': {'provider': 'custom',
                                                           'base_url': 'https://x.example/v1',
                                                           'model': 'pinned-low',
                                                           'api_key_env': 'X',
                                                           'price_per_m': 0.5}}}), \
             unittest.mock.patch.object(serve, '_load_env', return_value={'X': 'k'}):
            serve._invalidate_free_pool_policy_cache()
            with self.assertRaisesRegex(RuntimeError, 'paid low tier is switched off'):
                serve._call_openrouter_once_sync('@provider:low',
                                                 [{'role': 'user', 'content': 'hi'}], 64)

    def test_freepool_fallback_skips_paid_when_blocked(self):
        import urllib.error
        err = urllib.error.HTTPError('http://x', 503, 'unavailable', {}, None)
        called = []

        def fake_post(body, provider=None):
            called.append(body['model'])
            if body['model'].startswith('@freepool:'):
                raise err
            return _GOOD_RESULT

        with unittest.mock.patch.object(
                serve, 'get_state_from_db',
                return_value=self._policy_state({'globalDisabled': {'paid': True},
                                                 'teams': {}})), \
             unittest.mock.patch.object(serve, '_openrouter_chat_post',
                                        side_effect=fake_post), \
             unittest.mock.patch.object(serve, 'log_action'):
            serve._invalidate_free_pool_policy_cache()
            with self.assertRaises(urllib.error.HTTPError):
                serve._call_openrouter_once_sync('@freepool:low:gemini-x',
                                                 [{'role': 'user', 'content': 'hi'}], 64)
        self.assertNotIn('paid/low-model', called)

    # Budget bands ride the paid switch (operator directive 2026-12-21):
    # a mid/high/vision/coding paid leg either dials the band's own free
    # route or fails visibly.
    _BUDGET_CONFIG = {
        'enabled': True,
        'bands': ['low', 'mid'],
        'budget_bands': ['mid'],
        'mode': 'free-first',
        'endpoints': [
            {'name': 'groq-x', 'service': 'groq', 'base_url': CFG_GROQ,
             'model': 'groq-x-model', 'api_key_env': 'GROQ_API_KEY',
             'price_per_m': 0, 'pool_key': 'groq', 'rpm': 3, 'rpd': 4,
             'tpm': 0},
        ],
    }

    def _policy_on(self):
        return unittest.mock.patch.object(
            serve, 'get_state_from_db',
            return_value=self._policy_state({'globalDisabled': {'paid': True},
                                             'teams': {}}))

    def _seed_mid_leg(self):
        import sqlite3
        with sqlite3.connect(serve.DB_PATH) as conn:
            conn.execute("INSERT OR REPLACE INTO model_tiers "
                         "(band, slug, name, price_per_m, chosen_at) "
                         "VALUES ('mid', 'paid/mid-model', 'Paid Mid', 3.6, 0)")

    def test_paid_block_reroutes_a_budget_band_leg_to_its_own_route(self):
        _write_pool_config(self._BUDGET_CONFIG)
        self._seed_mid_leg()
        seen = []

        def fake_post(body, provider=None):
            seen.append(body['model'])
            return _GOOD_RESULT

        with self._policy_on(), \
             unittest.mock.patch.object(serve, '_freepool_route_for_band',
                                        side_effect=lambda band, force=False, ignore_budget=False:
                                        '@freepool:mid:groq-x'
                                        if band == 'mid' else None), \
             unittest.mock.patch.object(serve, '_openrouter_chat_post',
                                        side_effect=fake_post), \
             unittest.mock.patch.object(serve, 'log_action'):
            serve._invalidate_free_pool_policy_cache()
            result = serve._call_openrouter_once_sync(
                'paid/mid-model', [{'role': 'user', 'content': 'hi'}], 64)
        self.assertEqual(result['choices'][0]['message']['content'], 'ok')
        self.assertEqual(seen, ['@freepool:mid:groq-x'],
                         'the mid paid leg must dial the mid free route')

    def test_paid_block_fails_visibly_when_the_band_route_is_dead(self):
        _write_pool_config(self._BUDGET_CONFIG)
        self._seed_mid_leg()
        with self._policy_on(), \
             unittest.mock.patch.object(serve, '_freepool_route_for_band',
                                        return_value=None), \
             unittest.mock.patch.object(serve, 'log_action'):
            serve._invalidate_free_pool_policy_cache()
            with self.assertRaisesRegex(
                    RuntimeError,
                    'paid mid tier is switched off by the global'):
                serve._call_openrouter_once_sync(
                    'paid/mid-model', [{'role': 'user', 'content': 'hi'}], 64)

    def test_paid_block_leaves_unknown_and_bounty_slugs_alone(self):
        _write_pool_config(self._BUDGET_CONFIG)
        import sqlite3
        with sqlite3.connect(serve.DB_PATH) as conn:
            conn.execute("INSERT OR REPLACE INTO model_tiers "
                         "(band, slug, name, price_per_m, chosen_at) "
                         "VALUES ('bounty', 'paid/bounty-model', 'Bounty', 1.0, 0)")
        seen = []

        def fake_post(body, provider=None):
            seen.append(body['model'])
            return _GOOD_RESULT

        with self._policy_on(), \
             unittest.mock.patch.object(serve, '_openrouter_chat_post',
                                        side_effect=fake_post), \
             unittest.mock.patch.object(serve, 'log_action'):
            serve._invalidate_free_pool_policy_cache()
            serve._call_openrouter_once_sync(
                'some/jev-slug', [{'role': 'user', 'content': 'hi'}], 64)
            serve._call_openrouter_once_sync(
                'paid/bounty-model', [{'role': 'user', 'content': 'hi'}], 64)
        self.assertEqual(
            seen, ['some/jev-slug', 'paid/bounty-model'],
            'an unknown slug and a non-budget pool band dial as before')

    def test_provider_pin_mid_leg_rides_the_switch_route(self):
        _write_pool_config(self._BUDGET_CONFIG)
        seen = []
        with self._policy_on(), \
             unittest.mock.patch.object(
                 serve, '_freepool_route_for_band',
                 side_effect=lambda band, force=False, ignore_budget=False:
                 '@freepool:mid:groq-x' if band == 'mid' else None), \
             unittest.mock.patch.object(serve, 'MODEL_PROVIDER_OVERRIDES',
                                        {'tiers': {'mid': {'provider': 'custom',
                                                           'base_url': 'https://x.example/v1',
                                                           'model': 'pinned-mid',
                                                           'api_key_env': 'X',
                                                           'price_per_m': 3.0}}}), \
             unittest.mock.patch.object(serve, '_load_env',
                                        return_value={'X': 'k',
                                                      'GROQ_API_KEY': 'g'}), \
             unittest.mock.patch.object(
                 serve, '_openrouter_chat_post',
                 side_effect=lambda body, provider=None:
                 seen.append(body['model']) or _GOOD_RESULT), \
             unittest.mock.patch.object(serve, 'log_action'):
            serve._invalidate_free_pool_policy_cache()
            serve._call_openrouter_once_sync(
                '@provider:mid', [{'role': 'user', 'content': 'hi'}], 64)
        self.assertEqual(seen, ['@freepool:mid:groq-x'],
                         'a mid pin is a mid paid leg under the switch')

    def test_credits_pause_degrade_prefers_the_band_route(self):
        _write_pool_config(self._BUDGET_CONFIG)
        self._seed_mid_leg()
        routes = []

        def fake_route(band, force=False, ignore_budget=False):
            routes.append((band, force))
            return '@freepool:mid:groq-x' if band == 'mid' else None

        seen = []

        def fake_post(body, provider=None):
            seen.append(body['model'])
            return _GOOD_RESULT

        with unittest.mock.patch.object(serve, 'credits_pause_active',
                                        return_value=True), \
             unittest.mock.patch.object(serve, '_freepool_route_for_band',
                                        side_effect=fake_route), \
             unittest.mock.patch.object(serve, '_openrouter_chat_post',
                                        side_effect=fake_post), \
             unittest.mock.patch.object(serve, 'log_action'):
            serve._call_openrouter_once_sync(
                'paid/mid-model', [{'role': 'user', 'content': 'hi'}], 64)
        self.assertEqual(seen, ['@freepool:mid:groq-x'],
                         'a dry account degrades the call to its OWN band')
        self.assertEqual(routes[0], ('mid', True),
                         'the band route is tried before the low route')


class PaidSwitchPickerTests(FreePoolPickerTests):
    """With the low paid leg switched off, the pool serves regardless of the
    configured mode -- there is no paid alternative to conserve."""

    def test_budget_only_serves_free_when_paid_blocked(self):
        _write_pool_config({**_POOL_CONFIG, 'mode': 'budget-only'})
        with unittest.mock.patch.object(
                serve, 'get_state_from_db',
                return_value={'freePoolPolicy': {'globalDisabled': {'paid': True},
                                                 'teams': {}}}):
            serve._invalidate_free_pool_policy_cache()
            self.assertEqual(serve._freepool_route_for_band('low'),
                             '@freepool:low:gemini-x')

    def test_paid_first_serves_free_when_paid_blocked(self):
        _write_pool_config({**_POOL_CONFIG, 'mode': 'paid-first'})
        with unittest.mock.patch.object(
                serve, 'get_state_from_db',
                return_value={'freePoolPolicy': {'globalDisabled': {'paid': True},
                                                 'teams': {}}}):
            serve._invalidate_free_pool_policy_cache()
            self.assertEqual(serve._freepool_route_for_band('low'),
                             '@freepool:low:gemini-x')


class FreePoolBreakerTests(_CallLayerBase):
    """Consultant finding 2026-10-27: free-pool breakers tripping on
    provider-side 429/503 storms re-probed after only 5 minutes and burned
    the probe, so free endpoints flap. Freepool slugs now open for 15 min;
    paid slugs keep the 5-minute window."""

    def test_freepool_breaker_cooldown_is_longer(self):
        import time as _time
        for slug in ('@freepool:low:gemini-x', 'paid/low-model'):
            for _ in range(serve.CIRCUIT_BREAKER_THRESHOLD):
                serve.record_model_result(slug, False)
        self.assertTrue(serve.is_model_circuit_broken('@freepool:low:gemini-x'))
        self.assertTrue(serve.is_model_circuit_broken('paid/low-model'))
        free_left = serve._model_circuit_state['@freepool:low:gemini-x']['open_until'] - _time.time()
        paid_left = serve._model_circuit_state['paid/low-model']['open_until'] - _time.time()
        self.assertAlmostEqual(free_left, serve.FREE_POOL_CIRCUIT_COOLDOWN_S, delta=5)
        self.assertAlmostEqual(paid_left, serve.CIRCUIT_BREAKER_COOLDOWN_S, delta=5)

    def test_key_health_is_scoped_per_key_not_per_service(self):
        # Two endpoints may share one service name while carrying DIFFERENT
        # keys (live pool: gemini-free on GEMINI_API_KEY vs gemini-free-key3
        # on GEMINI_API_KEY_3). One key blowing its limit (403-on-quota)
        # must block only that key's endpoint -- the other key has its own
        # quota and must keep serving. Live 2026-11-03 key health was keyed
        # by the bare service name, so one gemini key's failures took both
        # gemini endpoints down for the whole cooldown.
        ep_a = {'name': 'svc-a', 'service': 'groq', 'base_url': 'https://x.test',
                'model': 'm-a', 'api_key_env': 'KEY_A', 'price_per_m': 0,
                'rpm': 30, 'rpd': 0, 'tpm': 0, 'pool_key': 'svc-a'}
        ep_b = dict(ep_a, name='svc-b', model='m-b', api_key_env='KEY_B',
                    pool_key='svc-b')
        # The base class patches _api_key_is_broken to always-False for the
        # call-layer tests; this test IS about the real breaker, so restore it.
        for p in list(self.patches):
            if getattr(p, 'attribute', '') == '_api_key_is_broken':
                p.stop()
        with serve._api_key_health_lock:
            serve._api_key_health.clear()
        try:
            serve._note_api_key_failure('groq:KEY_B', 403)
            serve._note_api_key_failure('groq:KEY_B', 403)  # threshold = 2
            self.assertTrue(serve._api_key_is_broken('groq:KEY_B'))
            self.assertFalse(serve._api_key_is_broken('groq:KEY_A'))
            with unittest.mock.patch.object(
                    serve, '_load_env',
                    return_value={'KEY_A': 'a', 'KEY_B': 'b'}):
                self.assertTrue(serve._freepool_ready(ep_a, 'low'))
                self.assertFalse(serve._freepool_ready(ep_b, 'low'))
        finally:
            with serve._api_key_health_lock:
                serve._api_key_health.clear()


_GEMINI_LISTING = {'models': [
    {'name': 'models/gemini-3.5-flash', 'supportedGenerationMethods': ['generateContent']},
    {'name': 'models/gemini-3-flash-preview', 'supportedGenerationMethods': ['generateContent']},
    {'name': 'models/gemini-3.5-flash-lite', 'supportedGenerationMethods': ['generateContent']},
    {'name': 'models/gemini-3.8-flash', 'supportedGenerationMethods': ['generateContent']},
    {'name': 'models/gemini-3.6-flash', 'supportedGenerationMethods': ['generateContent']},
    {'name': 'models/gemini-3.7-flash', 'supportedGenerationMethods': ['generateContent']},
    {'name': 'models/gemini-3.5-flash-think', 'supportedGenerationMethods': ['generateContent']},
    {'name': 'models/gemini-3.5-flash-image', 'supportedGenerationMethods': ['generateContent']},
    {'name': 'models/gemini-2.5-tts', 'supportedGenerationMethods': ['generateContent']},
    {'name': 'models/text-embedding-x', 'supportedGenerationMethods': ['generateContent']},
    {'name': 'models/gemini-2.5-embed', 'supportedGenerationMethods': ['embedContent']},
]}


class _FakeListingResponse:
    def __init__(self, payload):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return json.dumps(self._payload).encode()


_AUTO_EP = {'name': 'gemini-free', 'service': 'gemini',
            'base_url': CFG_GEMINI, 'model': 'auto',
            'api_key_env': 'GEMINI_API_KEY', 'price_per_m': 0,
            'rpm': 10, 'rpd': 250, 'tpm': 250000}


def _seed_gemini_scores(conn):
    now = time.time()
    for model_id, score in (
            ('google/gemini-3.5-flash', 33.6),
            ('google/gemini-3-flash-preview', 26.3),
            ('google/gemini-3.5-flash-lite', 11.7)):
        conn.execute("INSERT OR REPLACE INTO model_benchmark_scores (model_id, benchmark, "
                     "score, evaluator, checked_at) VALUES (?, 'intelligence_index', ?, "
                     "'artificial_analysis', ?)", (model_id, score, now))


class GeminiAutoModelTests(unittest.TestCase):
    """The free Gemini models are gathered from the key's live models list
    and determined per band -- never a pinned name in config."""

    def setUp(self):
        _reset_pool_state()
        import sqlite3
        with sqlite3.connect(serve.DB_PATH) as conn:
            # Score rows seeded by one test must not leak into the next
            # (the module DB persists): this class owns the google/gemini-%
            # rows and re-seeds its baseline every test.
            conn.execute("DELETE FROM model_benchmark_scores "
                         "WHERE model_id LIKE 'google/gemini-%'")
            _seed_gemini_scores(conn)

    def _gather(self):
        with unittest.mock.patch('urllib.request.urlopen',
                                 return_value=_FakeListingResponse(_GEMINI_LISTING)):
            return serve._freepool_gemini_models(_AUTO_EP)

    def test_gathers_and_filters_to_text_chat_models(self):
        names = self._gather()
        self.assertIn('gemini-3.5-flash', names)
        self.assertIn('gemini-3-flash-preview', names)
        # Non-chat markers, non-generateContent methods, and the models/ prefix.
        self.assertNotIn('gemini-3.5-flash-image', names)
        self.assertNotIn('gemini-2.5-tts', names)
        self.assertNotIn('text-embedding-x', names)
        self.assertNotIn('gemini-2.5-embed', names)
        self.assertTrue(all(not n.startswith('models/') for n in names))

    def test_gather_is_cached_per_key_within_the_ttl(self):
        self._gather()
        with unittest.mock.patch('urllib.request.urlopen',
                                 side_effect=AssertionError('must not refetch within the TTL')):
            again = serve._freepool_gemini_models(_AUTO_EP)
        self.assertIn('gemini-3.5-flash', again)

    def test_failed_gather_keeps_last_known_good(self):
        self._gather()
        with unittest.mock.patch('urllib.request.urlopen', side_effect=OSError('down')):
            again = serve._freepool_gemini_models(_AUTO_EP)
        self.assertIn('gemini-3.5-flash', again)

    def test_no_key_and_no_cache_yields_nothing(self):
        with unittest.mock.patch.object(serve, '_load_env', return_value={}):
            self.assertIsNone(serve._freepool_gemini_models(_AUTO_EP))

    def test_low_takes_the_strongest_qualifying_model(self):
        self._gather()
        self.assertEqual(serve._freepool_gemini_model('low', _AUTO_EP),
                         'gemini-3.5-flash')

    def test_sublow_takes_the_weakest_qualifying_model(self):
        # 'Cheapest coherent' translated to free models: the weakest scored
        # model still holding the band floor, keeping the stronger model's
        # daily quota for the low band's real work.
        self._gather()
        self.assertEqual(serve._freepool_gemini_model('sublow', _AUTO_EP),
                         'gemini-3-flash-preview')

    def test_unscored_below_floor_and_thinking_models_excluded(self):
        self._gather()
        # gemini-3.8-flash is unscored, gemini-3.5-flash-lite (11.7) is below
        # the sublow floor, and the -think model is reasoning-mandatory: none
        # may serve, whatever their rank order would be.
        for band in ('low', 'sublow'):
            pick = serve._freepool_gemini_model(band, _AUTO_EP)
            self.assertNotEqual(pick, 'gemini-3.8-flash')
            self.assertNotEqual(pick, 'gemini-3.5-flash-think')
        self.assertNotEqual(serve._freepool_gemini_model('sublow', _AUTO_EP),
                            'gemini-3.5-flash-lite')

    def test_no_qualifying_model_leaves_the_endpoint_unready(self):
        self._gather()
        # A floor nothing reaches (a band with an unreachable threshold)
        # resolves no pick: the endpoint is not ready rather than serving an
        # unscored or below-floor model.
        with unittest.mock.patch.dict(serve.BAND_MIN_SCORE, {'low': 99.0}):
            self.assertIsNone(serve._freepool_gemini_model('low', _AUTO_EP))

    def test_family_filter_excludes_out_of_class_models(self):
        # The strongest gathered model may be a flagship class whose
        # free-tier quota is useless for volume (the pool's own researched
        # reality). The model_family classes bound the candidates WITHOUT
        # pinning any model name: a scored pro-class model never wins the
        # pick, and an empty candidate set after the filter leaves the
        # endpoint unready.
        import sqlite3
        self._gather()
        with sqlite3.connect(serve.DB_PATH) as conn:
            conn.execute("INSERT OR REPLACE INTO model_benchmark_scores (model_id, benchmark, "
                         "score, evaluator, checked_at) VALUES "
                         "('google/gemini-4-argon', 'intelligence_index', 55.0, "
                         "'artificial_analysis', ?)", (time.time(),))
        self.assertEqual(serve._freepool_gemini_model('low', _AUTO_EP),
                         'gemini-3.5-flash')
        pro_ep = dict(_AUTO_EP, model_family=['pro'])
        self.assertIsNone(serve._freepool_gemini_model('low', pro_ep))

    def test_low_rotates_strongest_first_as_daily_quota_fills(self):
        # Google's free tier meters PER MODEL PER KEY: exhausting one
        # model's day never touches another's, so the band walks its
        # rotation order (strongest first for low) as each allowance fills.
        import sqlite3
        _write_pool_config({'enabled': True, 'bands': ['low'],
                            'mode': 'free-first',
                            'endpoints': [dict(_AUTO_EP)]})
        self._gather()
        with sqlite3.connect(serve.DB_PATH) as conn:
            for mid, score in (('google/gemini-3.6-flash', 34.0),
                               ('google/gemini-3.7-flash', 39.6)):
                conn.execute("INSERT OR REPLACE INTO model_benchmark_scores (model_id, benchmark, "
                             "score, evaluator, checked_at) VALUES (?, 'intelligence_index', ?, "
                             "'artificial_analysis', ?)", (mid, score, time.time()))
        loaded = serve._free_pool_cfg()['endpoints'][0]
        self.assertEqual(serve._freepool_gemini_model('low', loaded),
                         'gemini-3.7-flash')
        today = serve._utc_today()
        with serve._free_pool_lock:
            serve._free_pool_state['rpd']['gemini-free::gemini-3.7-flash'] = \
                {'date': today, 'count': 250}
        self.assertEqual(serve._freepool_gemini_model('low', loaded),
                         'gemini-3.6-flash')
        with serve._free_pool_lock:
            serve._free_pool_state['rpd']['gemini-free::gemini-3.6-flash'] = \
                {'date': today, 'count': 250}
            serve._free_pool_state['rpd']['gemini-free::gemini-3.5-flash'] = \
                {'date': today, 'count': 250}
        # Every flash-class candidate holding the low floor is spent: no
        # pick, and the endpoint reports not ready so the pool rotates
        # onward to the next endpoint / the paid leg.
        self.assertIsNone(serve._freepool_gemini_model('low', loaded))
        self.assertFalse(serve._freepool_ready(loaded, 'low'))

    def test_sublow_rotates_weakest_first(self):
        # Sublow's role is cheapest-coherent: it starts on the weakest
        # qualifying model and climbs only as that model's day fills,
        # keeping the stronger models' quotas for the low band.
        _write_pool_config({'enabled': True, 'bands': ['sublow'],
                            'mode': 'free-first',
                            'endpoints': [dict(_AUTO_EP)]})
        self._gather()
        loaded = serve._free_pool_cfg()['endpoints'][0]
        self.assertEqual(serve._freepool_gemini_model('sublow', loaded),
                         'gemini-3-flash-preview')
        with serve._free_pool_lock:
            serve._free_pool_state['rpd']['gemini-free::gemini-3-flash-preview'] = \
                {'date': serve._utc_today(), 'count': 250}
        self.assertEqual(serve._freepool_gemini_model('sublow', loaded),
                         'gemini-3.5-flash')

    def test_daily_quota_is_shared_across_bands_on_one_key(self):
        # One key has ONE allowance per model, whoever spends it: low and
        # sublow draw from the same per-model counter, so a model low spent
        # to its cap is gone for sublow too.
        _write_pool_config({'enabled': True, 'bands': ['low', 'sublow'],
                            'mode': 'free-first',
                            'endpoints': [dict(_AUTO_EP)]})
        self._gather()
        loaded = serve._free_pool_cfg()['endpoints'][0]
        with serve._free_pool_lock:
            serve._free_pool_state['rpd']['gemini-free::gemini-3-flash-preview'] = \
                {'date': serve._utc_today(), 'count': 250}
        self.assertNotEqual(serve._freepool_gemini_model('sublow', loaded),
                            'gemini-3-flash-preview')

    def test_daily_limit_429_spends_the_model_not_the_endpoint(self):
        # A daily-limit 429 on one auto-gemini model marks THAT model's day
        # as spent; the endpoint stays ready and the next pick rotates to
        # the next candidate instead of idling until UTC midnight.
        _write_pool_config({'enabled': True, 'bands': ['low', 'sublow'],
                            'mode': 'free-first',
                            'endpoints': [dict(_AUTO_EP)]})
        self._gather()
        loaded = serve._free_pool_cfg()['endpoints'][0]
        spec = serve._freepool_provider_for('@freepool:sublow:gemini-free')
        self.assertEqual(spec['model'], 'gemini-3-flash-preview')
        self.assertTrue(spec['auto_model'])
        serve._note_free_pool_rate_limited(
            spec, 'Resource has exhausted all requests per day quota.')
        with serve._free_pool_lock:
            spent = serve._free_pool_state['rpd'].get(
                'gemini-free::gemini-3-flash-preview') or {}
            self.assertGreaterEqual(spent.get('count', 0), 250)
            self.assertTrue(spent.get('exhausted'))
            self.assertNotIn('gemini-free', serve._free_pool_state['cooldown'])
        self.assertEqual(serve._freepool_gemini_model('sublow', loaded),
                         'gemini-3.5-flash')
        self.assertTrue(serve._freepool_ready(loaded, 'sublow'))

    def test_rpd_zero_rides_the_true_per_model_allowance(self):
        # rpd 0 means no local endpoint cap: the operator lets the key ride
        # Google's true PER-MODEL free allowance, so a call count alone
        # never skips a model -- only Google's own daily-limit 429 does
        # (via the 'exhausted' marker), and the counter is not inflated.
        _write_pool_config({'enabled': True, 'bands': ['low', 'sublow'],
                            'mode': 'free-first',
                            'endpoints': [dict(_AUTO_EP, rpd=0)]})
        self._gather()
        loaded = serve._free_pool_cfg()['endpoints'][0]
        today = serve._utc_today()
        with serve._free_pool_lock:
            serve._free_pool_state['rpd']['gemini-free::gemini-3-flash-preview'] = \
                {'date': today, 'count': 250}
        # Count without a 429 marker is not a skip signal under rpd 0.
        self.assertEqual(serve._freepool_gemini_model('sublow', loaded),
                         'gemini-3-flash-preview')
        # The daily-limit 429 marker IS: rotate onward, counter untouched.
        spec = serve._freepool_provider_for('@freepool:sublow:gemini-free')
        self.assertEqual(spec['model'], 'gemini-3-flash-preview')
        serve._note_free_pool_rate_limited(
            spec, 'Resource has exhausted all requests per day quota.')
        with serve._free_pool_lock:
            spent = serve._free_pool_state['rpd'].get(
                'gemini-free::gemini-3-flash-preview') or {}
            self.assertTrue(spent.get('exhausted'))
            self.assertEqual(spent.get('count', 0), 250)
        self.assertEqual(serve._freepool_gemini_model('sublow', loaded),
                         'gemini-3.5-flash')
        self.assertTrue(serve._freepool_ready(loaded, 'sublow'))

    def test_rpd_cap_still_limits_keeping_the_local_override(self):
        # An explicit rpd is a conservative local override: reaching the cap
        # skips the model exactly as before, independent of any 429 marker.
        import sqlite3
        with sqlite3.connect(serve.DB_PATH) as conn:
            conn.execute("INSERT OR REPLACE INTO model_benchmark_scores "
                         "(model_id, benchmark, score, evaluator, checked_at) "
                         "VALUES ('google/gemini-3.6-flash', 'intelligence_index', "
                         "34.0, 'artificial_analysis', ?)", (time.time(),))
        _write_pool_config({'enabled': True, 'bands': ['low'],
                            'mode': 'free-first',
                            'endpoints': [dict(_AUTO_EP, rpd=2)]})
        self._gather()
        loaded = serve._free_pool_cfg()['endpoints'][0]
        today = serve._utc_today()
        with serve._free_pool_lock:
            serve._free_pool_state['rpd']['gemini-free::gemini-3.5-flash'] = \
                {'date': today, 'count': 2}
        self.assertEqual(serve._freepool_gemini_model('low', loaded),
                         'gemini-3.6-flash')

    def test_model_rpd_caps_listed_models_and_rotates_onward(self):
        # A model_rpd entry is a PER-MODEL local cap: only the listed model
        # stops at its cap; the rotation walks onward to the next candidate
        # exactly as with an endpoint rpd, and unlisted models are untouched.
        import sqlite3
        with sqlite3.connect(serve.DB_PATH) as conn:
            conn.execute("INSERT OR REPLACE INTO model_benchmark_scores "
                         "(model_id, benchmark, score, evaluator, checked_at) "
                         "VALUES ('google/gemini-3.6-flash', 'intelligence_index', "
                         "34.0, 'artificial_analysis', ?)", (time.time(),))
        _write_pool_config({'enabled': True, 'bands': ['low'],
                            'mode': 'free-first',
                            'endpoints': [dict(_AUTO_EP, rpd=0,
                                               model_rpd={'gemini-3.6-flash': 2})]})
        self._gather()
        loaded = serve._free_pool_cfg()['endpoints'][0]
        today = serve._utc_today()
        with serve._free_pool_lock:
            serve._free_pool_state['rpd']['gemini-free::gemini-3.6-flash'] = \
                {'date': today, 'count': 2}
        # The strongest candidate hit its per-model cap: rotate onward.
        self.assertEqual(serve._freepool_gemini_model('low', loaded),
                         'gemini-3.5-flash')
        # The unlisted candidate still has room (its counter is empty).
        self.assertTrue(serve._freepool_ready(loaded, 'low'))

    def test_model_rpd_longest_key_wins_and_unlisted_rides_rpd(self):
        # Matching is substring, longest key wins: 'flash-lite' is not
        # shadowed by 'flash'. A model matching no key falls back to the
        # endpoint-level rpd (0 = uncapped, rides the 429 marker).
        ep = {'name': 'gemini-free', 'rpd': 0,
              'model_rpd': {'flash-lite': 1000, 'flash': 250}}
        self.assertEqual(serve._freepool_model_cap(ep, 'gemini-3.5-flash-lite'),
                         1000)
        self.assertEqual(serve._freepool_model_cap(ep, 'gemini-3.5-flash'),
                         250)
        self.assertEqual(serve._freepool_model_cap(ep, 'gemini-3.0-pro'),
                         0)
        # No map at all: the endpoint-level rpd applies to every model.
        self.assertEqual(serve._freepool_model_cap({'name': 'e', 'rpd': 7},
                                                   'gemini-3.5-flash'), 7)
        # A malformed map is ignored, not fatal.
        self.assertEqual(serve._freepool_model_cap(
            {'name': 'e', 'rpd': 5, 'model_rpd': 'nope'}, 'gemini-3.5-flash'), 5)

    def test_model_rpd_exhaust_marks_the_count_at_the_model_cap(self):
        # A daily-limit 429 marks the model spent AND, when the model has a
        # model_rpd entry, pins the counter at that cap (the same numeric
        # limit the picker's rotation check reads).
        _write_pool_config({'enabled': True, 'bands': ['low'],
                            'mode': 'free-first',
                            'endpoints': [dict(_AUTO_EP, rpd=0,
                                               model_rpd={'flash': 3})]})
        self._gather()
        spec = serve._freepool_provider_for('@freepool:low:gemini-free')
        self.assertTrue(serve._freepool_exhaust_model_day(spec))
        today = serve._utc_today()
        with serve._free_pool_lock:
            spent = serve._free_pool_state['rpd'].get(
                'gemini-free::' + spec['model']) or {}
        self.assertTrue(spent.get('exhausted'))
        self.assertEqual(spent.get('count', 0), 3)

    def test_rate_limit_429_still_cools_the_whole_endpoint(self):
        # A per-minute 429 is an endpoint-wide event (the minute bucket is
        # shared): the cooldown still applies exactly as for pinned
        # endpoints.
        _write_pool_config({'enabled': True, 'bands': ['low'],
                            'mode': 'free-first',
                            'endpoints': [dict(_AUTO_EP)]})
        self._gather()
        spec = serve._freepool_provider_for('@freepool:low:gemini-free')
        serve._note_free_pool_rate_limited(spec, 'rate limit exceeded')
        with serve._free_pool_lock:
            self.assertGreater(serve._free_pool_state['cooldown'].get('gemini-free') or 0,
                               time.time())

    def test_recorded_calls_count_against_the_models_own_day(self):
        # The transport's accounting must agree with the picker's rotation
        # check: a successful auto-gemini call fills THAT model's counter,
        # and the picker walks past it once the cap is reached.
        _write_pool_config({'enabled': True, 'bands': ['low', 'sublow'],
                            'mode': 'free-first',
                            'endpoints': [dict(_AUTO_EP)]})
        self._gather()
        loaded = serve._free_pool_cfg()['endpoints'][0]
        spec = serve._freepool_provider_for('@freepool:sublow:gemini-free')
        for _ in range(250):
            serve._note_free_pool_call(spec, {'usage': {'total_tokens': 100}})
        self.assertEqual(serve._freepool_gemini_model('sublow', loaded),
                         'gemini-3.5-flash')

    def test_auto_endpoint_ready_and_resolved_in_provider_spec(self):
        _write_pool_config({'enabled': True, 'bands': ['low', 'sublow'],
                            'mode': 'free-first',
                            'endpoints': [dict(_AUTO_EP)]})
        self._gather()
        loaded = serve._free_pool_cfg()['endpoints'][0]
        self.assertTrue(serve._freepool_ready(loaded, 'low'))
        self.assertEqual(serve._freepool_route_for_band('low'),
                         '@freepool:low:gemini-free')
        self.assertEqual(serve._freepool_route_for_band('sublow'),
                         '@freepool:sublow:gemini-free')
        spec = serve._freepool_provider_for('@freepool:low:gemini-free')
        self.assertEqual(spec['model'], 'gemini-3.5-flash')
        spec = serve._freepool_provider_for('@freepool:sublow:gemini-free')
        self.assertEqual(spec['model'], 'gemini-3-flash-preview')

    def test_auto_endpoint_unready_when_the_gather_yields_nothing(self):
        _write_pool_config({'enabled': True, 'bands': ['low'],
                            'mode': 'free-first',
                            'endpoints': [dict(_AUTO_EP)]})
        with unittest.mock.patch('urllib.request.urlopen', side_effect=OSError('down')):
            self.assertFalse(serve._freepool_ready(_AUTO_EP, 'low'))
            self.assertIsNone(serve._freepool_route_for_band('low'))

    def test_auto_is_a_gemini_only_escape_hatch(self):
        # A non-gemini endpoint may not omit its model: a typo must disable
        # the endpoint, never redirect traffic.
        _write_pool_config({'enabled': True, 'bands': ['low'],
                            'mode': 'free-first',
                            'endpoints': [{'name': 'groq-auto', 'service': 'groq',
                                           'base_url': CFG_GROQ, 'model': 'auto',
                                           'api_key_env': 'GROQ_API_KEY',
                                           'price_per_m': 0}]})
        # Dropping the malformed endpoint leaves the pool with no endpoints,
        # which disables the pool outright (the typo discipline).
        self.assertIsNone(serve._free_pool_cfg())


if __name__ == '__main__':
    unittest.main()


class BudgetBandTests(unittest.TestCase):
    """A budget band engages the pool only when the paid leg is unavailable
    (credits paused, spend cap hit, or the low paid leg blocked). With
    credits healthy it returns None so the paid pick serves; a paid FAILURE
    still reaches the pool through force=True."""

    def _cfg(self):
        import copy
        cfg = copy.deepcopy(_POOL_CONFIG)
        # 'mid' must be in bands for the pool to reach it at all;
        # budget_bands is the brake that holds it for the paid pick while
        # credits are healthy.
        cfg['bands'] = ['low', 'mid']
        cfg['budget_bands'] = ['mid']
        return cfg

    def test_budget_band_without_bands_membership_never_serves(self):
        import copy
        cfg = copy.deepcopy(_POOL_CONFIG)
        cfg['bands'] = ['low']
        cfg['budget_bands'] = ['mid']
        patcher = _write_pool_config(cfg)
        try:
            _reset_pool_state()
            with unittest.mock.patch.object(serve, 'credits_pause_active',
                                            return_value=True):
                self.assertIsNone(serve._freepool_route_for_band('mid'))
        finally:
            patcher.stop()
            _reset_pool_state()

    def test_budget_band_skips_pool_with_healthy_credits(self):
        patcher = _write_pool_config(self._cfg())
        try:
            _reset_pool_state()
            # The module defaults to a paused-credits posture; force healthy.
            with unittest.mock.patch.object(serve, 'credits_pause_active',
                                            return_value=False):
                self.assertIsNone(serve._freepool_route_for_band('mid'))
                # The plain band keeps its free-first behavior.
                self.assertIsNotNone(serve._freepool_route_for_band('low'))
        finally:
            patcher.stop()
            _reset_pool_state()

    def test_budget_band_serves_when_credits_paused(self):
        patcher = _write_pool_config(self._cfg())
        try:
            _reset_pool_state()
            with unittest.mock.patch.object(serve, 'credits_pause_active',
                                            return_value=True):
                self.assertIsNotNone(serve._freepool_route_for_band('mid'))
        finally:
            patcher.stop()
            _reset_pool_state()

    def test_budget_band_serves_on_forced_fallback(self):
        patcher = _write_pool_config(self._cfg())
        try:
            _reset_pool_state()
            slug = serve._freepool_route_for_band('mid', force=True)
            self.assertIsNotNone(slug)
            self.assertTrue(slug.startswith('@freepool:mid:'))
        finally:
            patcher.stop()
            _reset_pool_state()

    def test_budget_band_serves_when_spend_cap_exceeded(self):
        patcher = _write_pool_config(self._cfg())
        try:
            _reset_pool_state()
            with unittest.mock.patch.object(
                    serve, '_think_tank_spend_cap_exceeded',
                    return_value=True):
                self.assertIsNotNone(serve._freepool_route_for_band('mid'))
        finally:
            patcher.stop()
            _reset_pool_state()


class PickerIgnoreBudgetTests(unittest.TestCase):
    """2027-01-01 operator directive ("change it back to where it is free
    first"): the funded mid/high/vision bands ride the pool first through
    _freepool_route_for_band(band, ignore_budget=True) in their pickers.
    budget_bands keeps ONLY its paid-off-fallback role (130's paid switch
    scope), so the plain-consult gate stays shut while credits are healthy.
    The one-failure paid ladder must still bound the churn."""

    def _cfg(self):
        import copy
        cfg = copy.deepcopy(_POOL_CONFIG)
        cfg['bands'] = ['low', 'mid']
        cfg['budget_bands'] = ['mid']
        return cfg

    def test_ignore_budget_serves_the_pool_while_funded(self):
        patcher = _write_pool_config(self._cfg())
        try:
            _reset_pool_state()
            with unittest.mock.patch.object(
                    serve, 'credits_pause_active', return_value=False):
                # Plain consult: budget gate holds (paid pick serves).
                self.assertIsNone(serve._freepool_route_for_band('mid'))
                # Picker consult: free-first despite the budget gate.
                route = serve._freepool_route_for_band('mid', ignore_budget=True)
                self.assertTrue(route and route.startswith('@freepool:mid:'))
        finally:
            patcher.stop()
            _reset_pool_state()

    def test_ignore_budget_still_honors_the_one_failure_ladder(self):
        patcher = _write_pool_config(self._cfg())
        try:
            _reset_pool_state()
            with unittest.mock.patch.object(
                    serve, 'credits_pause_active', return_value=False), \
                 unittest.mock.patch.object(serve, '_free_ladder_marked',
                                            return_value=True):
                self.assertIsNone(serve._freepool_route_for_band(
                    'mid', ignore_budget=True))
        finally:
            patcher.stop()
            _reset_pool_state()

    def test_mid_picker_prefers_the_pool_over_the_paid_pick(self):
        patcher = _write_pool_config(self._cfg())
        try:
            _reset_pool_state()
            with unittest.mock.patch.object(
                    serve, 'credits_pause_active', return_value=False), \
                 unittest.mock.patch.object(serve, '_specialist_flash_pick',
                                            return_value=None), \
                 unittest.mock.patch.object(serve, '_model_tier_slug',
                                            return_value='paid/mid-model'):
                route = serve._mid_tier_slug()
                self.assertTrue(route and route.startswith('@freepool:mid:'),
                                f'mid must ride the pool first, got {route!r}')
        finally:
            patcher.stop()
            _reset_pool_state()


class NumesEndpointTests(unittest.TestCase):
    """The Numes.ai marketplace endpoint (2026-11-13): a pinned-model
    OpenAI-compatible free endpoint whose extra pins Numes'
    provider.data_collection=deny so request bodies are contractually
    excluded from provider training/logging. OPERATOR DIRECTIVE
    (2026-11-14): the Numes models are scoped OUT of low/sublow via the
    per-endpoint 'bands' key -- glm-5.3 serves coding, deepseek-v4.1-flash
    serves bounty -- and those bands ride the pool free-first through
    _freepool_declared_route with the paid picks underneath."""

    def setUp(self):
        _reset_pool_state()

    def tearDown(self):
        _reset_pool_state()

    @staticmethod
    def _numes_endpoint(bands=None, model='deepseek/deepseek-v4.1-flash',
                        name='numes-x'):
        ep = {
            'name': name, 'service': 'numes',
            'base_url': 'https://numes.example/api/v1/chat/completions',
            'model': model,
            'api_key_env': 'NUMES_API_KEY',
            'price_per_m': 0, 'pool_key': 'numes',
            'rpm': 10, 'rpd': 300, 'tpm': 0,
            'extra': {'provider': {'data_collection': 'deny'}},
        }
        if bands:
            ep['bands'] = bands
        return ep

    def _install(self, cfg, env=None):
        env = env or {'GEMINI_API_KEY': 'test-gemini-key',
                      'GROQ_API_KEY': 'test-groq-key',
                      'NUMES_API_KEY': 'test-numes-key'}
        patcher = _write_pool_config(cfg)
        env_patcher = unittest.mock.patch.object(serve, '_load_env',
                                                 lambda key=None: env)
        env_patcher.start()
        return env_patcher, patcher

    def test_numes_parses_routes_and_carries_data_policy(self):
        cfg = {
            'enabled': True, 'bands': ['low', 'bounty'], 'mode': 'free-first',
            'endpoints': [self._numes_endpoint(bands=['bounty'])],
        }
        env_patcher, patcher = self._install(cfg)
        try:
            self.assertEqual(serve._freepool_declared_route('bounty'),
                             '@freepool:bounty:numes-x')
            spec = serve._freepool_provider_for('@freepool:bounty:numes-x')
            self.assertEqual(spec['provider'], 'freepool-numes')
            self.assertEqual(spec['model'], 'deepseek/deepseek-v4.1-flash')
            self.assertEqual(spec['api_key_env'], 'NUMES_API_KEY')
            self.assertEqual(spec['pool_key'], 'numes')
            self.assertEqual(spec['extra'],
                             {'provider': {'data_collection': 'deny'}})
        finally:
            env_patcher.stop()
            patcher.stop()

    def test_scoped_numes_never_serves_low(self):
        cfg = {
            'enabled': True, 'bands': ['low', 'coding', 'bounty'],
            'mode': 'free-first',
            'endpoints': [self._numes_endpoint(bands=['coding'])],
        }
        env_patcher, patcher = self._install(cfg)
        try:
            self.assertIsNone(serve._freepool_route_for_band('low'))
            self.assertIsNone(serve._freepool_declared_route('bounty'))
            self.assertEqual(serve._freepool_declared_route('coding'),
                             '@freepool:coding:numes-x')
        finally:
            env_patcher.stop()
            patcher.stop()

    def test_generic_endpoint_still_serves_low_alongside_scoped_numes(self):
        cfg = {
            'enabled': True, 'bands': ['low', 'coding'],
            'mode': 'free-first',
            'endpoints': [
                {'name': 'groq-free', 'service': 'groq',
                 'base_url': 'https://groq.example/openai/v1/chat/completions',
                 'model': 'qwen/qwen3.8-27b', 'api_key_env': 'GROQ_API_KEY',
                 'price_per_m': 0, 'pool_key': 'groq',
                 'rpm': 5, 'rpd': 100, 'tpm': 0},
                self._numes_endpoint(bands=['coding'],
                                     model='z-ai/glm-5.3',
                                     name='numes-glm'),
            ],
        }
        env_patcher, patcher = self._install(cfg)
        try:
            route = serve._freepool_route_for_band('low')
            self.assertTrue(route and route.startswith('@freepool:low:'))
            self.assertNotIn('numes', route)
        finally:
            env_patcher.stop()
            patcher.stop()

    def test_declared_route_ignores_budget_band_gate(self):
        """The 2026-11-14 operator exception: coding rides the declared
        Numes leg free-first even with credits healthy, while the GENERIC
        route for a budget band stays gated."""
        cfg = {
            'enabled': True, 'bands': ['coding'], 'mode': 'free-first',
            'budget_bands': ['coding'],
            'endpoints': [self._numes_endpoint(bands=['coding'],
                                               model='z-ai/glm-5.3')],
        }
        env_patcher, patcher = self._install(cfg)
        try:
            self.assertIsNone(serve._freepool_route_for_band('coding'))
            self.assertEqual(serve._freepool_declared_route('coding'),
                             '@freepool:coding:numes-x')
        finally:
            env_patcher.stop()
            patcher.stop()

    def test_bounty_ladder_prefers_declared_route(self):
        cfg = {
            'enabled': True, 'bands': ['bounty'], 'mode': 'free-first',
            'endpoints': [self._numes_endpoint(bands=['bounty'])],
        }
        env_patcher, patcher = self._install(cfg)
        try:
            self.assertEqual(serve._slug_for_band('bounty'),
                             '@freepool:bounty:numes-x')
        finally:
            env_patcher.stop()
            patcher.stop()

    def test_fallback_cascade_respects_band_scoping(self):
        """A failed low-band free call must not cascade into the reserved
        Numes coding/bounty endpoints (observed live 2026-11-13: groq
        unavailable served numes-deepseek on low)."""
        cfg = {
            'enabled': True, 'bands': ['low', 'coding'], 'mode': 'free-first',
            'endpoints': [
                {'name': 'groq-x', 'service': 'groq',
                 'base_url': 'https://groq.example/openai/v1/chat/completions',
                 'model': 'qwen/qwen3.8-27b', 'api_key_env': 'GROQ_API_KEY',
                 'price_per_m': 0, 'pool_key': 'groq',
                 'rpm': 5, 'rpd': 100, 'tpm': 0},
                self._numes_endpoint(bands=['coding'],
                                     model='z-ai/glm-5.3',
                                     name='numes-glm'),
            ],
        }
        env_patcher, patcher = self._install(cfg)
        try:
            slugs = serve._free_pool_fallback_slugs('@freepool:low:other-x', 0)
            self.assertIn('@freepool:low:groq-x', slugs)
            self.assertNotIn('numes', ','.join(slugs))
        finally:
            env_patcher.stop()
            patcher.stop()

    def test_numes_endpoint_without_key_is_not_ready(self):
        env = {'GEMINI_API_KEY': 'test-gemini-key',
               'GROQ_API_KEY': 'test-groq-key'}
        cfg = {
            'enabled': True, 'bands': ['bounty'], 'mode': 'free-first',
            'endpoints': [self._numes_endpoint(bands=['bounty'])],
        }
        env_patcher, patcher = self._install(cfg, env=env)
        try:
            self.assertIsNone(serve._freepool_declared_route('bounty'))
            self.assertIsNone(serve._freepool_route_for_band('bounty'))
        finally:
            env_patcher.stop()
            patcher.stop()

    def test_coding_paid_first_free_legs_are_fallback(self):
        """OPERATOR DIRECTIVE (2026-12-21, supersedes 2026-12-03): the GLM
        5.3 Flash aligned override is BACK ON -- the family-matched free
        relay serves the coding band first, and the one-failure paid ladder
        sends the next attempt to the paid pick. The declared Numes
        full-GLM route stays the paid-missing fallback leg; the generic
        band picker keeps consulting the pool only when the paid leg is
        actually unavailable, exactly as the budget-band gate demands."""
        cfg = {
            'enabled': True, 'bands': ['coding'], 'mode': 'free-first',
            'budget_bands': ['coding'],
            'endpoints': [
                self._numes_endpoint(bands=['coding'],
                                     model='z-ai/glm-5.3',
                                     name='numes-glm'),
                self._numes_endpoint(
                    bands=['coding'],
                    model='dealignai/glm-5.3-flash-uncensored-fp8',
                    name='numes-flash-u'),
            ],
        }
        env_patcher, patcher = self._install(cfg)
        tier_patcher = unittest.mock.patch.object(
            serve, '_model_tier_slug',
            lambda band, *a, **k: 'z-ai/glm-5.3-flash'
            if band == 'coding' else None)
        tier_patcher.start()
        try:
            # The aligned relay wins the band while it is healthy.
            self.assertEqual(serve._coding_tier_slug(),
                             '@freepool:coding:numes-flash-u')
            # The generic band picker still defers to the paid leg while it
            # resolves (budget-band gate unchanged).
            self.assertIsNone(serve._freepool_route_for_band('coding'))
            self.assertEqual(serve._freepool_declared_route('coding'),
                             '@freepool:coding:numes-glm')
            # Paid pick missing -> declared free route serves.
            with unittest.mock.patch.object(
                    serve, '_model_tier_slug', return_value=None):
                self.assertEqual(serve._coding_tier_slug(),
                                 '@freepool:coding:numes-glm')
                # Without a paid pick the aligned route has no family to
                # align against, so it stays None even with a ready
                # same-family endpoint.
                self.assertIsNone(serve._freepool_aligned_route('coding'))
                # Declared route gone -> mid is the last leg.
                with unittest.mock.patch.object(
                        serve, '_freepool_declared_route', return_value=None), \
                    unittest.mock.patch.object(serve, '_mid_tier_slug',
                                               return_value='paid/mid-model'):
                    self.assertEqual(serve._coding_tier_slug(),
                                     'paid/mid-model')
        finally:
            tier_patcher.stop()
            env_patcher.stop()
            patcher.stop()

    def test_family_normalizer_aligns_variations_only(self):
        f = serve._freepool_model_family
        self.assertEqual(f('dealignai/glm-5.3-flash-uncensored-fp8'),
                         f('z-ai/glm-5.3-flash'))
        self.assertEqual(f('z-ai/glm-5.3-flash:free'), 'glm-5.3-flash')
        self.assertNotEqual(f('z-ai/glm-5.3'), f('z-ai/glm-5.3-flash'))
        self.assertNotEqual(f('mistralai/mistral-small'), 'glm-5.3-flash')
        self.assertEqual(f(''), '')
        self.assertEqual(f('@freepool:low:numes-x'), '')
        self.assertEqual(f('~deepseek/deepseek-flash-latest'), '')

    def test_unaligned_pinned_model_gets_no_aligned_route(self):
        cfg = {
            'enabled': True, 'bands': ['coding'], 'mode': 'free-first',
            'endpoints': [self._numes_endpoint(
                model='mistralai/mistral-small-3.2',
                name='numes-other')],
        }
        env_patcher, patcher = self._install(cfg)
        tier_patcher = unittest.mock.patch.object(
            serve, '_model_tier_slug',
            lambda band, *a, **k: 'z-ai/glm-5.3-flash'
            if band == 'coding' else None)
        tier_patcher.start()
        try:
            self.assertIsNone(serve._freepool_aligned_route('coding'))
        finally:
            tier_patcher.stop()
            env_patcher.stop()
            patcher.stop()


class FreePoolMidnightScanTests(unittest.TestCase):
    """The midnight scan (2026-12-21): a 5-token dial probe per pinned
    endpoint, a daily re-alert for still-stale endpoints, and a new-models
    diff per provider. Both Nous lanes sat dead for a week while flagged
    only once, and their live replacements were found by HAND -- none of
    that may depend on a manual dial again."""

    def setUp(self):
        _reset_pool_state()
        _write_pool_config(_POOL_CONFIG)
        with serve._freepool_health_lock:
            serve._freepool_health_state['endpoints'] = {}
            serve._freepool_health_state['loaded'] = True
        with sqlite3.connect(serve.DB_PATH) as conn:
            conn.execute("DELETE FROM settings WHERE key='freepoolSeenModels'")
            conn.execute("DELETE FROM health_alerts WHERE category='free-pool'")
            conn.execute("DELETE FROM action_log")
        self._alerts = lambda: [
            r[0] for r in self._db_rows(
                "SELECT severity FROM health_alerts WHERE category='free-pool'")]

    @staticmethod
    def _db_rows(sql):
        import sqlite3
        with sqlite3.connect(serve.DB_PATH) as conn:
            return conn.execute(sql).fetchall()

    @classmethod
    def _run(cls, groq_ids, probe_error=None):
        class _FakeResp(object):
            def __init__(self, payload):
                self._payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, n=-1):
                return self._payload

        def op(req, timeout=20, extra_handlers=(), proxy=None):
            url = req.full_url if isinstance(req, urllib.request.Request) \
                else str(req)
            if req.get_method() == 'GET':
                ids = gemini_ids if 'gemini.example' in url else groq_ids
                payload = json.dumps({'data': [{'id': i} for i in ids]}).encode()
                return _FakeResp(payload)
            if probe_error is not None:
                raise probe_error
            return _FakeResp(b'{"choices": [{"message": {"content": "ok"}}]}')
        gemini_ids = ['gemini-x-model']
        with unittest.mock.patch.object(serve, '_safe_urlopen', op):
            return serve._freepool_reconcile()

    def test_dead_dial_outranks_a_listing_that_still_shows_the_model(self):
        # Hy4 Flash's 404 'free period has ended' came at DIAL time while the
        # vendor still listed the model: the listing check alone would have
        # called the endpoint healthy and cleared the stale flag.
        err = urllib.error.HTTPError(
            CFG_GROQ, 404, 'Not Found', {},
            io.BytesIO(b'{"message": "This model is no longer available."}'))
        out = self._run(['groq-x-model', 'groq-other'], probe_error=err)
        self.assertEqual(out['groq-x'][0], 'dead')
        with serve._freepool_health_lock:
            rec = serve._freepool_health_state['endpoints']['groq-x']
        self.assertTrue(rec['stale'])
        self.assertEqual(rec['last_result'], 'dead')
        self.assertEqual(rec['probe_result'], 'dead')
        self.assertTrue(self._alerts())

    def test_quota_and_credit_errors_never_kill_an_endpoint(self):
        # A busy day (429) or an empty account (402) is not decommission
        # evidence: the probe stays 'unverified' and the listing verdict rules.
        err = urllib.error.HTTPError(
            CFG_GROQ, 429, 'Too Many Requests', {}, io.BytesIO(b'{}'))
        out = self._run(['groq-x-model'], probe_error=err)
        self.assertEqual(out['groq-x'][0], 'ok')
        with serve._freepool_health_lock:
            rec = serve._freepool_health_state['endpoints']['groq-x']
        self.assertFalse(rec['stale'])
        self.assertEqual(rec['probe_result'], 'unverified')
        self.assertEqual(self._alerts(), [])

    def test_stale_endpoint_realerts_once_per_utc_day(self):
        # The 2026-12-14 nous flag fired once and went silent for a week.
        # A still-stale endpoint re-alerts every midnight pass.
        with serve._freepool_health_lock:
            serve._freepool_health_state['endpoints']['groq-x'] = {
                'stale': True, 'missing_streak': 1, 'last_result': 'missing',
                'detail': 'pinned model gone'}
        self._run(['other-model'])
        with serve._freepool_health_lock:
            rec = serve._freepool_health_state['endpoints']['groq-x']
        self.assertTrue(rec['stale'])
        self.assertEqual(rec['remind_day'], serve._utc_today())
        self.assertGreaterEqual(len(self._alerts()), 1)
        self._run(['other-model'])
        self.assertEqual(len(self._alerts()), 1)  # no second same-day alert

    def test_new_models_surface_with_scores_after_a_baseline(self):
        # First sight records the baseline silently (a fresh tank must not
        # alert on its whole world); a genuinely new id then alerts with its
        # benchmark score, and the same id never alerts twice.
        self._run(['groq-x-model'])
        self.assertEqual(self._alerts(), [])
        with sqlite3.connect(serve.DB_PATH) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO model_benchmark_scores (model_id, "
                "benchmark, score, evaluator, checked_at) VALUES "
                "('groq-new-model', 'intelligence_index', 42, "
                "'artificial_analysis', ?)", (time.time(),))
        self._run(['groq-x-model', 'groq-new-model'])
        alerts = self._alerts()
        self.assertTrue(alerts)
        seen = json.loads(serve._get_setting('freepoolSeenModels'))
        self.assertIn('groq-new-model', seen['groq'])
        self._run(['groq-x-model', 'groq-new-model'])
        self.assertEqual(len(self._alerts()), len(alerts))


class FreePoolPaidLadderTests(unittest.TestCase):
    """The one-failure paid ladder (operator, 2026-12-21): a failed free
    dial marks (agent, band); the next pick serves the PAID pick, and a
    successful free dial clears the mark. Deterministic, timed expiry."""

    def setUp(self):
        _reset_pool_state()
        _write_pool_config(_POOL_CONFIG)

    def tearDown(self):
        serve._FREE_PAID_LADDER.clear()

    def test_one_free_failure_sends_the_next_pick_to_paid(self):
        self.assertEqual(serve._freepool_route_for_band('low'),
                         '@freepool:low:gemini-x')
        serve._FREE_POOL_ACTOR_AGENT.set('theo')
        try:
            serve._free_ladder_mark('low')
            self.assertIsNone(serve._freepool_route_for_band('low'))
            serve._free_ladder_clear('low')
            self.assertEqual(serve._freepool_route_for_band('low'),
                             '@freepool:low:gemini-x')
        finally:
            serve._FREE_POOL_ACTOR_AGENT.set(None)

    def test_ladder_expiry_and_agent_scoping(self):
        serve._FREE_POOL_ACTOR_AGENT.set('theo')
        try:
            serve._free_ladder_mark('low')
            self.assertTrue(serve._free_ladder_marked('low'))
            # Expired mark no longer blocks.
            self.assertFalse(serve._free_ladder_marked(
                'low', now=time.time() + serve._FREE_PAID_LADDER_TTL_S + 5))
            # Another agent's failed dial never blocks theo's mark space.
            serve._FREE_PAID_LADDER.clear()
            serve._FREE_POOL_ACTOR_AGENT.set('layla')
            serve._free_ladder_mark('low')
            self.assertEqual(list(serve._FREE_PAID_LADDER),
                             [('layla', 'low')])
            serve._FREE_POOL_ACTOR_AGENT.set('theo')
            self.assertFalse(serve._free_ladder_marked('low'))
        finally:
            serve._FREE_POOL_ACTOR_AGENT.set(None)

    def test_coding_override_rides_the_ladder(self):
        # The 2026-12-21 chain: the GLM 5.3 Flash aligned relay serves the
        # coding band first; one failed free dial sends the next attempt to
        # the paid coding pick (=_model_tier_slug via the seeded tier row).
        aligned = {**_POOL_CONFIG, 'bands': ['low', 'coding'], 'endpoints': [
            {**_POOL_CONFIG['endpoints'][1],
             'model': 'dealignai/glm-5.3-flash-uncensored-fp8',
             'name': 'numes-unc', 'service': 'numes',
             'base_url': 'https://numes.example/api/v1/chat/completions',
             'api_key_env': 'GROQ_API_KEY', 'pool_key': 'numes'}]}
        _write_pool_config(aligned)
        family = unittest.mock.patch.object(serve, '_freepool_model_family',
                                            return_value='glm')
        paid = unittest.mock.patch.object(serve, '_model_tier_slug',
                                          return_value='z-ai/glm-5.3-flash')
        with family, paid:
            self.assertEqual(serve._freepool_aligned_route('coding'),
                             '@freepool:coding:numes-unc')
            serve._FREE_POOL_ACTOR_AGENT.set('harold')
            try:
                self.assertEqual(serve._coding_tier_slug(),
                                 '@freepool:coding:numes-unc')
                serve._free_ladder_mark('coding')
                self.assertEqual(serve._coding_tier_slug(),
                                 'z-ai/glm-5.3-flash')
            finally:
                serve._FREE_POOL_ACTOR_AGENT.set(None)
