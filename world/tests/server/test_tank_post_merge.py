"""Theo's post-merge duty (operator, 2026-12-31): after a code-tier squash
merge of the tank's own repo, a daemon thread waits for the MERGE COMMIT's
CI to complete green, restarts every running ai-village-* container (they
bind-mount the repo), and exits the tank process so systemd restarts it on
the merged code. A red or timed-out merge-commit run aborts the restart:
the operator decides. Machinery merges never reach this path -- lane
policy withholds them for deliberate operator review."""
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
    _TMP = tempfile.mkdtemp(prefix='tt-postmerge-')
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


class TankPostMergeTests(unittest.TestCase):
    def setUp(self):
        serve._TANK_POST_MERGE_LAST['ts'] = 0.0
        serve._TANK_POST_MERGE_LAST['pr'] = None
        self.logs = []
        self._log = unittest.mock.patch.object(
            serve, 'log_action',
            side_effect=lambda actor, action, details, **k:
                self.logs.append((actor, action, details)))
        self._log.start()
        self.addCleanup(self._log.stop)

    def _run(self, ci='green', villages='restarted ai-village-a',
             tank='exit scheduled'):
        return serve._tank_post_merge(
            'abc123', 42, 'task-1',
            wait_ci=lambda sha: ci,
            restart_villages=lambda: villages,
            restart_tank=lambda: tank)

    def test_green_ci_restarts_villages_then_schedules_the_exit(self):
        order = []
        result = serve._tank_post_merge(
            'abc123', 42, 'task-1',
            wait_ci=lambda sha: order.append('ci') or 'green',
            restart_villages=lambda: order.append('villages')
            or 'restarted ai-village-a',
            restart_tank=lambda: order.append('exit') or 'exit scheduled')
        self.assertIn('green CI', result)
        self.assertIn('restarted ai-village-a', result)
        self.assertEqual(order, ['ci', 'villages', 'exit'])

    def test_red_merge_commit_ci_aborts_every_restart(self):
        self.assertIn('aborted', self._run(ci='red'))
        serve._TANK_POST_MERGE_LAST['ts'] = 0.0
        self.assertIn('operator decides', self._run(ci='red'))
        self.assertEqual(serve._TANK_POST_MERGE_LAST['pr'], 42)

    def test_ci_timeout_aborts_too(self):
        self.assertIn('aborted', self._run(ci='timeout'))

    def test_a_second_scheduled_restart_inside_the_guard_is_skipped(self):
        self.assertIn('green', self._run())
        second = serve._tank_post_merge(
            'def456', 43, 'task-2',
            wait_ci=lambda sha: 'green',
            restart_villages=lambda: 'should not run',
            restart_tank=lambda: 'should not run')
        self.assertIn('skipped', second)
        self.assertIn('carries this merge', second)

    def test_a_missing_merge_sha_never_schedules_a_restart(self):
        self.assertIn('skipped', serve._tank_post_merge(
            None, 44, 'task-3', wait_ci=lambda sha: 'green',
            restart_villages=lambda: 'should not run',
            restart_tank=lambda: 'should not run'))

    def test_the_duty_logs_under_the_resolved_admin(self):
        with unittest.mock.patch.object(
                serve, 'get_state_from_db',
                return_value={'agentRoster': [
                    {'id': 'theo', 'isAdmin': True}]}), \
             unittest.mock.patch.object(
                 serve, '_change_lane_wait_ci', return_value='green'), \
             unittest.mock.patch.object(
                 serve, '_repo_work_restart_villages',
                 return_value='restarted ai-village-a'), \
             unittest.mock.patch.object(
                 serve, '_repo_work_restart_tank',
                 return_value='exit scheduled'):
            serve._log_tank_post_merge('abc123', 42, 'task-1')
        row = [r for r in self.logs if r[1] == 'tank_post_merge']
        self.assertEqual(len(row), 1)
        self.assertEqual(row[0][0], 'theo')
        self.assertIn('green CI', row[0][2]['outcome'])

    def test_a_duty_failure_is_logged_not_raised_into_the_lane(self):
        with unittest.mock.patch.object(
                serve, 'get_state_from_db',
                side_effect=RuntimeError('db down')), \
             unittest.mock.patch.object(
                 serve, '_tank_post_merge',
                 side_effect=RuntimeError('boom')):
            serve._log_tank_post_merge('abc123', 42, 'task-1')
        row = [r for r in self.logs if r[1] == 'tank_post_merge_failed']
        self.assertEqual(len(row), 1)
        self.assertIn('boom', row[0][2]['error'])