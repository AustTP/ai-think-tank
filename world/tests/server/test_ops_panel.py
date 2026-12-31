"""The instrument panel (operator, 2026-12-30): goals 1/2/10 fail without
measurement. The panel derives every number from action_log -- no new write
paths -- so it can never become the noise it measures. These tests seed
action_log rows and check the daily bucketing, the metric sets, the
rework classifier (only rows carrying from=done/closed count, the panel
never guesses about older rows), and the cache."""
import json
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
    _TMP = tempfile.mkdtemp(prefix='tt-ops-panel-')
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


class OpsPanelTests(unittest.TestCase):
    def setUp(self):
        serve._OPS_PANEL_CACHE['ts'] = 0.0
        serve._OPS_PANEL_CACHE['data'] = None
        with serve._db() as conn:
            conn.execute('DELETE FROM action_log')

    def tearDown(self):
        with serve._db() as conn:
            conn.execute('DELETE FROM action_log')

    def _log(self, ts, action, actor=None, details=None):
        with serve._db() as conn:
            conn.execute(
                'INSERT INTO action_log (agent_id, action, details, '
                'authorized, ts) VALUES (?, ?, ?, ?, ?)',
                (actor, action, json.dumps(details or {}), 1, ts))

    def test_daily_buckets_count_each_metric_set(self):
        # Day 0 (now), day 1 (yesterday), day 35 (outside the window).
        now = 1_800_000_000.0
        day = 86400.0
        self._log(now, 'issue_status', 'player')            # operator action
        self._log(now, 'telegram_sent')                     # push
        self._log(now, 'failed_work_sm_replan')             # routine
        self._log(now, 'task_completion_refused')           # gate refusal
        self._log(now, 'change_lane_merged')                # accepted fix
        self._log(now - day, 'telegram_sent')               # push, yesterday
        self._log(now - 35 * day, 'telegram_sent')          # outside window
        data = serve._ops_panel_metrics(now_ts=now)
        series = data['series']
        days = serve._ops_panel_day_bucket(now)
        self.assertEqual(series['operator_actions'][days[-1]], 1)
        self.assertEqual(series['operator_pushes'][days[-1]], 1)
        self.assertEqual(series['operator_pushes'][days[-2]], 1)
        self.assertEqual(series['agent_routine'][days[-1]], 1)
        self.assertEqual(series['gate_refusals'][days[-1]], 1)
        self.assertEqual(series['accepted_fixes'][days[-1]], 1)
        total_pushes = sum(series['operator_pushes'].values())
        self.assertEqual(total_pushes, 2)  # the 35-day-old row is excluded

    def test_the_player_actor_bever_counts_as_a_push(self):
        now = 1_800_000_000.0
        self._log(now, 'telegram_sent', 'player')
        data = serve._ops_panel_metrics(now_ts=now)
        days = serve._ops_panel_day_bucket(now)
        # An operator-initiated row is an action, never a demanded push.
        self.assertEqual(data['series']['operator_actions'][days[-1]], 1)
        self.assertEqual(data['series']['operator_pushes'][days[-1]], 0)

    def test_rework_counts_only_rows_that_carry_the_from_field(self):
        # A reopen logged WITH provenance counts.
        self._log(1_800_000_000.0, 'issue_status',
                  'player', {'key': 'DEV-532', 'status': 'open',
                             'from': 'closed'})
        # A mirror reopen counts.
        self._log(1_800_000_001.0, 'issue_mirror_status',
                  None, {'key': 'DEV-528', 'number': 122, 'state': 'open',
                         'from': 'done'})
        # Plain status rows predating the from field are invisible.
        self._log(1_800_000_002.0, 'issue_status', 'player',
                  {'key': 'DEV-100', 'status': 'open'})
        # A close is not rework.
        self._log(1_800_000_003.0, 'issue_status', 'player',
                  {'key': 'DEV-101', 'status': 'closed', 'from': 'open'})
        events = serve._ops_panel_rework()
        self.assertEqual(len(events), 2)
        # The close row (from=open) was correctly excluded; the mirror
        # reopen is newest.
        self.assertEqual(events[0]['key'], 'DEV-528')
        self.assertEqual({e['key'] for e in events},
                         {'DEV-532', 'DEV-528'})

    def test_the_metrics_cache_serves_a_second_read(self):
        now = 1_800_000_000.0
        self._log(now, 'telegram_sent')
        first = serve._ops_panel_metrics(now_ts=now)
        self._log(now + 1, 'telegram_sent')  # after the cached read
        second = serve._ops_panel_metrics(now_ts=now + 1)
        self.assertIs(first, second)  # same cached object within the TTL
        stale_bypass = serve._ops_panel_metrics(now_ts=now + 400)
        self.assertIsNot(first, stale_bypass)

    def test_panel_definitions_travel_with_the_data(self):
        data = serve._ops_panel_metrics(now_ts=1_800_000_000.0)
        self.assertIn('operator_actions', data['definitions'])
        self.assertIn('rework', data['definitions'])
