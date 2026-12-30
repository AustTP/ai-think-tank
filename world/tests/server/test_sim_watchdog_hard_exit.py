"""Sim-watchdog hard-exit escalation (operator, 2026-12-30): when a stale
episode survives the hard-exit staleness cap AND at least 3 recycles, the
watchdog exits the process so systemd's Restart=always brings the tank back
with clean threads -- nothing in-process can cancel a to_thread pass wedged
on a DB link (live 2026-12-30 19:15-19:32)."""
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-watchdog-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
        LIBRARY_DIR=os.path.join(_TMP, 'library'),
        PASSPORT_PATH=os.path.join(_TMP, 'library', '.passport.json'),
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


class HardExitTests(unittest.TestCase):
    def setUp(self):
        self._exits = []
        self._cm = unittest.mock.patch.object(
            serve, '_sim_watchdog_exit',
            side_effect=lambda code=70: self._exits.append(code))
        self._cm.start()
        self._testmode = unittest.mock.patch.object(
            serve, '_state_io_test_mode', return_value=False)
        self._testmode.start()
        self._notify = unittest.mock.patch.object(
            serve, 'send_player_telegram_sync', lambda *a, **k: None)
        self._notify.start()
        self._restarts = serve._SIM_WATCHDOG_RESTARTS
        serve._SIM_WATCHDOG_RESTARTS = 0

    def tearDown(self):
        serve._SIM_WATCHDOG_RESTARTS = self._restarts
        self._cm.stop()
        self._testmode.stop()
        self._notify.stop()

    def test_below_the_recycle_threshold_never_exits(self):
        self.assertFalse(serve._sim_watchdog_maybe_hard_exit('stale', gap_s=5000))
        self.assertEqual(self._exits, [])

    def test_below_the_staleness_cap_never_exits(self):
        serve._SIM_WATCHDOG_RESTARTS = 3
        self.assertFalse(serve._sim_watchdog_maybe_hard_exit('stale', gap_s=300))
        self.assertEqual(self._exits, [])

    def test_survived_episode_exits_for_systemd_restart(self):
        serve._SIM_WATCHDOG_RESTARTS = 3
        self.assertTrue(serve._sim_watchdog_maybe_hard_exit('stale', gap_s=950))
        self.assertEqual(self._exits, [70])

    def test_error_storm_needs_the_recycle_threshold_only(self):
        serve._SIM_WATCHDOG_RESTARTS = 3
        self.assertTrue(serve._sim_watchdog_maybe_hard_exit('error-storm'))
        self.assertEqual(self._exits, [70])


if __name__ == '__main__':
    unittest.main()
