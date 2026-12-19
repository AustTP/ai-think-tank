"""Parking-lot promotion: the lot must not be write-only.

Live 2026-12-13: the tank parked its own backlog and could never pick it
back up. Every parker (aged retirement, replan-cap, failed drop) files
cards 'for operator promotion' -- but no promotion path existed anywhere,
so ~110 queued cards sat in the parking-lot lane while duty waves stayed
thin for hours, refinement never convened, and the only live work was the
standing schedule. _parking_lot_promotion_step drains the lot, bounded:
once an hour it re-issues the oldest parked queued cards (max 3 per pass)
onto the live work queue and drops the parked record. The re-issue mints
a fresh task on assignment, so the 14-day aged line re-arms from the new
createdAt; replan caps persist, so a repeatedly-failing card still walks
the SM replan path instead of spinning.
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
    _TMP_DIR = tempfile.mkdtemp(prefix='think-tank-park-promotion-')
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
         'createdAt': 0, 'room': 'library'}
    t.update(over)
    return t


def _state(tasks):
    return {'tasks': tasks, 'agents': {}, 'agentRoster': [],
            'workQueue': []}


class ParkingLotPromotion(unittest.TestCase):
    def test_promotes_oldest_parked_queued_cards_bounded(self):
        now_ms = int(1e12)
        day = 24 * 3600 * 1000
        state = _state({
            'task-1': _task('task-1', lane='parking-lot', parkedAt=now_ms - day,
                            parkedReason='aged: queued unused past the 14-day line'),
            'task-2': _task('task-2', lane='parking-lot', parkedAt=now_ms - 3 * day,
                            parkedReason='aged: queued unused past the 14-day line'),
            'task-3': _task('task-3', lane='parking-lot', parkedAt=now_ms - 5 * day,
                            parkedReason='replan-capped: parked for operator promotion'),
            'task-4': _task('task-4', lane='parking-lot', parkedAt=now_ms - 2 * day),
            'task-5': _task('task-5', lane='parking-lot', parkedAt=now_ms - 4 * day)})
        with unittest.mock.patch.object(serve, 'log_action') as la:
            promoted = sim._parking_lot_promotion_step(state, now_ms)
        self.assertEqual(promoted, 3, 'bounded at 3 per pass')
        # The three OLDEST parked cards went (3, 2, 5); the two newest stay.
        self.assertNotIn('task-3', state['tasks'])
        self.assertNotIn('task-2', state['tasks'])
        self.assertNotIn('task-5', state['tasks'])
        self.assertIn('task-4', state['tasks'])
        self.assertIn('task-1', state['tasks'])
        reissued = [q for q in state['workQueue']]
        self.assertEqual(len(reissued), 3)
        self.assertEqual({q['reissueOf'] for q in reissued},
                         {'task-3', 'task-2', 'task-5'})
        for q in reissued:
            self.assertIsNone(q.get('lane'), 'promoted cards leave the lot lane')
        self.assertEqual([c[0][1] for c in la.call_args_list],
                         ['parking_lot_promoted'] * 3)

    def test_only_queued_cards_are_promoted(self):
        now_ms = int(1e12)
        day = 24 * 3600 * 1000
        state = _state({
            'task-1': _task('task-1', status='failed', lane='parking-lot',
                            parkedAt=now_ms - day),
            'task-2': _task('task-2', status='blocked', lane='parking-lot',
                            parkedAt=now_ms - day),
            'task-3': _task('task-3', status='needs_review', lane='parking-lot',
                            parkedAt=now_ms - day),
            'task-4': _task('task-4', status='queued', lane='parking-lot',
                            parkedAt=now_ms - day)})
        promoted = sim._parking_lot_promotion_step(state, now_ms)
        self.assertEqual(promoted, 1)
        self.assertIn('task-1', state['tasks'])
        self.assertIn('task-2', state['tasks'])
        self.assertIn('task-3', state['tasks'])
        self.assertEqual(len(state['workQueue']), 1)
        self.assertEqual(state['workQueue'][0]['reissueOf'], 'task-4')

    def test_cadence_gate_holds_the_hour(self):
        now_ms = int(1e12)
        state = _state({'task-1': _task('task-1', lane='parking-lot',
                                        parkedAt=now_ms - 3600 * 1000)})
        self.assertEqual(sim._parking_lot_promotion_step(state, now_ms), 1)
        # 59 minutes later: nothing, the sweep is hourly.
        self.assertEqual(
            sim._parking_lot_promotion_step(state, now_ms + 59 * 60 * 1000), 0)
        self.assertEqual(len(state['workQueue']), 1)
        # At the hour mark: the next card goes.
        state['tasks']['task-2'] = _task('task-2', lane='parking-lot',
                                         parkedAt=now_ms - 3600 * 1000)
        self.assertEqual(
            sim._parking_lot_promotion_step(state, now_ms + 60 * 60 * 1000), 1)
        self.assertEqual(len(state['workQueue']), 2)

    def test_empty_and_clean_states_are_noops(self):
        now_ms = int(1e12)
        self.assertEqual(sim._parking_lot_promotion_step({}, now_ms), 0)
        self.assertEqual(sim._parking_lot_promotion_step(_state({}), now_ms), 0)
        live = _state({'task-1': _task('task-1')})
        self.assertEqual(sim._parking_lot_promotion_step(live, now_ms), 0)
        self.assertEqual(live['workQueue'], [])
        self.assertEqual(live.get('_parkLotPromotedAt'), now_ms)

    def test_promotion_carries_contract_and_pins(self):
        now_ms = int(1e12)
        day = 24 * 3600 * 1000
        state = _state({
            'task-1': _task('task-1', lane='parking-lot', parkedAt=now_ms - day,
                            taskType='code', goal='ship the fix',
                            userStory='As a user I want X',
                            acceptanceCriteria='X works',
                            never=['never Y'],
                            approvedTools=['commit'],
                            assignedTo='supervisor-1',
                            facilitatorId='facilitator-1')})
        # Pins only survive when the named agent still exists in the roster
        # (_carry_pin's removed-agent guard).
        state['agents'] = {'supervisor-1': {'id': 'supervisor-1'},
                           'facilitator-1': {'id': 'facilitator-1'}}
        sim._parking_lot_promotion_step(state, now_ms)
        q = state['workQueue'][0]
        self.assertEqual(q['userStory'], 'As a user I want X')
        self.assertEqual(q['acceptanceCriteria'], 'X works')
        self.assertEqual(q['never'], ['never Y'])
        self.assertEqual(q['approvedTools'], ['commit'])
        self.assertEqual(q['assignedTo'], 'supervisor-1')
        self.assertEqual(q['facilitatorId'], 'facilitator-1')
        self.assertEqual(q['goal'], 'ship the fix')
