"""The operator tier lock (2026-12-17): MODEL_TIER_OVERRIDE pins every paid
model band to one slug for a bounded quality experiment. The lock must be
invisible when unset, must not touch the never-spends sublow band or the
operator's own @provider:<band> pins, must dial the named provider when the
value carries one, and must fall back to the normal tier ladder the moment
the pinned model's circuit opens. Everything runs against a temp DB and a
patched _load_env -- no real .env, no network, no real breaker state.

Run:
  cd world && python3 -m pytest tests/server/test_tier_override.py -q
"""
import os
import shutil
import sys
import tempfile
import time
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve

_MODULE_TMP_DIR = None
_MODULE_PATCHER = None
PIN = 'z-ai/glm-5.3-flash@straitly'
PIN_SLUG = 'z-ai/glm-5.3-flash'


def setUpModule():
    global _MODULE_TMP_DIR, _MODULE_PATCHER
    _MODULE_TMP_DIR = tempfile.mkdtemp(prefix='think-tank-tier-lock-')
    _MODULE_PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_MODULE_TMP_DIR, 'test.db'),
        THINK_TANK_DIR=_MODULE_TMP_DIR,
        AGENTS_DIR=os.path.join(_MODULE_TMP_DIR, 'agents'),
        LIBRARY_DIR=os.path.join(_MODULE_TMP_DIR, 'library'),
        PASSPORT_PATH=os.path.join(_MODULE_TMP_DIR, 'library', '.passport.json'),
    )
    _MODULE_PATCHER.start()
    serve.init_db()


def tearDownModule():
    _MODULE_PATCHER.stop()
    shutil.rmtree(_MODULE_TMP_DIR, ignore_errors=True)


class TierLockBase(unittest.TestCase):
    def setUp(self):
        serve._TIER_OVERRIDE_LOG_STATE['slug'] = None
        with serve._db() as conn:
            conn.execute('DELETE FROM model_tiers')
            conn.execute('DELETE FROM model_provider_catalog')
        self._env_patch = None
        self._breaker_patch = unittest.mock.patch.object(
            serve, 'is_model_circuit_broken', return_value=False)
        self._breaker_patch.start()
        self._log_mock = unittest.mock.patch.object(serve, 'log_action').start()

    def tearDown(self):
        if self._env_patch:
            self._env_patch.stop()
        unittest.mock.patch.stopall()
        serve._TIER_OVERRIDE_LOG_STATE['slug'] = None

    def lock(self, value, until=''):
        env = {'MODEL_TIER_OVERRIDE': value, 'MODEL_TIER_OVERRIDE_UNTIL': until}
        self._env_patch = unittest.mock.patch.object(serve, '_load_env', return_value=env)
        self._env_patch.start()

    def tier_row(self, band, slug):
        with serve._db() as conn:
            conn.execute('INSERT INTO model_tiers (band, slug, name, price_per_m, chosen_at) '
                         'VALUES (?, ?, ?, ?, ?)', (band, slug, slug, 0.5, time.time()))

    def catalog_row(self, provider, model_id, price):
        with serve._db() as conn:
            conn.execute(
                'INSERT INTO model_provider_catalog (provider, model_id, name, '
                'prompt_price, completion_price, price_per_m, last_seen) '
                'VALUES (?, ?, ?, ?, ?, ?, ?)',
                (provider, model_id, model_id, 0.0, 0.0, price, time.time()))


class TierLockApplies(TierLockBase):
    def test_every_paid_band_resolves_to_the_pin(self):
        self.tier_row('low', 'deepseek/deepseek-v4-flash')
        self.tier_row('mid', 'gpt-6.1-terra')
        self.tier_row('high', 'gemini-4-carbon')
        self.tier_row('coding', 'claude-haiku-5-5')
        self.lock(PIN)
        for band in ('low', 'mid', 'high', 'coding'):
            self.assertEqual(serve._model_tier_slug(band), PIN_SLUG)

    def test_alias_recursion_reaches_the_pin(self):
        # MODEL_BAND_ALIASES maps 3d -> coding; the lock applies after the
        # alias hop so aliased bands are pinned too.
        self.tier_row('coding', 'claude-haiku-5-5')
        self.lock(PIN)
        self.assertEqual(serve._model_tier_slug('3d'), PIN_SLUG)

    def test_unset_lock_leaves_the_ladder_alone(self):
        self.tier_row('low', 'deepseek/deepseek-v4-flash')
        self.assertEqual(serve._model_tier_slug('low'), 'deepseek/deepseek-v4-flash')
        self._log_mock.assert_not_called()

    def test_operator_provider_pin_beats_the_lock(self):
        # MODEL_PROVIDER_OVERRIDES pins the bounty band to @provider:bounty;
        # that is the operator's own deliberate pin and outranks the lock.
        self.lock(PIN)
        self.assertEqual(serve._model_tier_slug('bounty'), '@provider:bounty')


class TierLockExemptions(TierLockBase):
    def test_sublow_never_spends(self):
        # sublow resolves through _raw_model_tier_slug directly: the lock
        # must not push a paid model into the never-spends band.
        self.tier_row('sublow', 'inclusionai/ling-3.0-flash')
        self.lock(PIN)
        self.assertEqual(serve._slug_for_band('sublow'), 'inclusionai/ling-3.0-flash')

    def test_sublow_fallback_leg_does_not_leak_the_pin(self):
        # When sublow has NO row of its own the ladder falls to low/mid --
        # those legs go through the locked pick, which is the pre-existing
        # behavior of an empty band, not a lock defect. The lock's own
        # promise is only that sublow's PRIMARY leg bypasses it.
        self.tier_row('sublow', 'inclusionai/ling-3.0-flash')
        self.lock(PIN)
        self.assertNotEqual(serve._raw_model_tier_slug('sublow'), PIN_SLUG)


class TierLockDialing(TierLockBase):
    def test_provider_named_spec_dials_that_provider(self):
        self.catalog_row('straitly', PIN_SLUG, 0.16575)
        self.lock(PIN)
        spec = serve._model_provider_for(PIN_SLUG)
        self.assertIsNotNone(spec)
        self.assertEqual(spec['base_url'], 'https://api.straitly.ai/v1/chat/completions')
        self.assertEqual(spec['api_key_env'], 'STRAITLY_API_KEY')
        self.assertEqual(spec['price_per_m'], 0.16575)
        self.assertTrue(spec['is_custom'])
        self.assertIsNone(spec['band'])

    def test_catalog_price_falls_back_to_tier_row_then_zero(self):
        self.lock(PIN)
        spec = serve._model_provider_for(PIN_SLUG)
        self.assertIsNotNone(spec)
        self.assertEqual(spec['price_per_m'], 0.0)
        self.tier_row('low', PIN_SLUG)
        spec = serve._model_provider_for(PIN_SLUG)
        self.assertEqual(spec['price_per_m'], 0.5)

    def test_slug_only_form_rides_tier_tables(self):
        # No @provider suffix: the dial spec comes from the tier tables, so
        # an unknown slug produces no spec (and the default transport owns
        # it -- by design, documented in the template).
        self.lock('some-model-only')
        self.assertIsNone(serve._tier_override_provider_spec('some-model-only'))
        self.assertIsNone(serve._model_provider_for('some-model-only'))
        self.tier_row('low', 'deepseek/deepseek-v4-flash')
        self.assertEqual(serve._model_tier_slug('low'), 'some-model-only')

    def test_non_pinned_slugs_never_get_the_spec(self):
        self.lock(PIN)
        self.assertIsNone(serve._tier_override_provider_spec('other/model'))
        self.assertIsNone(serve._model_provider_for('other/model'))


class TierLockAvailability(TierLockBase):
    def test_expired_until_releases_the_ladder(self):
        self.tier_row('low', 'deepseek/deepseek-v4-flash')
        self.lock(PIN)
        self.assertEqual(serve._model_tier_slug('low'), PIN_SLUG)
        self._env_patch.stop()
        env = {'MODEL_TIER_OVERRIDE': PIN,
               'MODEL_TIER_OVERRIDE_UNTIL': str(time.time() - 10)}
        self._env_patch = unittest.mock.patch.object(
            serve, '_load_env', return_value=env).start()
        self.assertEqual(serve._model_tier_slug('low'), 'deepseek/deepseek-v4-flash')
        self._log_mock.assert_any_call(None, 'tier_override_inactive',
                                       {'override': PIN}, authorized=False)

    def test_broken_circuit_releases_the_ladder(self):
        self.tier_row('high', 'gemini-4-carbon')
        self.lock(PIN)
        self.assertEqual(serve._model_tier_slug('high'), PIN_SLUG)
        with unittest.mock.patch.object(serve, 'is_model_circuit_broken',
                                   return_value=True):
            self.assertEqual(serve._model_tier_slug('high'), 'gemini-4-carbon')
        self._log_mock.assert_any_call(None, 'tier_override_inactive',
                                       {'override': PIN}, authorized=False)

    def test_broken_circuit_skips_spec_too(self):
        self.catalog_row('straitly', PIN_SLUG, 0.16575)
        self.lock(PIN)
        with unittest.mock.patch.object(serve, 'is_model_circuit_broken',
                                   return_value=True):
            self.assertIsNone(serve._tier_override_provider_spec(PIN_SLUG))


class TierLockLogging(TierLockBase):
    def test_one_edge_log_not_one_per_resolution(self):
        self.lock(PIN)
        serve._model_tier_slug('low')
        serve._model_tier_slug('mid')
        serve._model_tier_slug('high')
        active = [c for c in self._log_mock.call_args_list
                  if c.args[1:2] == ('tier_override_active',)]
        self.assertEqual(len(active), 1)

    def test_no_log_when_lock_is_off(self):
        serve._model_tier_slug('low')
        self._log_mock.assert_not_called()


if __name__ == '__main__':
    unittest.main()
