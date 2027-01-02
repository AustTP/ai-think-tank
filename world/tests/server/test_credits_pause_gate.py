"""Credits-pause assignment gate (160__stale_work_step, 2026-12-18): the
gate holds new assignments only when the band's EFFECTIVE dial is dead --
a per-provider 402 leg on an unrelated provider (freepool-numes, bounty-
scoped) must not freeze the whole village while the pinned paid provider
serves calls fine. The freeze postmortem: the numes leg latched 2026-12-16
21:20, the pool's low endpoints went breaker-open, and the gate held every
assignment from 04:18 despite the operator's per-band tier lock making the
paid dial healthy."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402
import sim  # noqa: E402


def _gate(pause_any=True, route=None, slug='z-ai/glm-5.3-flash@straitly',
          pause_provider=False, circuit_broken=False):
    with mock.patch.object(serve, 'credits_pause_active_any',
                           return_value=pause_any), \
            mock.patch.object(serve, '_freepool_route_for_band',
                              return_value=route), \
            mock.patch.object(serve, '_model_tier_slug',
                              return_value=slug), \
            mock.patch.object(serve, 'credits_pause_active',
                              side_effect=lambda p: p == pause_provider), \
            mock.patch.object(serve, 'is_model_circuit_broken',
                              return_value=circuit_broken):
        return sim._credits_pause_blocks_assignment()


class CreditsPauseGateTests(unittest.TestCase):
    def test_no_pause_never_holds(self):
        self.assertFalse(_gate(pause_any=False, route=None))
        self.assertFalse(_gate(pause_any=False, route='@freepool:low:groq'))

    def test_free_route_available_never_holds(self):
        self.assertFalse(_gate(pause_any=True, route='@freepool:low:groq'))

    def test_capability_check_ignores_the_mode_gate(self):
        # The 2027-01-02 wedge (issue #174): under paid-first, the mode-gated
        # route call returns None while the paid leg is healthy -- by design
        # for ROUTING, but this gate needs CAPABILITY. The gate must call
        # with force=True so a latched provider pause cannot block all
        # assignment whenever paid-first is on and the pool is servable.
        seen = {}
        with mock.patch.object(serve, 'credits_pause_active_any',
                               return_value=True), \
                mock.patch.object(
                    serve, '_freepool_route_for_band',
                    side_effect=lambda band, force=False:
                        seen.update(band=band, force=force)
                        or '@freepool:low:groq'), \
                mock.patch.object(serve, '_model_tier_slug',
                                  return_value='@provider:low'):
            self.assertFalse(sim._credits_pause_blocks_assignment())
        self.assertTrue(seen.get('force'), 'gate must query capability '
                        '(force=True), not the mode-gated route')

    def test_pinned_healthy_paid_dial_does_not_hold(self):
        # The regression: numes leg latched, free route None, but the
        # operator's per-band lock dials a healthy paid provider.
        self.assertFalse(_gate(pause_any=True, route=None,
                               slug='z-ai/glm-5.3-flash@straitly'))

    def test_operator_provider_pin_does_not_hold(self):
        self.assertFalse(_gate(pause_any=True, route=None,
                               slug='@provider:low'))

    def test_latched_provider_leg_holds(self):
        self.assertTrue(_gate(pause_any=True, route=None,
                              slug='deepseek/deepseek-v4-flash@straitly',
                              pause_provider='straitly'))

    def test_openrouter_watchdog_leg_holds_plain_slug(self):
        self.assertTrue(_gate(pause_any=True, route=None,
                              slug='deepseek/deepseek-v4-flash',
                              pause_provider='openrouter'))

    def test_broken_circuit_holds(self):
        self.assertTrue(_gate(pause_any=True, route=None, circuit_broken=True))

    def test_resolver_failure_fails_open(self):
        # The gate is a guard, not a lock: any failure reading the dial
        # fails OPEN (dispatch proceeds), the same contract as the RSS
        # guard -- a guard that blocks dispatch forever on a missing read
        # would silently freeze the tank, which is strictly worse.
        with mock.patch.object(serve, 'credits_pause_active_any',
                               return_value=True), \
                mock.patch.object(serve, '_freepool_route_for_band',
                                  return_value=None), \
                mock.patch.object(serve, '_model_tier_slug',
                                  side_effect=RuntimeError('db down')):
            self.assertFalse(
                sim._credits_pause_blocks_assignment())


if __name__ == '__main__':
    unittest.main()
