"""Fleet alert routing (80k redesign S3 slice 2, serve part 204).

The loop watches the fleet with the SAME per-tenant health computation
as the dashboard (203) and pushes a tenant-tagged alert on transitions
into bad states: ok -> stale-heartbeat (warning) / over-budget
(critical) / no-container (warning); recovery is dashboard-only. Routes
are per tenant via FLEET_ALERT_ROUTE_<VID>; 'off' silences. Disabled
transitions are never alerted (the operator made that change).
"""
import asyncio
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402

_REGISTRY_COLS = ('id TEXT PRIMARY KEY, name TEXT, api_base TEXT,'
                  ' created_at REAL, last_heartbeat_at REAL,'
                  ' last_status TEXT, launchd_label TEXT, db_url TEXT,'
                  ' disabled TEXT')

_NOW = serve._time.time()


def _insert_sql(vid, hb, disabled=None, db_url='postgres://x'):
    return ('INSERT INTO villages_registry (id, name, api_base,'
            ' created_at, last_heartbeat_at, last_status, disabled,'
            ' db_url) VALUES (?, ?, ?, 1, ?, ?, ?, ?)',
            (vid, vid, f'http://h/{vid}', hb, None, disabled, db_url))


class _Harness(unittest.TestCase):
    def setUp(self):
        serve._FLEET_ALERT_STATE.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db_file = os.path.join(self.tmp.name, 'fleet.db')
        conn = sqlite3.connect(db_file)
        conn.execute(f'CREATE TABLE IF NOT EXISTS villages_registry'
                     f' ({_REGISTRY_COLS})')
        conn.execute('CREATE TABLE IF NOT EXISTS health_alerts ('
                     ' category TEXT, severity TEXT, message TEXT,'
                     ' ts REAL)')
        conn.commit()
        self.conn = conn
        self.addCleanup(conn.close)
        self.pushed = []
        for patch in [
                mock.patch.object(serve, 'DB_PATH', db_file),
                mock.patch.object(serve, '_load_env', create=True,
                                  return_value={}),
                mock.patch.object(serve, '_pilot_customers_view',
                                  create=True, return_value=[]),
                mock.patch.object(serve, '_container_exists',
                                  create=True, return_value=True),
                mock.patch.object(serve, '_village_env_dir',
                                  create=True,
                                  return_value=self.tmp.name),
                mock.patch.object(serve, '_send_player_email_sync',
                                  create=True,
                                  side_effect=lambda s, b:
                                  self.pushed.append(('email', s))),
                mock.patch.object(serve, 'send_player_telegram_sync',
                                  create=True,
                                  side_effect=lambda s, b:
                                  self.pushed.append(('telegram', s))),
        ]:
            patch.start()
            self.addCleanup(patch.stop)
        serve._ensure_village_registry_table()

    def tearDown(self):
        serve._FLEET_ALERT_STATE.clear()

    def _insert(self, vid, hb, disabled=None, db_url='postgres://x'):
        sql, params = _insert_sql(vid, hb, disabled, db_url)
        self.conn.execute(sql.replace('INSERT INTO', 'INSERT OR REPLACE INTO'),
                          params)
        self.conn.commit()

    def _tick(self):
        return serve._fleet_alert_tick()

    def _alerts(self):
        self.conn.commit()
        return self.conn.execute(
            'SELECT category, severity, message FROM health_alerts'
            ' ORDER BY ts').fetchall()


class TransitionTests(_Harness):
    def test_first_observation_baselines_silently(self):
        self._insert('pd', _NOW - 10)
        self.assertEqual(self._tick(), [])
        self.assertEqual(self.pushed, [])
        self.assertEqual(self._alerts(), [])
        self.assertEqual(serve._FLEET_ALERT_STATE['pd']['health'], 'ok')

    def test_ok_to_stale_pushes_and_persists(self):
        self._insert('pd', _NOW - 10)
        self._tick()
        self._insert('pd', _NOW - 9999)
        self._tick()
        self.assertEqual(len(self.pushed), 2)  # email + telegram
        subjects = [s for _, s in self.pushed]
        self.assertTrue(all('pd' in s and 'stale-heartbeat' in s
                            for s in subjects))
        rows = self._alerts()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], 'village:pd')
        self.assertEqual(rows[0][1], 'warning')

    def test_same_state_never_repeats(self):
        self._insert('pd', _NOW - 9999)
        self._tick()
        self._tick()
        self._tick()
        self.assertEqual(self.pushed, [])

    def test_recovery_is_dashboard_only(self):
        self._insert('pd', _NOW - 9999)
        self._tick()
        self._insert('pd', _NOW - 10)
        self._tick()
        self.assertEqual(self.pushed, [])
        rows = self._alerts()
        self.assertEqual(rows[0][1], 'info')
        self.assertIn('recovered', rows[0][2])

    def test_over_budget_is_critical(self):
        self._insert('pd', _NOW - 10)
        self._tick()
        with mock.patch.object(serve, '_pilot_customers_view',
                               create=True,
                               return_value=[{
                                   'id': 'c1', 'name': 'C',
                                   'villageId': 'pd', 'status': 'active',
                                   'budgetMonthUsd': 1.0,
                                   'monthUsed': 1.0}]):
            self._tick()
        rows = self._alerts()
        self.assertEqual(rows[0][1], 'critical')
        self.assertIn('used $1.0 of $1.0', rows[0][2])

    def test_disabled_transitions_never_alert(self):
        self._insert('pd', _NOW - 10)
        self._tick()
        self._insert('pd', _NOW - 9999, disabled='1')
        self.assertEqual(self._tick(), [])
        self.assertEqual(self.pushed, [])
        self._insert('pd', _NOW - 10)
        self._tick()
        self.assertEqual(self.pushed, [])
        self.assertEqual(self._alerts(), [])

    def test_no_container_flagged_for_provisioned(self):
        self._insert('pd', _NOW - 10)
        self._tick()
        with mock.patch.object(serve, '_container_exists',
                               create=True, return_value=False):
            self._tick()
        rows = self._alerts()
        self.assertEqual(rows[0][1], 'warning')
        self.assertIn('no-container', rows[0][2])


class RouteTests(_Harness):
    def _route(self, vid, env=None, dot_env=None):
        env = env or {}
        dot_env = dot_env or {}
        with mock.patch.dict(os.environ, env, clear=False), \
                mock.patch.object(serve, '_load_env', create=True,
                                  return_value=dot_env):
            return serve._fleet_alert_route(vid)

    def test_default_is_both_channels(self):
        self.assertEqual(self._route('pd'), ['telegram', 'email'])

    def test_env_wins_over_dot_env(self):
        self.assertEqual(
            self._route('pd', env={'FLEET_ALERT_ROUTE_PD': 'email'},
                        dot_env={'FLEET_ALERT_ROUTE_PD': 'off'}),
            ['email'])

    def test_off_silences(self):
        self.assertEqual(
            self._route('pd', dot_env={'FLEET_ALERT_ROUTE_PD': 'OFF'}),
            [])

    def test_single_channel(self):
        self.assertEqual(
            self._route('pd', dot_env={'FLEET_ALERT_ROUTE_PD': 'telegram'}),
            ['telegram'])

    def test_garbage_falls_back_to_both(self):
        self.assertEqual(
            self._route('pd', dot_env={'FLEET_ALERT_ROUTE_PD': 'pager'}),
            ['telegram', 'email'])


class LoopTests(_Harness):
    def test_village_mode_never_starts_the_loop(self):
        with mock.patch.object(serve, 'VILLAGE_MODE', True):
            asyncio.run(serve._fleet_alert_loop())  # returns immediately

    def test_interval_from_env_with_floor(self):
        with mock.patch.object(serve, '_config', create=True,
                               return_value='30'):
            serve._FLEET_ALERT_INTERVAL_S = None
            self.assertEqual(serve._fleet_alert_interval(), 60)
        with mock.patch.object(serve, '_config', create=True,
                               return_value='600'):
            serve._FLEET_ALERT_INTERVAL_S = None
            self.assertEqual(serve._fleet_alert_interval(), 600)
        serve._FLEET_ALERT_INTERVAL_S = None

    def test_bad_interval_falls_back_to_default(self):
        with mock.patch.object(serve, '_config', create=True,
                               return_value='soon'):
            serve._FLEET_ALERT_INTERVAL_S = None
            self.assertEqual(serve._fleet_alert_interval(), 300)
        serve._FLEET_ALERT_INTERVAL_S = None

    def test_tick_failure_never_breaks_the_loop_shape(self):
        with mock.patch.object(serve, '_db', create=True,
                               side_effect=RuntimeError('db down')):
            transitions = serve._fleet_alert_tick()
        self.assertEqual(transitions, [])


if __name__ == '__main__':
    unittest.main()
