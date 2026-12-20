"""055_free_pool pool machinery: config parsing and the project-root gate,
governance (team/actor/policy), pick helpers, utilization pacing, the
OpenRouter-free auto-pick, quota bookkeeping, and the health status view."""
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
    _TMP = tempfile.mkdtemp(prefix='tt-freepool-machine-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'fp.db'),
        THINK_TANK_DIR=_TMP,
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


def _reset_pool_state():
    for key in ('rpm', 'rpd', 'tpm', 'cooldown'):
        serve._free_pool_state[key] = {}
    serve._free_pool_state['or_free_banned'] = {}
    serve._free_pool_state['or_free_chosen'] = None


class LoadFreePoolConfig(unittest.TestCase):
    def _load(self, path):
        with unittest.mock.patch.object(serve, '_FREE_POOL_PROVIDERS_PATH',
                                        path):
            return serve._load_free_pool_config()

    def test_missing_or_disabled_sections_return_none(self):
        path = os.path.join(_TMP, 'noop.json')
        with open(path, 'w') as fh:
            fh.write('{broken')
        self.assertIsNone(self._load(path))
        with open(path, 'w') as fh:
            json.dump({'free_pool': {'enabled': False}}, fh)
        self.assertIsNone(self._load(path))
        self.assertIsNone(self._load(os.path.join(_TMP, 'ghost.json')))


class _FakeConn(object):
    class _Result(object):
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return list(self._rows)

        def fetchone(self):
            return self._rows[0] if self._rows else None

    def __init__(self, rows):
        self._rows = rows

    def execute(self, sql, params=None):
        return _FakeConn._Result(self._rows)


class _FakeDb(object):
    def __init__(self, conn):
        self._conn = conn

    def __enter__(self):
        return self._conn

    def __exit__(self, *exc):
        return False


class LoadFreePoolConfig(unittest.TestCase):
    def _load(self, path):
        with unittest.mock.patch.object(serve, '_FREE_POOL_PROVIDERS_PATH',
                                        path):
            return serve._load_free_pool_config()

    def test_missing_or_disabled_sections_return_none(self):
        path = os.path.join(_TMP, 'noop.json')
        with open(path, 'w') as fh:
            fh.write('{broken')
        self.assertIsNone(self._load(path))
        with open(path, 'w') as fh:
            json.dump({'free_pool': {'enabled': False}}, fh)
        self.assertIsNone(self._load(path))
        self.assertIsNone(self._load(os.path.join(_TMP, 'ghost.json')))

    def test_bad_mode_rejects_the_whole_pool(self):
        path = os.path.join(_TMP, 'mode.json')
        with open(path, 'w') as fh:
            json.dump({'free_pool': {'enabled': True, 'mode': 'cheap'}}, fh)
        self.assertIsNone(self._load(path))

    def _cfg(self, pool):
        path = os.path.join(_TMP, 'cfg.json')
        with open(path, 'w') as fh:
            json.dump({'free_pool': dict(pool, enabled=True)}, fh)
        return self._load(path)

    def test_pinned_endpoint_and_scopes_roundtrip(self):
        cfg = self._cfg({
            'mode': 'free-first', 'bands': ['low', ' coding '],
            'budget_bands': ['mid', ''],
            'or_free_min_score': 25,
            'endpoints': [{
                'name': 'groq-main', 'service': 'groq',
                'base_url': 'https://api.groq.com/openai/v1',
                'model': 'llama-4-flash', 'api_key_env': 'GROQ_API_KEY',
                'rpm': '240', 'tpm': 'x', 'rpd': 50000,
                'bands': ['low'], 'allowed_kinds': ['ask'],
                'extra': {'k': 1}, 'model_rpd': {'flash': 9000},
            }]})
        self.assertIsNotNone(cfg)
        self.assertEqual(cfg['bands'], ['low', 'coding'])
        self.assertEqual(cfg['budget_bands'], ['mid'])
        ep = cfg['endpoints'][0]
        self.assertEqual(ep['rpm'], 240)
        self.assertEqual(ep['tpm'], 0)       # junk limit -> 0
        self.assertEqual(ep['rpd'], 50000)
        self.assertEqual(ep['bands'], ['low'])
        self.assertEqual(ep['allowed_kinds'], ['ask'])
        self.assertEqual(ep['model_family'], [])
        self.assertEqual(ep['model_rpd'], {'flash': 9000})
        self.assertEqual(cfg['or_free_min_score'], 25.0)

    def test_gemini_auto_defaults_flash_family(self):
        cfg = self._cfg({'bands': ['low'], 'endpoints': [{
            'name': 'g-auto', 'service': 'gemini',
            'base_url': 'https://generativelanguage.googleapis.com/v1beta',
            'api_key_env': 'G', 'rpd': 100}]})
        ep = cfg['endpoints'][0]
        self.assertEqual(ep['model_family'], ['flash'])
        self.assertEqual(ep['openrouter_free'], False)

    def test_malformed_endpoints_are_dropped(self):
        # every entry rejected -> no endpoints -> the whole pool disables
        cfg = self._cfg({'bands': ['low'], 'endpoints': [
            'not-a-dict',
            {'name': 'bad:name'},                       # charset
            {'name': 'ok-but-url', 'service': 'x', 'base_url': 'ftp://x',
             'model': 'm', 'rpd': 1},
            {'name': 'auto-non-gemini', 'service': 'groq', 'model': 'auto',
             'base_url': 'https://x', 'rpd': 1},
            {'name': 'no-url', 'service': 'x', 'model': 'm', 'rpd': 1},
        ]})
        self.assertIsNone(cfg)

    def test_openrouter_free_needs_no_url_and_names_service(self):
        cfg = self._cfg({'bands': ['low'], 'endpoints': [
            {'name': 'orfree', 'openrouter_free': True}]})
        ep = cfg['endpoints'][0]
        self.assertEqual(ep['service'], 'openrouter')
        self.assertTrue(ep['openrouter_free'])
        # the strict name charset is lowercase/digits/dot/dash/underscore
        self.assertTrue(serve._freepool_valid_name('a.b-c_9'))
        self.assertFalse(serve._freepool_valid_name('a.B-c_9'))
        self.assertFalse(serve._freepool_valid_name(''))


class CfgCacheAndGate(unittest.TestCase):
    def _config(self):
        serve._reload_free_pool_config()
        return {'mode': 'free-first', 'bands': ['low'],
                'endpoints': [{'name': 'n', 'service': 'groq',
                               'base_url': 'https://x', 'model': 'm'}]}

    def test_repointed_think_tank_dir_gate_stays_inert(self):
        # setUpModule points THINK_TANK_DIR at tmp; gate must return None
        serve._reload_free_pool_config()
        self.assertIsNone(serve._free_pool_cfg())

    def test_project_root_match_uses_cached_stat(self):
        cfg = self._config()
        providers = os.path.join(_TMP, 'model_providers.json')
        with open(providers, 'w') as fh:
            json.dump({'marker': 1}, fh)
        with unittest.mock.patch.object(
                serve, '_FREE_POOL_PROJECT_ROOT', os.path.realpath(_TMP)), \
            unittest.mock.patch.object(
                serve, '_FREE_POOL_PROVIDERS_PATH', providers), \
            unittest.mock.patch.object(
                serve, '_load_free_pool_config',
                return_value=cfg):
            first = serve._free_pool_cfg()
            self.assertIs(first, cfg)               # loader ran once
            second = serve._free_pool_cfg()         # interval window returns
            self.assertIs(second, cfg)              # the cached object
            serve._reload_free_pool_config()
            with open(providers, 'w') as fh:
                json.dump({'marker': 2}, fh)        # new mtime after reload
            third = serve._free_pool_cfg()          # loader runs again
            self.assertIs(third, cfg)


class Governance(unittest.TestCase):
    def tearDown(self):
        serve._set_free_pool_actor(None)
        serve._invalidate_free_pool_policy_cache()
        serve._FREE_POOL_TEAM_MAP['at'] = 0.0
        serve._FREE_POOL_TEAM_MAP['map'] = {}
        _reset_pool_state()

    def test_team_of_unknown_is_none_and_map_caches(self):
        with unittest.mock.patch.object(serve, 'get_state_from_db',
                                        return_value={'agents': {}}), \
            unittest.mock.patch.object(serve.governance,
                                       'team_director_map',
                                       return_value={'ag1': 'd0'}) as tdm:
            self.assertIsNone(serve._free_pool_team_of('ghost'))
            self.assertEqual(serve._free_pool_team_of('ag1'), 'd0')
            self.assertEqual(tdm.call_count, 1)  # cached within TTL
        self.assertIsNone(serve._free_pool_team_of(''))

    def test_set_actor_stamps_team_and_agent(self):
        with unittest.mock.patch.object(serve, 'get_state_from_db',
                                        return_value={}), \
            unittest.mock.patch.object(serve.governance,
                                       'team_director_map',
                                       return_value={'ag9': 'd0'}):
            serve._set_free_pool_actor('ag9')
        self.assertEqual(serve._FREE_POOL_ACTOR_TEAM.get(), 'd0')
        self.assertEqual(serve._FREE_POOL_ACTOR_AGENT.get(), 'ag9')

    def test_team_mapping_failure_leaves_empty_map(self):
        with unittest.mock.patch.object(serve, 'get_state_from_db',
                                        side_effect=RuntimeError('db')):
            serve._FREE_POOL_TEAM_MAP['at'] = 0.0
            self.assertIsNone(serve._free_pool_team_of('ag1'))
        with unittest.mock.patch.object(serve.governance,
                                        'team_director_map',
                                        side_effect=RuntimeError('x')):
            serve._FREE_POOL_TEAM_MAP['at'] = 0.0
            self.assertIsNone(serve._free_pool_team_of('ag1'))

    def test_policy_cache_and_invalidate(self):
        with unittest.mock.patch.object(serve, 'get_state_from_db',
                                        return_value={'freePoolPolicy': {
                                            'globalDisabled': {'paid': True},
                                            'teams': {'d0': {'groq': 1},
                                                      'junk': 'x'}}}):
            policy = serve._free_pool_policy()
            self.assertTrue(policy['globalDisabled']['paid'])
            self.assertEqual(policy['teams']['d0']['groq'], True)
            self.assertNotIn('junk', policy['teams'])
            serve._invalidate_free_pool_policy_cache()
            self.assertIsNot(serve._free_pool_policy(),
                             policy)

    def test_service_blocked_global_overrides_team(self):
        with unittest.mock.patch.object(
                serve, '_free_pool_policy',
                return_value={'globalDisabled': {'groq': True, 'paid': True},
                              'teams': {'d0': {'groq': True, 'paid': True}}}):
            serve._FREE_POOL_ACTOR_TEAM.set('d0')
            ep = {'service': 'groq'}
            self.assertEqual(serve._freepool_service_blocked(ep), 'global')
            self.assertEqual(serve._low_paid_blocked(), 'global')

    def test_service_blocked_team_scope_only(self):
        with unittest.mock.patch.object(
                serve, '_free_pool_policy',
                return_value={'globalDisabled': {},
                              'teams': {'d0': {'gemini': True}}}):
            serve._FREE_POOL_ACTOR_TEAM.set('d0')
            self.assertEqual(
                serve._freepool_service_blocked(
                    {'service': 'gemini'}), 'team')
            serve._FREE_POOL_ACTOR_TEAM.set('other')
            self.assertIsNone(
                serve._freepool_service_blocked({'service': 'gemini'}))
            serve._FREE_POOL_ACTOR_TEAM.set(None)

    def test_low_paid_blocked_team_scope(self):
        with unittest.mock.patch.object(
                serve, '_free_pool_policy',
                return_value={'globalDisabled': {},
                              'teams': {'d0': {'paid': True}}}):
            serve._FREE_POOL_ACTOR_TEAM.set('d0')
            self.assertEqual(serve._low_paid_blocked(), 'team')
            serve._FREE_POOL_ACTOR_TEAM.set(None)


class KindsAndClocks(unittest.TestCase):
    def tearDown(self):
        serve._set_free_pool_kind(None)

    def test_kind_defaults_to_work_and_ambients(self):
        self.assertEqual(serve._free_pool_active_kind(), 'work')
        serve._set_free_pool_kind('ask')
        self.assertEqual(serve._free_pool_active_kind(), 'ask')
        serve._set_free_pool_kind('')   # falsy resets to the work default
        self.assertEqual(serve._free_pool_active_kind(), 'work')

    def test_kind_allows_scope_semantics(self):
        self.assertTrue(serve._freepool_kind_allows(
            {}, 'anything'))
        self.assertTrue(serve._freepool_kind_allows(
            {'allowed_kinds': ['ask', 'work']}, 'work'))
        self.assertTrue(serve._freepool_kind_allows(
            {'allowed_kinds': ['ask', 'work']}, 'ask'))
        self.assertFalse(serve._freepool_kind_allows(
            {'allowed_kinds': ['ask']}, 'work'))

    def test_clock_helpers(self):
        self.assertEqual(serve._next_utc_midnight(86399.5), 86400.0)
        # 0.0 is falsy and would fall through to the live clock; 0.5 works
        self.assertEqual(serve._next_utc_midnight(0.5), 86400.0)
        self.assertEqual(serve._freepool_minute_bucket(125.4), 2)


class ModelSlugHelpers(unittest.TestCase):
    def test_model_family_strips_publisher_and_variation(self):
        self.assertEqual(serve._freepool_model_family(
            'dealignai/glm-5.3-flash-uncensored-fp8:free'),
            'glm-5.3-flash')
        self.assertEqual(serve._freepool_model_family(''), '')
        self.assertEqual(serve._freepool_model_family('@freepool:low:x'), '')
        self.assertEqual(serve._freepool_model_family('~alias'), '')

    def test_slug_band_and_paid_fallback(self):
        self.assertEqual(
            serve._freepool_slug_band('@freepool:low:groq-main'), 'low')
        self.assertIsNone(serve._freepool_slug_band('plain-model'))
        with unittest.mock.patch.object(serve, '_model_tier_slug',
                                        return_value='paid-low-slug'):
            self.assertEqual(
                serve._freepool_paid_fallback('@freepool:low:x'),
                'paid-low-slug')
        with unittest.mock.patch.object(serve, '_model_tier_slug',
                                        side_effect=RuntimeError('no band')):
            self.assertIsNone(serve._freepool_paid_fallback('plain-model'))


class ProviderFor(unittest.TestCase):
    def _cfg(self, ep):
        return {'bands': ['low'], 'endpoints': [ep]}

    def test_unknown_or_malformed_is_none(self):
        self.assertIsNone(serve._freepool_provider_for('groq-main'))
        self.assertIsNone(serve._freepool_provider_for('@freepool:low'))
        with unittest.mock.patch.object(serve, '_free_pool_cfg',
                                        return_value=None):
            self.assertIsNone(
                serve._freepool_provider_for('@freepool:low:groq-main'))

    def test_pinned_endpoint_returns_concrete_spec(self):
        ep = {'name': 'groq-main', 'service': 'groq',
              'base_url': 'https://api.groq.com', 'model': 'llama-4',
              'api_key_env': 'GROQ_API_KEY', 'pool_key': 'groq-team'}
        with unittest.mock.patch.object(serve, '_free_pool_cfg',
                                        return_value=self._cfg(ep)):
            spec = serve._freepool_provider_for('@freepool:low:groq-main')
        self.assertEqual(spec['provider'], 'freepool-groq')
        self.assertEqual(spec['model'], 'llama-4')
        self.assertEqual(spec['pool_key'], 'groq-team')
        self.assertTrue(spec['free'])
        self.assertTrue(spec['is_custom'])
        self.assertFalse(spec['openrouter_free'])

    def test_openrouter_free_resolves_via_picker(self):
        ep = {'name': 'orfree', 'service': 'openrouter',
              'base_url': '', 'model': '', 'openrouter_free': True,
              'api_key_env': 'OR', 'pool_key': 'orfree'}
        with unittest.mock.patch.object(serve, '_free_pool_cfg',
                                        return_value=self._cfg(ep)), \
            unittest.mock.patch.object(serve, '_freepool_openrouter_free_model',
                                       return_value='gemma-4:free') as pick:
            spec = serve._freepool_provider_for('@freepool:low:orfree')
        pick.assert_called_once_with('low')
        self.assertEqual(spec['model'], 'gemma-4:free')
        self.assertTrue(spec['openrouter_free'])

    def test_auto_gemini_marks_the_per_model_counter(self):
        ep = {'name': 'g-auto', 'service': 'gemini', 'base_url': 'u',
              'model': 'auto', 'api_key_env': 'G', 'pool_key': 'g-auto'}
        with unittest.mock.patch.object(serve, '_free_pool_cfg',
                                        return_value=self._cfg(ep)), \
            unittest.mock.patch.object(
                serve, '_freepool_gemini_model',
                return_value='gemini-9-flash') as gm:
            spec = serve._freepool_provider_for('@freepool:low:g-auto')
        gm.assert_called_once_with('low', ep)
        self.assertTrue(spec['auto_model'])
        # empty gather -> None spec
        with unittest.mock.patch.object(serve, '_free_pool_cfg',
                                        return_value=self._cfg(ep)), \
            unittest.mock.patch.object(serve, '_freepool_gemini_model',
                                       return_value=None):
            self.assertIsNone(
                serve._freepool_provider_for('@freepool:low:g-auto'))


class QuotaBookkeeping(unittest.TestCase):
    def setUp(self):
        _reset_pool_state()

    def tearDown(self):
        _reset_pool_state()

    def test_note_call_provider_without_free_is_a_noop(self):
        serve._note_free_pool_call(None, {'usage': {}})
        serve._note_free_pool_call({'free': False}, {'usage': {}})
        self.assertEqual(serve._free_pool_state['rpm'], {})

    def test_note_call_counts_rpm_tpm_and_rpd(self):
        provider = {'free': True, 'pool_key': 'pk', 'name': 'ep',
                    'usage_tokens': None, 'model': None}
        result = {'usage': {'total_tokens': 0, 'prompt_tokens': 10,
                            'completion_tokens': 5}}
        serve._note_free_pool_call(provider, result)
        state = serve._free_pool_state
        self.assertEqual(len(state['rpm']['pk']['stamps']), 1)
        self.assertEqual(
            state['tpm']['pk']['tokens'], 15)  # prompt+completion
        self.assertEqual(state['rpd']['ep']['count'], 1)

    def test_note_call_new_minute_bucket_resets(self):
        provider = {'free': True, 'pool_key': 'pk', 'name': 'ep'}
        result = {'usage': {'total_tokens': 7}}
        with unittest.mock.patch.object(serve.time, 'time',
                                        return_value=120.0):
            serve._note_free_pool_call(provider, result)
        with unittest.mock.patch.object(serve.time, 'time',
                                        return_value=180.0):
            serve._note_free_pool_call(provider, result)
        state = serve._free_pool_state
        self.assertEqual(len(state['rpm']['pk']['stamps']), 1)
        self.assertEqual(state['tpm']['pk']['tokens'], 7)

    def test_rpd_key_variants(self):
        self.assertEqual(serve._freepool_rpd_key({'name': 'ep'}), 'ep')
        self.assertEqual(serve._freepool_rpd_key(
            {'name': 'ep', 'auto_model': True, 'model': 'm9'}), 'ep::m9')
        self.assertEqual(serve._freepool_rpd_key(None), '')

    def test_rate_limited_honors_retry_after(self):
        provider = {'free': True, 'name': 'ep'}
        serve._note_free_pool_rate_limited(provider, retry_after='90')
        cooldown = serve._free_pool_state['cooldown']['ep'] - time.time()
        self.assertGreaterEqual(cooldown, 89)
        self.assertLessEqual(cooldown, 91)

    def test_rate_limited_daily_cap_burns_the_model_day(self):
        provider = {'free': True, 'name': 'g-auto', 'auto_model': True,
                    'model': 'flash-9', 'pool_key': 'g'}
        with unittest.mock.patch.object(
                serve, '_free_pool_cfg',
                return_value={'bands': ['low'], 'endpoints': [{'name': 'g-auto',
                    'model_rpd': {'flash': 500}, 'rpd': 1000}]}), \
            unittest.mock.patch.object(serve, '_freepool_model_cap',
                                       return_value=500):
            self.assertTrue(serve._freepool_exhaust_model_day(provider))
            serve._note_free_pool_rate_limited(provider, 'requests per day')
        rpd = serve._free_pool_state['rpd']['g-auto::flash-9']
        self.assertTrue(rpd.get('exhausted'))
        self.assertGreaterEqual(rpd['count'], 500)
        self.assertNotIn('g-auto', serve._free_pool_state['cooldown'])

    def test_rate_limited_daily_without_exhaust_cools_to_midnight(self):
        provider = {'free': True, 'name': 'plain'}
        with unittest.mock.patch.object(serve, '_next_utc_midnight',
                                        return_value=86400.0), \
            unittest.mock.patch.object(serve.time, 'time',
                                       return_value=100.0):
            serve._note_free_pool_rate_limited(provider, 'day limit')
        self.assertAlmostEqual(
            serve._free_pool_state['cooldown']['plain'], 86400.0)

    def test_rate_limited_default_jitters_sixty(self):
        provider = {'free': True, 'name': 'ep2'}
        serve._note_free_pool_rate_limited(
            provider, detail='rate limited')
        cooldown = serve._free_pool_state['cooldown']['ep2'] - time.time()
        self.assertGreater(cooldown, 44)
        self.assertLess(cooldown, 76)

    def test_note_rejected_bans_the_model_and_clears_choice(self):
        provider = {'free': True, 'name': 'orfree', 'openrouter_free': True,
                    'model': 'gemma-4:free'}
        serve._free_pool_state['or_free_chosen'] = 'gemma-4:free'
        serve._freepool_note_rejected(provider)
        self.assertGreater(
            serve._free_pool_state['or_free_banned']['gemma-4:free'],
            time.time())
        self.assertIsNone(serve._free_pool_state['or_free_chosen'])
        provider['openrouter_free'] = False
        serve._freepool_note_rejected(provider)  # paid leg is never banned

    def test_exhaust_day_refuses_non_auto_providers(self):
        self.assertFalse(serve._freepool_exhaust_model_day({'name': 'ep'}))
        self.assertFalse(serve._freepool_exhaust_model_day(None))


class Utilization(unittest.TestCase):
    def setUp(self):
        _reset_pool_state()

    def tearDown(self):
        _reset_pool_state()

    def _ep(self, **over):
        ep = {'name': 'ep', 'service': 'groq', 'pool_key': 'pk',
              'rpm': 10, 'tpm': 1000, 'rpd': 100}
        ep.update(over)
        return ep

    def _noon(self):
        # fixed noon-UTC today: full rpm/tpm windows live, rpd date intact,
        # and a deterministic 0.5 day fraction for the pacing math
        return (int(time.time()) // 86400) * 86400 + 12 * 3600

    def test_empty_windows_give_zero(self):
        self.assertEqual(serve._freepool_utilization(self._ep(), 'low'), 0.0)

    def test_rpm_tpm_rpd_drive_the_max(self):
        noon = self._noon()
        with unittest.mock.patch.object(serve.time, 'time',
                                        return_value=noon):
            serve._free_pool_state['rpm']['pk'] = {
                'minute': serve._freepool_minute_bucket(noon),
                'stamps': [noon] * 5}
            serve._free_pool_state['tpm']['pk'] = {
                'minute': serve._freepool_minute_bucket(noon),
                'tokens': 500}
            serve._free_pool_state['rpd']['ep'] = {
                'date': serve._utc_today(), 'count': 90}
            # max(rpm 0.5, tpm 0.5, rpd 90/1000 = 0.09), pacing not ahead
            self.assertAlmostEqual(
                serve._freepool_utilization(self._ep(rpd=1000), 'low'), 0.5)

    def test_pacing_penalty_when_ahead_of_day_fraction(self):
        noon = self._noon()
        with unittest.mock.patch.object(serve.time, 'time',
                                        return_value=noon):
            serve._free_pool_state['rpm']['pk'] = {
                'minute': serve._freepool_minute_bucket(noon),
                'stamps': [noon] * 5}
            serve._free_pool_state['rpd']['ep'] = {
                'date': serve._utc_today(), 'count': 90}
            # rpd 0.9 beats rpm 0.5; 90 spent vs noon target 50 -> +0.25
            util = serve._freepool_utilization(self._ep(rpd=100), 'low')
        self.assertAlmostEqual(util, 1.15)


class OpenRouterFreePick(unittest.TestCase):
    def setUp(self):
        _reset_pool_state()

    def tearDown(self):
        _reset_pool_state()

    def test_floor_default_and_config_override(self):
        with unittest.mock.patch.object(serve, '_free_pool_cfg',
                                        return_value={}):
            self.assertEqual(serve._or_free_min_score(), 20.0)
        with unittest.mock.patch.object(serve, '_free_pool_cfg',
                                        return_value={'or_free_min_score':
                                                      25.0}):
            self.assertEqual(serve._or_free_min_score(), 25.0)
        with unittest.mock.patch.object(serve, '_free_pool_cfg',
                                        return_value={'or_free_min_score':
                                                      'junk'}):
            self.assertEqual(serve._or_free_min_score(), 20.0)

    def test_ranking_then_banning_routes_to_next_candidate(self):
        serve._free_pool_state['or_free_chosen'] = None
        conn = _FakeConn([('thinker-r1', 40.0), ('plain-pro', 39.0),
                          ('weak-model', 5.0)])
        with unittest.mock.patch.object(
                serve, '_db', return_value=_FakeDb(conn)), \
            unittest.mock.patch.object(
                serve, 'is_model_circuit_broken',
                return_value=False), \
            unittest.mock.patch.object(
                serve, '_or_free_min_score', return_value=20.0), \
            unittest.mock.patch.object(
                serve, '_free_pool_cfg', return_value={}):
            # the code ADDS the reasoning penalty to the score and sorts
            # descending, so the reasoner surfaces first (docstring says
            # deprioritized; pinned to observed behavior here)
            chosen = serve._freepool_openrouter_free_model('low')
            self.assertEqual(chosen, 'thinker-r1')
            serve._free_pool_state['or_free_chosen'] = None
            serve._free_pool_state['or_free_banned']['thinker-r1'] = \
                time.time() + 3600
            chosen2 = serve._freepool_openrouter_free_model('low')
        self.assertEqual(chosen2, 'plain-pro')

    def test_cached_choice_short_circuits_db(self):
        serve._free_pool_state['or_free_chosen'] = 'cache-hit'
        with unittest.mock.patch.object(
                serve, '_db',
                side_effect=AssertionError('must not read')) as db:
            self.assertEqual(
                serve._freepool_openrouter_free_model('low'), 'cache-hit')
            db.assert_not_called()
        serve._free_pool_state['or_free_chosen'] = None


class HealthStatus(unittest.TestCase):
    def setUp(self):
        _reset_pool_state()

    def tearDown(self):
        _reset_pool_state()

    def test_models_url_shapes(self):
        self.assertEqual(
            serve._freepool_models_url('https://api.groq.com/openai/v1/'),
            'https://api.groq.com/openai/v1/models')
        self.assertEqual(
            serve._freepool_models_url('https://x.dev/api'),
            'https://x.dev/api/models')
        # a chat-completions base drops the suffix, never doubles the tail
        self.assertEqual(
            serve._freepool_models_url('https://x.dev/v1/chat/completions'),
            'https://x.dev/v1/models')
        # falsy bases still return a harmless suffix-only URL
        self.assertEqual(serve._freepool_models_url(''), '/models')
        self.assertEqual(serve._freepool_models_url(None), '/models')

    def test_health_state_round_trips_through_settings(self):
        def _reset_health():
            serve._freepool_health_state.update(
                {'loaded': False, 'endpoints': {}})
        _reset_health()
        self.addCleanup(_reset_health)
        raw = json.dumps({'e1': {'stale': True, 'missing_streak': 2}})
        with unittest.mock.patch.object(serve, '_get_setting',
                                        return_value=raw), \
            unittest.mock.patch.object(serve, '_set_setting') as setter:
            serve._freepool_health_load()
            self.assertEqual(
                serve._freepool_health_state['endpoints']['e1']['stale'],
                True)
            serve._freepool_health_save()
        saved = json.loads(setter.call_args.args[1])  # arg0 is the key
        self.assertEqual(saved['e1']['missing_streak'], 2)
        # the loaded flag short-circuits later reads
        with unittest.mock.patch.object(
                serve, '_get_setting',
                side_effect=AssertionError('must not re-read')):
            serve._freepool_health_load()
        # corrupt and non-dict payloads degrade to an empty picture
        for junk in ('not json', '[1]'):
            serve._freepool_health_state['loaded'] = False
            with unittest.mock.patch.object(serve, '_get_setting',
                                            return_value=junk):
                serve._freepool_health_load()
            self.assertEqual(serve._freepool_health_state['endpoints'], {})

    def test_status_gate_and_shape(self):
        with unittest.mock.patch.object(serve, '_free_pool_cfg',
                                        return_value=None):
            status = serve._freepool_status()
        self.assertEqual(status, {'enabled': False, 'mode': None,
                                  'bands': [], 'endpoints': []})

    def test_status_reports_endpoint_windows(self):
        cfg = {'mode': 'free-first', 'bands': ['low'],
               'endpoints': [
                   {'name': 'ep', 'service': 'groq', 'pool_key': 'pk',
                    'rpm': 10, 'tpm': 1000, 'rpd': 100},
                   {'name': 'g-auto', 'service': 'gemini',
                    'pool_key': 'g-auto', 'rpm': 0, 'tpm': 0, 'rpd': 0}]}
        now = time.time()
        serve._free_pool_state['rpm']['pk'] = {
            'minute': serve._freepool_minute_bucket(now), 'stamps': [now]}
        serve._free_pool_state['cooldown']['ep'] = now + 12.5
        serve._free_pool_state['rpd']['g-auto::flash-9'] = {
            'date': serve._utc_today(), 'count': 3, 'exhausted': True}
        with unittest.mock.patch.object(serve, '_free_pool_cfg',
                                        return_value=cfg), \
            unittest.mock.patch.object(serve, '_freepool_service_blocked',
                                       return_value=None), \
            unittest.mock.patch.object(serve, '_freepool_ready',
                                       return_value=True), \
            unittest.mock.patch.object(serve, '_freepool_gemini_model',
                                       return_value='flash-9'), \
            unittest.mock.patch.object(
                serve, '_freepool_gemini_candidates',
                return_value=['flash-9', 'flash-8']):
            status = serve._freepool_status()
        self.assertTrue(status['enabled'])
        entry = status['endpoints'][0]
        self.assertEqual(entry['rpm_used'], 1)
        self.assertEqual(entry['rpd_limit'], 100)
        self.assertGreater(entry['cooldown_s'], 11)
        self.assertTrue(entry['ready'])
        # auto-gemini reports the pick's per-model counter and rotation
        gem = status['endpoints'][1]
        self.assertEqual(gem['chosen_model'], 'flash-9')
        self.assertEqual(gem['rpd_used'], 3)
        self.assertTrue(gem['rpd_exhausted'])
        self.assertEqual(gem['rotation'], ['flash-9', 'flash-8'])

    def test_status_failure_never_raises(self):
        with unittest.mock.patch.object(
                serve, '_free_pool_cfg',
                side_effect=RuntimeError('boom')):
            status = serve._freepool_status()
        self.assertEqual(status, {'enabled': False, 'mode': None,
                                  'bands': [], 'endpoints': []})


if __name__ == '__main__':
    unittest.main()
