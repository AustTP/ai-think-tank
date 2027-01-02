"""The operator per-band tier lock (2026-12-17): MODEL_TIER_OVERRIDE_<BAND>
pins one band's paid pick to one slug for a bounded experiment, each band on
its own UNTIL clock. The lock must be invisible when unset, must not touch
the never-spends sublow band or the operator's own @provider:<band> pins,
must dial the named provider when the value carries one, must fall back to
the normal pick when the pinned model's circuit opens or the clock runs
out, and must NEVER serve a call the JEV tier gate escalated -- the gate's
point is a stronger model than the experiment pin. Everything runs against
a temp DB and a patched _load_env -- no real .env, no network, no real
breaker state.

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
        # The real operator config moved to five @provider band pins
        # (2027-01-02 Z.AI leg); these tests exercise the LOCK, so they run
        # against the operator config's historical shape: one deliberate
        # bounty pin only (test_operator_provider_pin_beats_the_lock reads
        # it), every other band unpinned.
        MODEL_PROVIDER_OVERRIDES={'default': None, 'tiers': {
            'bounty': {'model': 'deepseek/deepseek-v4.1-flash-1017'},
        }},
    )
    _MODULE_PATCHER.start()
    serve.init_db()


def tearDownModule():
    _MODULE_PATCHER.stop()
    shutil.rmtree(_MODULE_TMP_DIR, ignore_errors=True)


class TierLockBase(unittest.TestCase):
    def setUp(self):
        serve._TIER_OVERRIDE_LOG_STATE.clear()
        with serve._db() as conn:
            conn.execute('DELETE FROM model_tiers')
            conn.execute('DELETE FROM model_provider_catalog')
        self._env = {}
        self._env_patch = None
        self._env_patcher = unittest.mock.patch.object(
            serve, '_load_env', side_effect=lambda: dict(self._env))
        self._env_patcher.start()
        # Availability is the read-only breaker peek (2026-12-31): the
        # override consult runs on every _model_tier_slug call and must
        # never spend the HALF_OPEN probe slot that only a real dial may
        # spend -- the stateful check wedged pinned models forever once a
        # cooldown expired between consults.
        self._breaker_patch = unittest.mock.patch.object(
            serve, 'peek_model_circuit_broken', return_value=False)
        self._breaker_patch.start()
        self._log_patcher = unittest.mock.patch.object(serve, 'log_action')
        self._log_mock = self._log_patcher.start()

    def tearDown(self):
        # Stop ONLY this test's patches: patch.stopall() here also killed the
        # setUpModule patches after the first test, so every later test ran
        # against the real .env and the real operator config (harmless while
        # no band was pinned, silent breakage once the 2027-01-02 Z.AI pins
        # landed). Same isolation bug the free-pool suite fixed in its own
        # setUpModule comments.
        self._env_patcher.stop()
        self._breaker_patch.stop()
        self._log_patcher.stop()
        serve._TIER_OVERRIDE_LOG_STATE.clear()

    def tier_row(self, band, slug):
        with serve._db() as conn:
            conn.execute('INSERT INTO model_tiers (band, slug, name, price_per_m, '
                         'chosen_at) VALUES (?, ?, ?, ?, ?)',
                         (band, slug, slug, 0.5, time.time()))

    def catalog_row(self, provider, model_id, price):
        with serve._db() as conn:
            conn.execute(
                'INSERT INTO model_provider_catalog (provider, model_id, name, '
                'prompt_price, completion_price, price_per_m, last_seen) '
                'VALUES (?, ?, ?, ?, ?, ?, ?)',
                (provider, model_id, model_id, 0.0, 0.0, price, time.time()))


class TierLockApplies(TierLockBase):
    def test_each_pinned_band_resolves_to_its_pin(self):
        for band in ('low', 'mid', 'high', 'coding', 'vision'):
            self.tier_row(band, f'auto/{band}-pick')
        self._env.update({f'MODEL_TIER_OVERRIDE_{b.upper()}': PIN
                          for b in ('low', 'mid', 'high', 'coding', 'vision')})
        for band in ('low', 'mid', 'high', 'coding', 'vision'):
            self.assertEqual(serve._model_tier_slug(band), PIN_SLUG)

    def test_unpinned_bands_keep_their_own_pick(self):
        self.tier_row('mid', 'gpt-6.1-terra')
        self.tier_row('low', 'deepseek/deepseek-v4-flash')
        self._env['MODEL_TIER_OVERRIDE_LOW'] = PIN
        self.assertEqual(serve._model_tier_slug('mid'), 'gpt-6.1-terra')
        self.assertEqual(serve._model_tier_slug('low'), PIN_SLUG)

    def test_alias_recursion_reaches_the_pin(self):
        # MODEL_BAND_ALIASES maps 3d -> coding; the lock applies after the
        # alias hop so aliased bands are pinned too.
        self.tier_row('coding', 'claude-haiku-5-5')
        self._env['MODEL_TIER_OVERRIDE_CODING'] = PIN
        self.assertEqual(serve._model_tier_slug('3d'), PIN_SLUG)

    def test_unset_lock_leaves_the_ladder_alone(self):
        self.tier_row('low', 'deepseek/deepseek-v4-flash')
        self.assertEqual(serve._model_tier_slug('low'), 'deepseek/deepseek-v4-flash')
        self._log_mock.assert_not_called()

    def test_operator_provider_pin_beats_the_lock(self):
        # MODEL_PROVIDER_OVERRIDES pins the bounty band to @provider:bounty;
        # that is the operator's own deliberate pin and outranks the lock.
        self._env['MODEL_TIER_OVERRIDE_BOUNTY'] = PIN
        self.assertEqual(serve._model_tier_slug('bounty'), '@provider:bounty')

    def test_non_paid_bands_cannot_be_pinned(self):
        # sublow is absent from _OVERRIDE_BANDS by design: never spends.
        self._env['MODEL_TIER_OVERRIDE_SUBLOW'] = PIN
        self.assertIsNone(serve._tier_override_spec('sublow'))


class TierLockExemptions(TierLockBase):
    def test_sublow_never_spends(self):
        self.tier_row('sublow', 'inclusionai/ling-3.0-flash')
        for band in ('low', 'mid'):
            self._env[f'MODEL_TIER_OVERRIDE_{band.upper()}'] = PIN
        self.assertEqual(serve._slug_for_band('sublow'), 'inclusionai/ling-3.0-flash')

    def _gate(self, decision, confidence):
        return unittest.mock.Mock(return_value=(decision, confidence))

    def test_jev_high_escalation_dials_the_real_band(self):
        self.tier_row('high', 'gemini-4-carbon')
        self.tier_row('mid', 'gpt-6.1-terra')
        self.tier_row('low', 'deepseek/deepseek-v4-flash')
        for band in ('low', 'mid', 'high'):
            self._env[f'MODEL_TIER_OVERRIDE_{band.upper()}'] = PIN
        result = serve._resolve_model_tier(
            'plan the architecture of the module', best_effort=True,
            decider=self._gate('high', 0.95))
        self.assertEqual(result, 'gemini-4-carbon')

    def test_jev_mid_escalation_dials_the_real_band(self):
        self.tier_row('mid', 'gpt-6.1-terra')
        self.tier_row('low', 'deepseek/deepseek-v4-flash')
        for band in ('low', 'mid'):
            self._env[f'MODEL_TIER_OVERRIDE_{band.upper()}'] = PIN
        result = serve._resolve_model_tier(
            'synthesize the findings into a plan', best_effort=True,
            decider=self._gate('mid', 0.95))
        self.assertEqual(result, 'gpt-6.1-terra')

    def test_jev_fail_closed_low_keeps_the_pin(self):
        # The gate said no escalation: cheap-tier work by its own judgment,
        # so the experiment pin applies there.
        self.tier_row('low', 'deepseek/deepseek-v4-flash')
        self._env['MODEL_TIER_OVERRIDE_LOW'] = PIN
        result = serve._resolve_model_tier(
            'plan the architecture of the module', best_effort=True,
            decider=self._gate('low', 0.95))
        self.assertEqual(result, PIN_SLUG)


class TierLockDialing(TierLockBase):
    def test_provider_named_spec_dials_that_provider(self):
        self.catalog_row('straitly', PIN_SLUG, 0.16575)
        self._env['MODEL_TIER_OVERRIDE_LOW'] = PIN
        spec = serve._model_provider_for(PIN_SLUG)
        self.assertIsNotNone(spec)
        self.assertEqual(spec['base_url'], 'https://api.straitly.ai/v1/chat/completions')
        self.assertEqual(spec['api_key_env'], 'STRAITLY_API_KEY')
        self.assertEqual(spec['price_per_m'], 0.16575)
        self.assertTrue(spec['is_custom'])
        self.assertIsNone(spec['band'])

    def test_catalog_price_falls_back_to_tier_row_then_zero(self):
        self._env['MODEL_TIER_OVERRIDE_LOW'] = PIN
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
        self._env['MODEL_TIER_OVERRIDE_LOW'] = 'some-model-only'
        self.assertIsNone(serve._tier_override_provider_spec('some-model-only'))
        self.assertIsNone(serve._model_provider_for('some-model-only'))
        self.tier_row('low', 'deepseek/deepseek-v4-flash')
        self.assertEqual(serve._model_tier_slug('low'), 'some-model-only')

    def test_non_pinned_slugs_never_get_the_spec(self):
        self._env['MODEL_TIER_OVERRIDE_LOW'] = PIN
        self.assertIsNone(serve._tier_override_provider_spec('other/model'))
        self.assertIsNone(serve._model_provider_for('other/model'))


class TierLockAvailability(TierLockBase):
    def test_expired_until_releases_one_band_only(self):
        self.tier_row('low', 'deepseek/deepseek-v4-flash')
        self.tier_row('mid', 'gpt-6.1-terra')
        self._env.update({'MODEL_TIER_OVERRIDE_LOW': PIN,
                          'MODEL_TIER_OVERRIDE_MID': PIN})
        self.assertEqual(serve._model_tier_slug('low'), PIN_SLUG)  # engage low
        self._env['MODEL_TIER_OVERRIDE_UNTIL_LOW'] = str(time.time() - 10)
        self.assertEqual(serve._model_tier_slug('low'), 'deepseek/deepseek-v4-flash')
        self.assertEqual(serve._model_tier_slug('mid'), PIN_SLUG)
        self._log_mock.assert_any_call(None, 'tier_override_inactive',
                                       {'band': 'low', 'override': PIN},
                                       authorized=False)

    def test_broken_circuit_releases_that_band_only(self):
        # The breaker is per MODEL slug: high pins a different slug than mid,
        # so breaking high's model releases only high's band.
        self.tier_row('high', 'gemini-4-carbon')
        self.tier_row('mid', 'gpt-6.1-terra')
        self._env.update({'MODEL_TIER_OVERRIDE_HIGH': 'weaker/alt@straitly',
                          'MODEL_TIER_OVERRIDE_MID': PIN})
        self.assertEqual(serve._model_tier_slug('high'), 'weaker/alt')  # engage
        self._breaker_patch.stop()
        self._breaker_patch = unittest.mock.patch.object(
            serve, 'peek_model_circuit_broken',
            side_effect=lambda slug: slug == 'weaker/alt').start()
        self.assertEqual(serve._model_tier_slug('high'), 'gemini-4-carbon')
        self.assertEqual(serve._model_tier_slug('mid'), PIN_SLUG)
        self._log_mock.assert_any_call(None, 'tier_override_inactive',
                                       {'band': 'high', 'override': 'weaker/alt@straitly'},
                                       authorized=False)

    def test_shared_slug_breaks_both_bands_together(self):
        # Two bands pinned to the SAME slug share one circuit: it opens once
        # and both bands fall back together. That is the honest semantics --
        # the availability fact belongs to the model, not the band.
        self.tier_row('high', 'gemini-4-carbon')
        self.tier_row('mid', 'gpt-6.1-terra')
        self._env.update({'MODEL_TIER_OVERRIDE_HIGH': PIN,
                          'MODEL_TIER_OVERRIDE_MID': PIN})
        self.assertEqual(serve._model_tier_slug('high'), PIN_SLUG)
        self._breaker_patch.stop()
        self._breaker_patch = unittest.mock.patch.object(
            serve, 'peek_model_circuit_broken', return_value=True).start()
        self.assertEqual(serve._model_tier_slug('high'), 'gemini-4-carbon')
        self.assertEqual(serve._model_tier_slug('mid'), 'gpt-6.1-terra')


class TierLockLogging(TierLockBase):
    def test_one_edge_log_per_band_not_one_per_resolution(self):
        for band in ('low', 'mid'):
            self._env[f'MODEL_TIER_OVERRIDE_{band.upper()}'] = PIN
        serve._model_tier_slug('low')
        serve._model_tier_slug('mid')
        serve._model_tier_slug('low')
        serve._model_tier_slug('mid')
        active = [c for c in self._log_mock.call_args_list
                  if c.args[1:2] == ('tier_override_active',)]
        self.assertEqual(len(active), 2)

    def test_no_log_when_lock_is_off(self):
        serve._model_tier_slug('low')
        self._log_mock.assert_not_called()


class ReasoningBandSlugs(TierLockBase):
    def test_raw_rows_count_while_pinned(self):
        # With every band pinned to the same slug, the reasoning set must
        # still hold the RAW rows: a JEV-escalated call dials the raw band
        # and must keep capped reasoning.
        self.tier_row('high', 'gemini-4-carbon')
        self.tier_row('mid', 'gpt-6.1-terra')
        self.tier_row('coding', 'claude-haiku-5-5')
        for band in ('high', 'mid', 'coding'):
            self._env[f'MODEL_TIER_OVERRIDE_{band.upper()}'] = PIN
        slugs = serve._reasoning_band_slugs()
        self.assertIn('gemini-4-carbon', slugs)
        self.assertIn('gpt-6.1-terra', slugs)
        self.assertIn('claude-haiku-5-5', slugs)
        self.assertIn(PIN_SLUG, slugs)

    def test_none_rows_dropped(self):
        slugs = serve._reasoning_band_slugs()
        self.assertNotIn(None, slugs)


if __name__ == '__main__':
    unittest.main()
