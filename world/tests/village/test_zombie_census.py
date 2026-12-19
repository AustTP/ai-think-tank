"""Zombie census: accumulation must surface, never stay silent.

Live 2026-12-11: the tank idled at 0/151 agents for hours behind 14
parking-lot twins plus a looping escalated-refusal review card. Every
individual stall event logged as 'the machinery working' (aged_card_retired,
review_fix_suppressed), so nothing flagged the pile itself. The census runs
every 30 min inside the stale sweep and logs ONE zombie_census row with the
three accumulation counts -- only when at least one is non-zero. The
telegram digest picks the row up as an internal signal.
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
    _TMP_DIR = tempfile.mkdtemp(prefix='think-tank-zombie-census-')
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


def _task(tid, status='queued', **over):
    t = {'id': tid, 'title': f'card {tid}', 'status': status,
         'createdAt': 0}
    t.update(over)
    return t


def _state(tasks):
    return {'tasks': tasks, 'agents': {}, 'agentRoster': []}


class ZombieCensus(unittest.TestCase):
    def test_clean_tank_logs_nothing(self):
        state = _state({'task-1': _task('task-1', status='done'),
                        'task-2': _task('task-2', status='queued',
                                        createdAt=int(1e12))})
        now_ms = int(1e12) + 2 * 24 * 3600 * 1000
        with unittest.mock.patch.object(serve, 'log_action') as la:
            sim._zombie_census_step(state, now_ms)
        la.assert_not_called()
        self.assertEqual(state['_zombieCensusAt'], now_ms)

    def test_parked_cards_are_counted(self):
        state = _state({'task-1': _task('task-1', lane='parking-lot',
                                        parkedAt=1)})
        now_ms = int(1e12)
        with unittest.mock.patch.object(serve, 'log_action') as la:
            sim._zombie_census_step(state, now_ms)
        (agent, action, details), _ = la.call_args[0], la.call_args[1]
        self.assertEqual(action, 'zombie_census')
        self.assertEqual(details['parked'], 1)
        self.assertEqual(details['stuckReview'], 0)
        self.assertEqual(details['agedOpen'], 0)

    def test_terminal_parked_records_are_history_not_the_pile(self):
        # Live 2026-12-13: the census read "parked: 110" while 109 of the
        # 110 were cancelled records (escalated-gate closures 080:323 park
        # with status='cancelled') and the actionable lot was EMPTY. The
        # digest number must count open parked cards; terminal parked
        # records ride along as context only, and a terminal-only pile
        # must stay silent.
        state = _state({'task-1': _task('task-1', status='cancelled',
                                        lane='parking-lot', parkedAt=1)})
        now_ms = int(1e12)
        with unittest.mock.patch.object(serve, 'log_action') as la:
            sim._zombie_census_step(state, now_ms)
        la.assert_not_called()

    def test_terminal_parked_rides_as_context_when_an_open_pile_fires(self):
        state = _state({
            'task-1': _task('task-1', status='cancelled', lane='parking-lot',
                            parkedAt=1),
            'task-2': _task('task-2', status='needs_review',
                            createdAt=int(1e12) - 8 * 3600 * 1000,
                            _peerGate={'approvals': 0})})
        now_ms = int(1e12)
        with unittest.mock.patch.object(serve, 'log_action') as la:
            sim._zombie_census_step(state, now_ms)
        details = la.call_args[0][2]
        self.assertEqual(details['parked'], 0)
        self.assertEqual(details['parkedTerminal'], 1)
        self.assertEqual(details['stuckReview'], 1)

    def test_stuck_review_counts_old_zero_approval_gates(self):
        created = int(1e12) - 12 * 3600 * 1000
        state = _state({
            'task-1': _task('task-1', status='needs_review', createdAt=created,
                            _peerGate={'approvals': 0}),
            'task-2': _task('task-2', status='needs_review', createdAt=created,
                            _peerGate={'approvals': 1}),
            'task-3': _task('task-3', status='needs_review',
                            createdAt=int(1e12) - 3600 * 1000,
                            _peerGate={'approvals': 0})})
        now_ms = int(1e12)
        with unittest.mock.patch.object(serve, 'log_action') as la:
            sim._zombie_census_step(state, now_ms)
        details = la.call_args[0][2]
        self.assertEqual(details['stuckReview'], 1,
                         'only old zero-approval gates count; fresh and '
                         'voted gates do not')

    def test_aged_open_counts_old_queued_and_needs_review(self):
        created = int(1e12) - 8 * 24 * 3600 * 1000
        state = _state({
            'task-1': _task('task-1', status='queued', createdAt=created),
            'task-2': _task('task-2', status='needs_review', createdAt=created),
            'task-3': _task('task-3', status='queued', createdAt=int(1e12))})
        now_ms = int(1e12)
        with unittest.mock.patch.object(serve, 'log_action') as la:
            sim._zombie_census_step(state, now_ms)
        details = la.call_args[0][2]
        self.assertEqual(details['agedOpen'], 2)

    def test_census_is_gated_to_30_min(self):
        state = _state({'task-1': _task('task-1', lane='parking-lot')})
        now_ms = int(1e12)
        with unittest.mock.patch.object(serve, 'log_action') as la:
            sim._zombie_census_step(state, now_ms)
            sim._zombie_census_step(state, now_ms + 29 * 60 * 1000)
        self.assertEqual(la.call_count, 1)
        with unittest.mock.patch.object(serve, 'log_action') as la:
            sim._zombie_census_step(state, now_ms + 31 * 60 * 1000)
        self.assertEqual(la.call_count, 1)


if __name__ == '__main__':
    unittest.main()
