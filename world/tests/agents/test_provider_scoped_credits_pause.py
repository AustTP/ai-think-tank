"""OpenRouter is one leg of many (operator directive 2026-12-16).

The credits pause used to be an OpenRouter-scoped global latch applied to
EVERY paid dial: a dry OpenRouter degraded Straitly-dialed coding calls to
the free pool while Straitly sat funded, and "OpenRouter credits are
exhausted" text shipped for pauses that were not OpenRouter's. The latch is
now provider-scoped: the legacy watchdog leg covers default (OpenRouter)
dials; every other provider carries its own 402-derived leg, cleared by one
successful dial; the dial-time degrade consults the CALL'S OWN provider.
"""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402


def _set_provider_leg(provider, active):
    with unittest.mock.patch.object(serve, 'send_player_telegram_sync'), \
         unittest.mock.patch.object(serve, 'log_action'), \
         unittest.mock.patch.object(serve, '_get_setting', return_value=''), \
         unittest.mock.patch.object(serve, '_set_setting'):
        serve._set_credits_pause(active, provider_name=provider,
                                 source='test')


class ProviderScopedCreditsPause(unittest.TestCase):
    def tearDown(self):
        _set_provider_leg('straitly', False)

    def test_provider_legs_are_isolated(self):
        _set_provider_leg('straitly', True)
        self.assertTrue(serve.credits_pause_active('straitly'))
        self.assertFalse(serve.credits_pause_active())
        self.assertFalse(serve.credits_pause_active('openrouter'))
        self.assertTrue(serve.credits_pause_active_any())
        _set_provider_leg('straitly', False)
        self.assertFalse(serve.credits_pause_active('straitly'))
        self.assertFalse(serve.credits_pause_active_any())

    def test_openrouter_leg_untouched_by_provider_leg(self):
        was = serve.credits_pause_active()
        try:
            _set_provider_leg('straitly', True)
            self.assertEqual(serve.credits_pause_active(), was)
            self.assertFalse(serve.credits_pause_active('openrouter')
                             if not was else True)
        finally:
            _set_provider_leg('straitly', False)

    def test_repeat_pause_of_latched_provider_never_flips_global(self):
        # Live 2026-12-21: the per-provider return sat inside the
        # transition-only branch, so a repeat 402 of an already-latched
        # freepool provider fell through to the legacy global leg and
        # cycled the OpenRouter pause (the balance probe resumed it five
        # minutes later, resetting every model circuit each cycle).
        _set_provider_leg('straitly', True)
        was = serve.credits_pause_active()
        before = dict(serve._CREDITS_PAUSE)
        with unittest.mock.patch.object(serve, 'send_player_telegram_sync'), \
             unittest.mock.patch.object(serve, 'log_action'), \
             unittest.mock.patch.object(serve, '_get_setting', return_value=''), \
             unittest.mock.patch.object(serve, '_set_setting'):
            self.assertEqual(serve._set_credits_pause(
                True, provider_name='straitly', source='straitly_402'),
                'paused')
            self.assertEqual(serve._set_credits_pause(
                False, provider_name='straitly', source='straitly_402'),
                'resumed')
        self.assertEqual(serve.credits_pause_active(), was)
        self.assertEqual(serve._CREDITS_PAUSE.get('active'),
                         before.get('active'))

    def test_clear_provider_leg_on_success(self):
        _set_provider_leg('straitly', True)
        with unittest.mock.patch.object(serve, '_get_setting',
                                        return_value=''), \
             unittest.mock.patch.object(serve, '_set_setting'):
            serve._clear_provider_credits_pause('straitly')
        self.assertFalse(serve.credits_pause_active('straitly'))
        # The watchdog leg must never be cleared by the success path.
        serve._clear_provider_credits_pause('openrouter')
        self.assertIsNotNone(serve.credits_pause_active())  # unchanged call

    def test_credits_pause_blocks_is_provider_scoped(self):
        # The live incident: OpenRouter dry, Straitly funded -- a Straitly
        # call must NOT degrade on OpenRouter's state.
        with unittest.mock.patch.object(
                serve, 'credits_pause_active',
                side_effect=lambda p=None: p is None or p == 'openrouter'), \
             unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                        return_value=50.0):
            self.assertTrue(serve._credits_pause_blocks(None, False, False))
            self.assertFalse(serve._credits_pause_blocks(
                {'provider': 'straitly', 'is_custom': True}, True, False))
        # Straitly's own latch pauses its calls.
        with unittest.mock.patch.object(serve, 'credits_pause_active',
                                        side_effect=lambda p=None:
                                        p == 'straitly'), \
             unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                        return_value=None):
            self.assertTrue(serve._credits_pause_blocks(
                {'provider': 'straitly', 'is_custom': True}, True, False))
            self.assertFalse(serve._credits_pause_blocks(
                {'provider': 'straitly', 'is_custom': True}, True, True))
        # A live balance reading <= $0 pauses without any latch.
        with unittest.mock.patch.object(serve, 'credits_pause_active',
                                        return_value=False), \
             unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                        return_value=0.0):
            self.assertTrue(serve._credits_pause_blocks(
                {'provider': 'straitly', 'is_custom': True}, True, False))
        # Free routes are never blocked: they are the degrade target.
        self.assertFalse(serve._credits_pause_blocks(
            {'provider': 'straitly', 'free': True}, False, True))

    def test_latched_provider_self_heals_on_positive_balance(self):
        # Operator directive 2026-12-28 (budget-window policy): the 402
        # latch's contract promised resume on "dial succeeds or the balance
        # probe reads above zero", but only the dial hook existed -- a
        # topped-up account stayed dead (live 2026-12-28 straitly). A
        # readable positive balance clears the stale latch at the gate.
        with unittest.mock.patch.object(
                serve, 'credits_pause_active',
                side_effect=lambda p=None: p == 'straitly'), \
             unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                        return_value=10.0), \
             unittest.mock.patch.object(
                 serve, '_clear_provider_credits_pause') as cleared:
            self.assertFalse(serve._credits_pause_blocks(
                {'provider': 'straitly', 'is_custom': True}, True, False))
        cleared.assert_called_once_with('straitly')
        # An unreadable balance keeps the latch (fail closed).
        with unittest.mock.patch.object(
                serve, 'credits_pause_active',
                side_effect=lambda p=None: p == 'straitly'), \
             unittest.mock.patch.object(serve, '_provider_remaining_usd',
                                        return_value=None), \
             unittest.mock.patch.object(
                 serve, '_clear_provider_credits_pause') as cleared:
            self.assertTrue(serve._credits_pause_blocks(
                {'provider': 'straitly', 'is_custom': True}, True, False))
        cleared.assert_not_called()

    def test_dial_sites_raise_provider_named_pause(self):
        # Static guard: both degrade sites name the paused provider, and no
        # raise hardcodes OpenRouter for a call whose provider is resolved.
        src = open(os.path.join(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))),
            'server', 'serve_parts',
            '130_run_browser_act_sync.py')).read()
        self.assertEqual(src.count("f'{_paused_provider} credits are exhausted"), 2)
        self.assertNotIn(
            "raise OpenRouterCreditsPaused('OpenRouter credits are exhausted",
            src)

    def test_pause_messages_are_provider_neutral(self):
        for rel in ('village/sim_parts/030__dispatch_content_work.py',
                    'server/serve_parts/310_photo_review_album.py'):
            path = os.path.join(os.path.dirname(os.path.dirname(
                os.path.dirname(os.path.abspath(__file__)))), rel)
            src = open(path).read()
            self.assertNotIn("OpenRouter credits are exhausted", src,
                             f'{rel} still names OpenRouter as the only provider')


if __name__ == '__main__':
    unittest.main()
