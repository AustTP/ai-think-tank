"""Circuit-breaker peek + freepool readiness recovery (2026-12-25 live incident).

The JEV decisions chain went permanently empty: the JEV lane hit its monthly
cap (paid slugs dropped), the only survivor was the freepool route, and every
free-pool circuit had latched HALF_OPEN probing=True via readiness polls that
never dialed. Three guards are pinned here:

  * peek_model_circuit_broken is a pure read -- a readiness poll can no
    longer consume the half-open probe slot that only a real dial may spend.
  * _freepool_ready uses the peek, so an expired-cooldown endpoint becomes
    pickable again without latching state.
  * the tier-refresh auto-failover does NOT swap away a @freepool decision
    slug whose endpoint is merely circuit-broken (transient): only a stale
    pin (model vanished from the provider's listing) justifies the swap.
    Live regression: the failover rewrote jev_model to a paid slug the spend
    gates were actively dropping, leaving the chain empty for hours.
"""
import asyncio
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
    _TMP = tempfile.mkdtemp(prefix='tt-freepool-peek-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'peek.db'),
        THINK_TANK_DIR=_TMP,
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


def _break(slug, cooldown_s=900.0):
    serve._model_circuit_state[slug] = {
        'consecutive_failures': 3, 'open_until': time.time() + cooldown_s,
        'probing': False}


def _state_of(slug):
    return serve._model_circuit_state.get(slug)


class TestPeekModelCircuitBroken(unittest.TestCase):
    def setUp(self):
        serve._model_circuit_state.clear()

    def tearDown(self):
        serve._model_circuit_state.clear()

    def test_closed_circuit_reads_false(self):
        self.assertFalse(serve.peek_model_circuit_broken('m/never-seen'))
        self.assertIsNone(_state_of('m/never-seen'))

    def test_open_cooldown_reads_true(self):
        _break('x/y', cooldown_s=60.0)
        self.assertTrue(serve.peek_model_circuit_broken('x/y'))

    def test_expired_cooldown_reads_false_and_never_latches_probe(self):
        _break('x/y', cooldown_s=-1.0)
        for _ in range(5):
            self.assertFalse(serve.peek_model_circuit_broken('x/y'))
        self.assertFalse(_state_of('x/y').get('probing'))
        # The dial-path check still sees a free probe slot after any number
        # of peeks: exactly the latch the incident proved.
        self.assertFalse(serve.is_model_circuit_broken('x/y'))
        self.assertTrue(_state_of('x/y').get('probing'))

    def test_probe_in_flight_after_expiry_is_not_reported_open(self):
        # Peek's contract is cooldown-only: once the cooldown elapses the
        # endpoint is pickable again even while a dial-path probe is in
        # flight; the second ride-along is the dial path's own guard. Peek
        # must also never CLEAR someone else's in-flight probe.
        _break('x/y', cooldown_s=-1.0)
        _state_of('x/y')['probing'] = True
        self.assertFalse(serve.peek_model_circuit_broken('x/y'))
        self.assertTrue(_state_of('x/y').get('probing'))


def _cfg(ep_name='epx', service='numes'):
    return {'mode': 'free-first', 'bands': ['low'],
            'endpoints': [{'name': ep_name, 'service': service,
                           'api_key_env': 'NUMES_API_KEY',
                           'pool_key': 'pk1', 'rpm': 10, 'tpm': 0,
                           'rpd': 100}]}


class TestFreepoolReadyUsesPeek(unittest.TestCase):
    def setUp(self):
        serve._model_circuit_state.clear()
        for key in ('rpm', 'rpd', 'tpm', 'cooldown'):
            serve._free_pool_state[key] = {}
        serve._freepool_health_state['loaded'] = True
        serve._freepool_health_state['endpoints'] = {}
        self._patches = [
            unittest.mock.patch.object(serve, '_freepool_service_blocked',
                                       return_value=None),
            unittest.mock.patch.object(serve, '_api_key_is_broken',
                                       return_value=False),
            unittest.mock.patch.object(
                serve, '_load_env',
                return_value={'NUMES_API_KEY': 'k'}),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        serve._model_circuit_state.clear()
        for key in ('rpm', 'rpd', 'tpm', 'cooldown'):
            serve._free_pool_state[key] = {}

    def test_expired_cooldown_circuit_is_pickable_without_latching(self):
        slug = '@freepool:low:epx'
        _break(slug, cooldown_s=-1.0)
        ep = _cfg()['endpoints'][0]
        self.assertTrue(serve._freepool_ready(ep, 'low'))
        # The readiness poll spent NO probe slot: a later dial still gets it.
        self.assertFalse(_state_of(slug).get('probing'))

    def test_open_cooldown_circuit_still_excluded(self):
        slug = '@freepool:low:epx'
        _break(slug, cooldown_s=60.0)
        ep = _cfg()['endpoints'][0]
        self.assertFalse(serve._freepool_ready(ep, 'low'))

    def test_reason_reports_circuit_open(self):
        slug = '@freepool:low:epx'
        _break(slug, cooldown_s=60.0)
        ep = _cfg()['endpoints'][0]
        self.assertEqual(
            serve._freepool_not_ready_reason(ep, 'low'), 'circuit-open')

    def test_reason_reports_cooldown_and_ready_is_none(self):
        ep = _cfg()['endpoints'][0]
        serve._free_pool_state['cooldown']['epx'] = time.time() + 30.0
        self.assertEqual(
            serve._freepool_not_ready_reason(ep, 'low'), 'cooldown')
        serve._free_pool_state['cooldown'].pop('epx')
        self.assertIsNone(serve._freepool_not_ready_reason(ep, 'low'))

    def test_reason_reports_missing_key(self):
        ep = _cfg()['endpoints'][0]
        with unittest.mock.patch.object(serve, '_load_env',
                                        return_value={}):
            self.assertEqual(
                serve._freepool_not_ready_reason(ep, 'low'),
                'missing-key:NUMES_API_KEY')


class TestAutoFailoverSparesTransientFreepool(unittest.TestCase):
    def setUp(self):
        serve._freepool_health_state['loaded'] = True
        serve._freepool_health_state['endpoints'] = {}

    def tearDown(self):
        serve._freepool_health_state['endpoints'] = {}

    def _run(self, fresh, verify_calls):
        def _fake_verify(model_id):
            verify_calls.append(model_id)
            return False

        with unittest.mock.patch.object(
                serve, '_jev_model',
                return_value='@freepool:low:epx'), \
            unittest.mock.patch.object(
                serve, '_verify_decision_model_works_sync',
                side_effect=_fake_verify), \
            unittest.mock.patch.object(
                serve, '_decision_model_chain',
                return_value=[]), \
            unittest.mock.patch.object(
                serve, '_set_setting',
                side_effect=self._record_set), \
            unittest.mock.patch.object(
                serve, 'log_action',
                side_effect=self._record_log):
            asyncio.run(serve._auto_failover_jev_if_gone(fresh, 'theo'))

    def setUpRecorder(self):
        self.written = []
        self.logged = []

    def _record_set(self, key, value):
        self.written.append((key, value))

    def _record_log(self, *a, **k):
        self.logged.append(a)

    def test_transient_breaker_does_not_swap(self):
        self.setUpRecorder()
        serve._freepool_health_state['endpoints']['epx'] = {'stale': False}
        self._run({'high': {'id': 'paid/high'}}, [])
        self.assertEqual(self.written, [])
        self.assertEqual(self.logged, [])

    def test_stale_pin_still_fails_over(self):
        self.setUpRecorder()
        serve._freepool_health_state['endpoints']['epx'] = {'stale': True}
        self._run({'high': {'id': 'paid/high'}}, ['@freepool:low:epx'])
        self.assertEqual(self.written, [('jev_model', 'paid/high')])
        self.assertEqual(len(self.logged), 1)


if __name__ == '__main__':
    unittest.main()
