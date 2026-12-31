"""Provider 402-latch fixes (2026-12-31 live incident).

The tank stalled for hours on a dry provider while every gate claimed it
was fine. Four bugs pinned here:

  * the tool-loop transport (_post_openrouter_raw) owed the same
    custom-402 block as the plain call: a pivoted dry-leg dial through
    hybrid_mode's plan/decide steps set NO latch, queued NO tier recheck,
    and the pivot re-landed on the same dry leg thousands of times.
  * _leg_has_budget never consulted the 402 latch: a balance-less
    provider (no credits endpoint) always read as funded, so the pivot
    picked it first.
  * the 402 latch for a balance-less provider could only clear through a
    successful dial that the latch itself blocked. The latch now carries
    a `since` timestamp and expires after _PROVIDER_LATCH_TTL_S: the next
    dial or pivot probes the provider once, and a fresh 402 re-arms it.
  * non-dial breaker consults (tier override availability, or-free
    picker) used the stateful is_model_circuit_broken and latched the
    HALF_OPEN probe slot on the first consult after a cooldown expired,
    wedging the model's recovery forever (only a real dial clears
    `probing`, and no dial ever got through).

Run:
  cd <world dir>
  python3 -m pytest tests/server/test_provider_latch_reprobe.py -q
"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import unittest.mock
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import serve  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-latch-reprobe-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'latch.db'),
        THINK_TANK_DIR=_TMP,
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


class TestLatchTtl(unittest.TestCase):
    """The bounded re-probe window on the provider-scoped 402 latch."""

    def setUp(self):
        serve._CREDITS_PAUSE_BY_PROVIDER.clear()
        serve._CREDITS_STATE_SEEDED = True  # keep seeding off the test DB
        serve._CREDITS_PAUSE['active'] = False

    def tearDown(self):
        serve._CREDITS_PAUSE_BY_PROVIDER.clear()
        serve._CREDITS_STATE_SEEDED = False
        serve._CREDITS_PAUSE['active'] = False

    def test_live_latch_active_before_ttl(self):
        serve._CREDITS_PAUSE_BY_PROVIDER['explabs'] = {'since': time.time()}
        self.assertTrue(serve.credits_pause_active('explabs'))

    def test_latch_expires_after_ttl(self):
        serve._CREDITS_PAUSE_BY_PROVIDER['explabs'] = {
            'since': time.time() - (serve._PROVIDER_LATCH_TTL_S + 60.0)}
        self.assertFalse(serve.credits_pause_active('explabs'))

    def test_legacy_plain_true_entry_stays_active(self):
        serve._CREDITS_PAUSE_BY_PROVIDER['martllm'] = True
        self.assertTrue(serve.credits_pause_active('martllm'))

    def test_seeding_normalizes_legacy_plain_true(self):
        serve._CREDITS_STATE_SEEDED = False
        serve._CREDITS_PAUSE_BY_PROVIDER.clear()
        blob = json.dumps({'active': False,
                           'byProvider': {'freepool-nous': True}})
        with unittest.mock.patch.object(serve, '_get_setting',
                                        return_value=blob):
            self.assertTrue(serve.credits_pause_active('freepool-nous'))
        entry = serve._CREDITS_PAUSE_BY_PROVIDER['freepool-nous']
        self.assertIsInstance(entry, dict)
        self.assertLessEqual(time.time() - entry['since'], 60.0)

    def test_set_credits_pause_stores_since(self):
        writes = {}

        def _fake_set(_key, raw):
            writes['blob'] = raw

        with unittest.mock.patch.object(serve, 'send_player_telegram_sync'), \
                unittest.mock.patch.object(serve, '_get_setting',
                                           return_value=''), \
                unittest.mock.patch.object(serve, '_set_setting',
                                           side_effect=_fake_set):
            serve._set_credits_pause(True, provider_name='explabs',
                                     source='explabs_402')
        try:
            entry = serve._CREDITS_PAUSE_BY_PROVIDER['explabs']
            self.assertIsInstance(entry, dict)
            self.assertLessEqual(time.time() - entry['since'], 60.0)
            blob = json.loads(writes['blob'])
            self.assertIsInstance(blob['byProvider']['explabs'], dict)
        finally:
            serve._set_credits_pause(False, provider_name='explabs',
                                     source='test')

    def test_active_any_reflects_expiry(self):
        serve._CREDITS_PAUSE_BY_PROVIDER['explabs'] = {
            'since': time.time() - (serve._PROVIDER_LATCH_TTL_S + 60.0)}
        self.assertFalse(serve.credits_pause_active_any())
        serve._CREDITS_PAUSE_BY_PROVIDER['explabs'] = {'since': time.time()}
        self.assertTrue(serve.credits_pause_active_any())

    def test_clear_still_works_on_dict_entry(self):
        serve._CREDITS_PAUSE_BY_PROVIDER['explabs'] = {'since': time.time()}
        serve._clear_provider_credits_pause('explabs')
        self.assertFalse(serve.credits_pause_active('explabs'))


class TestPivotLatches(unittest.TestCase):
    """_leg_has_budget reads the 402 latch (the pivot's budget gate)."""

    def setUp(self):
        serve._CREDITS_PAUSE_BY_PROVIDER.clear()
        serve._CREDITS_STATE_SEEDED = True
        serve._PROVIDER_BUDGET_CACHE.clear()

    def tearDown(self):
        serve._CREDITS_PAUSE_BY_PROVIDER.clear()
        serve._CREDITS_STATE_SEEDED = False
        serve._PROVIDER_BUDGET_CACHE.clear()

    def _budget_patches(self):
        return unittest.mock.patch.multiple(
            serve,
            _provider_cap_exceeded=unittest.mock.MagicMock(return_value=False),
            _model_pool_cap_exceeded=unittest.mock.MagicMock(return_value=False),
            _provider_remaining_usd=unittest.mock.MagicMock(return_value=None),
        )

    def test_latched_leg_has_no_budget(self):
        serve._CREDITS_PAUSE_BY_PROVIDER['explabs'] = {'since': time.time()}
        with self._budget_patches():
            self.assertFalse(serve._leg_has_budget('explabs'))

    def test_expired_latch_restores_budget(self):
        serve._CREDITS_PAUSE_BY_PROVIDER['explabs'] = {
            'since': time.time() - (serve._PROVIDER_LATCH_TTL_S + 60.0)}
        with self._budget_patches():
            self.assertTrue(serve._leg_has_budget('explabs'))

    def test_unlatched_balanceless_leg_keeps_fails_open(self):
        with self._budget_patches():
            self.assertTrue(serve._leg_has_budget('explabs'))


class TestToolLoop402Latch(unittest.TestCase):
    """_post_openrouter_raw owes the custom-402 block the plain call has."""

    def setUp(self):
        serve._CREDITS_PAUSE_BY_PROVIDER.clear()
        serve._CREDITS_STATE_SEEDED = True
        serve._model_circuit_state.clear()

    def tearDown(self):
        serve._CREDITS_PAUSE_BY_PROVIDER.clear()
        serve._CREDITS_STATE_SEEDED = False
        serve._model_circuit_state.clear()

    def _http_error(self, code):
        return urllib.error.HTTPError(
            'https://example.invalid/v1/chat/completions', code,
            'error', {}, None)

    def _run_raw(self, provider_spec, code, patches):
        patches.setdefault('_free_pool_fallback_slugs',
                           unittest.mock.MagicMock(return_value=[]))
        patches.setdefault('_low_paid_blocked',
                           unittest.mock.MagicMock(return_value=None))
        patches.setdefault('_leg_pivot_provider',
                           unittest.mock.MagicMock(return_value=None))
        patches.setdefault('_note_api_key_failure',
                           unittest.mock.MagicMock())
        patches.setdefault('_free_ladder_note_slug',
                           unittest.mock.MagicMock())
        patches.setdefault('_note_api_key_success',
                           unittest.mock.MagicMock())
        with unittest.mock.patch.multiple(serve, **patches):
            with self.assertRaises(urllib.error.HTTPError):
                serve._post_openrouter_raw(
                    'some/model', [{'role': 'user', 'content': 'hi'}],
                    max_tokens=16)

    def test_custom_402_sets_provider_latch(self):
        set_pause = unittest.mock.MagicMock()
        ban = unittest.mock.MagicMock()
        requeue = unittest.mock.MagicMock()
        spec = {'provider': 'explabs', 'is_custom': True, 'free': False,
                'base_url': 'https://example.invalid/v1/chat/completions',
                'api_key_env': 'EXPLABS_API_KEY', 'price_per_m': 0.0}
        self._run_raw(spec, 402, {
            '_model_provider_for': unittest.mock.MagicMock(return_value=spec),
            '_openrouter_chat_post': unittest.mock.MagicMock(
                side_effect=self._http_error(402)),
            '_set_credits_pause': set_pause,
            '_note_provider_credits_banned': ban,
            '_queue_tier_recheck_for_provider': requeue,
        })
        set_pause.assert_called_once()
        self.assertEqual(set_pause.call_args.kwargs.get('provider_name'),
                         'explabs')
        ban.assert_called_once_with('explabs')
        requeue.assert_called_once()
        self.assertEqual(requeue.call_args.args[0], 'explabs')

    def test_default_transport_402_sets_watchdog_leg(self):
        set_pause = unittest.mock.MagicMock()
        ban = unittest.mock.MagicMock()
        requeue = unittest.mock.MagicMock()
        self._run_raw(None, 402, {
            '_model_provider_for': unittest.mock.MagicMock(return_value=None),
            '_openrouter_chat_post': unittest.mock.MagicMock(
                side_effect=self._http_error(402)),
            '_set_credits_pause': set_pause,
            '_note_provider_credits_banned': ban,
            '_queue_tier_recheck_for_provider': requeue,
        })
        set_pause.assert_called_once()
        self.assertIsNone(set_pause.call_args.kwargs.get('provider_name'))
        self.assertEqual(set_pause.call_args.kwargs.get('source'),
                         'openrouter_402')
        ban.assert_not_called()
        requeue.assert_not_called()

    def test_non_402_does_not_touch_the_latch(self):
        set_pause = unittest.mock.MagicMock()
        spec = {'provider': 'explabs', 'is_custom': True, 'free': False,
                'base_url': 'https://example.invalid/v1/chat/completions',
                'api_key_env': 'EXPLABS_API_KEY', 'price_per_m': 0.0}
        self._run_raw(spec, 500, {
            '_model_provider_for': unittest.mock.MagicMock(return_value=spec),
            '_openrouter_chat_post': unittest.mock.MagicMock(
                side_effect=self._http_error(500)),
            '_set_credits_pause': set_pause,
            '_note_provider_credits_banned': unittest.mock.MagicMock(),
            '_queue_tier_recheck_for_provider': unittest.mock.MagicMock(),
        })
        set_pause.assert_not_called()


class TestTierOverrideCircuitPeek(unittest.TestCase):
    """The tier override's availability check must not eat the probe slot."""

    def setUp(self):
        serve._model_circuit_state.clear()
        serve._TIER_OVERRIDE_LOG_STATE.clear()

    def tearDown(self):
        serve._model_circuit_state.clear()
        serve._TIER_OVERRIDE_LOG_STATE.clear()

    _ENV = {'MODEL_TIER_OVERRIDE_LOW': 'pin/model-x'}

    def _spec_patches(self):
        return unittest.mock.patch.multiple(
            serve, _load_env=unittest.mock.MagicMock(return_value=dict(self._ENV)))

    def _expired(self, slug):
        serve._model_circuit_state[slug] = {
            'consecutive_failures': 3, 'open_until': time.time() - 1.0,
            'probing': False}

    def _open(self, slug):
        serve._model_circuit_state[slug] = {
            'consecutive_failures': 3, 'open_until': time.time() + 120.0,
            'probing': False}

    def test_expired_circuit_keeps_override_and_spends_no_slot(self):
        self._expired('pin/model-x')
        with self._spec_patches():
            spec = serve._tier_override_spec('low')
        self.assertIsNotNone(spec)
        self.assertEqual(spec['slug'], 'pin/model-x')
        # The consult spent NO probe slot: a later real dial still gets it.
        self.assertFalse(serve._model_circuit_state['pin/model-x']['probing'])
        self.assertFalse(serve.is_model_circuit_broken('pin/model-x'))

    def test_open_circuit_disengages_override(self):
        self._open('pin/model-x')
        with self._spec_patches():
            self.assertIsNone(serve._tier_override_spec('low'))


if __name__ == '__main__':
    unittest.main()
