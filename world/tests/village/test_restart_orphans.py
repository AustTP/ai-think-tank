"""Restart orphans are infra, not contract failures.

Owner direction 2026-12-11: a deploy restart severs in-flight content runs.
The boot reconcile clears them (content_restart_cleared); the completion
gate then refuses them like any empty delivery, and the loop guards
previously recorded strict pattern failures -- four orphaned JUNE-139/141
runs froze their family's re-mints for 24h and the operator's re-card was
refused at refinement. The orphan marker makes both guards hear the
transport instead of blaming the contract.
"""
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve
import sim

_TMP_DIR = None
_PATCHER = None


def setUpModule():
    global _TMP_DIR, _PATCHER
    _TMP_DIR = tempfile.mkdtemp(prefix='think-tank-restart-orphan-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP_DIR, 'test.db'),
        THINK_TANK_DIR=_TMP_DIR,
        AGENTS_DIR=os.path.join(_TMP_DIR, 'agents'),
        LIBRARY_DIR=os.path.join(_TMP_DIR, 'library'),
        PASSPORT_PATH=os.path.join(_TMP_DIR, 'library', '.passport.json'),
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP_DIR, ignore_errors=True)


def _orphaned(tid='task-1', title='Extend the extractor regex',
              ts_ms=1_000_000_000):
    return {'id': tid, 'title': title, 'status': 'failed',
            'failNote': 'Completion blocked: no published change, written '
                        '.py file, restore check, or Library artifact',
            '_restartCleared': True,
            'createdAt': ts_ms - 60_000, 'failedAt': ts_ms}


def _genuine(tid='task-2', title='Extend the extractor regex',
             ts_ms=1_000_000_000):
    t = _orphaned(tid, title, ts_ms)
    t.pop('_restartCleared')
    return t


def _state(tasks):
    return {'tasks': tasks, 'agents': {}, 'agentRoster': [],
            'workQueue': [], '_repairFailureLog': []}


class RestartOrphans(unittest.TestCase):
    def test_restarted_cleared_failure_is_transient(self):
        self.assertTrue(sim._failure_is_transient(_orphaned()))
        self.assertFalse(sim._failure_is_transient(_genuine()))

    def test_three_orphans_do_not_trigger_strict_suppression(self):
        state = _state({f'task-{i}': _orphaned(f'task-{i}')
                        for i in range(1, 4)})
        now = 1_000_000_000_000
        info = sim._card_pattern_suppressed(
            state, {'title': 'Extend the extractor regex'}, now)
        self.assertIsNone(info,
                          'restart orphans must never spend the strict '
                          '3-strike budget')

    def test_three_genuine_failures_still_suppress(self):
        now = 1_000_000_000_000
        state = _state({f'task-{i}': _genuine(f'task-{i}',
                                              ts_ms=now - i * 1000)
                        for i in range(1, 4)})
        info = sim._card_pattern_suppressed(
            state, {'title': 'Extend the extractor regex'}, now)
        self.assertIsNotNone(info)
        self.assertFalse(info.get('storm'))

    def test_ledger_entries_carry_the_transient_verdict(self):
        state = _state({})
        now = 1_000_000_000_000
        orphan, genuine = _orphaned(), _genuine()
        sim._record_repair_failure(state, orphan, now)
        sim._record_repair_failure(state, genuine, now + 1)
        log = state['_repairFailureLog']
        self.assertTrue(log[0]['transient'])
        self.assertFalse(log[1]['transient'])
        # The ledger union must honor the recorded verdict, not hardcode
        # False (the archived task row is gone by read time).
        keys = set(sim._card_pattern_keys(orphan)) \
            | set(sim._card_pattern_keys(genuine))
        failures = sim._card_pattern_failures(state, sorted(keys), now + 2)
        by_id = {f['id']: f for f in failures}
        self.assertTrue(by_id['task-1']['transient'])
        self.assertFalse(by_id['task-2']['transient'])

    def test_repair_loop_ignores_orphan_entries(self):
        state = _state({})
        now = 1_000_000_000_000
        for i in range(3):
            sim._record_repair_failure(state, _orphaned(f'task-{i}'), now - i)
        state['tasks'] = {}
        self.assertIsNone(
            sim._repair_loop_should_stop(state, 'Extend the extractor regex',
                                         now + 10),
            'three restart orphans must not stop the repair loop')

    def test_repair_loop_still_stops_on_genuine_failures(self):
        state = _state({})
        now = 1_000_000_000_000
        for i in range(3):
            sim._record_repair_failure(state, _genuine(f'task-{i}'), now - i)
        state['tasks'] = {}
        self.assertIsNotNone(
            sim._repair_loop_should_stop(state, 'Extend the extractor regex',
                                         now + 10))

    def test_boot_reconcile_marks_cleared_runs(self):
        """A working run severed by a restart, with no report on disk, gets
        the _restartCleared marker by _reconcile_restarted_content_runs."""
        state = _state({})
        task = {'id': 'task-9', 'title': 'Write the report',
                'status': 'working', '_contentInFlight': True,
                'workUntil': 1.0, 'createdAt': 1}
        state['tasks']['task-9'] = task
        now = 100.0
        with unittest.mock.patch.object(sim, '_find_recent_content_report',
                                        return_value=None), \
                unittest.mock.patch.object(sim, '_content_heartbeat_at',
                                           return_value=now - 120.0), \
                unittest.mock.patch.object(serve, 'log_action'):
            fixed = sim._reconcile_restarted_content_runs(state)
        self.assertEqual(fixed, 1)
        self.assertTrue(task.get('_restartCleared'))
        self.assertFalse(task.get('_contentInFlight'))


if __name__ == '__main__':
    unittest.main()
