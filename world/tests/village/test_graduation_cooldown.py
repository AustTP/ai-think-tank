"""The blocked-card graduation budget is a cooldown, not a lifetime cap.

The sweep re-issues a blocked card once when its saved deliverable exists on
disk. The budget used to be ONE graduation per title root FOREVER (a bare
count persisted in state), which turned it into a zombie factory for
recurring cadence families: the daily [AUDIT] telegram card burned its
graduation days ago, and every later member then blocked frozen (no
auto-recovery for status 'blocked') while its live twin dedup-starved the
cadence -- the operator cancelled three members by hand (live 2026-12-12:
tasks 39759, 39760, and the 12-day-old 38928 twin).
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
    _TMP_DIR = tempfile.mkdtemp(prefix='think-tank-grad-cooldown-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP_DIR, 'test.db'),
        THINK_TANK_DIR=_TMP_DIR,
        AGENTS_DIR=os.path.join(_TMP_DIR, 'agents'),
        LIBRARY_DIR=_TMP_DIR,
        PASSPORT_PATH=os.path.join(_TMP_DIR, 'library', '.passport.json'),
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP_DIR, ignore_errors=True)


TITLE = '[AUDIT] Daily Telegram alert review: triage the last 24h of alerts'


def _blocked_card(tid='task-1', rel='archive/report.md'):
    return {'id': tid, 'title': TITLE, 'status': 'blocked',
            'blockedReason': 'completion_recovery', 'manualAttention': True,
            'reportPath': rel, 'taskType': 'report', 'deliverable': 'report',
            'room': 'pressoffice', 'createdAt': 1}


def _graduated_state(now_ms, grad_value):
    os.makedirs(os.path.join(_TMP_DIR, 'archive'), exist_ok=True)
    with open(os.path.join(_TMP_DIR, 'archive', 'report.md'), 'w') as fh:
        fh.write('saved deliverable')
    return {'tasks': {'task-1': _blocked_card()},
            'agents': {}, 'agentRoster': [], 'workQueue': [],
            '_staleWorkReplans': {'grad:' + TITLE[:120]: grad_value}}


def _run_sweep(state, now_ms):
    with unittest.mock.patch.object(sim, '_reconcile_queued_cards'), \
            unittest.mock.patch.object(sim, '_zombie_census_step'), \
            unittest.mock.patch.object(sim, '_operator_outcome_step'), \
            unittest.mock.patch.object(sim, 'queue_work') as qw, \
            unittest.mock.patch.object(serve, 'log_action'):
        state['_staleWorkSweepGuard'] = None
        state['lastStaleWorkSweep'] = 0
        state['_operatorOutcomeFixState'] = {}
        sim._stale_work_step(state, now_ms / 1000.0, now_ms)
    return qw


class GraduationCooldown(unittest.TestCase):
    def test_recent_graduation_still_skips(self):
        now = 1_000_000_000_000
        state = _graduated_state(now, now - 3600_000)
        qw = _run_sweep(state, now)
        self.assertEqual(qw.call_count, 0,
                         'a graduation inside the cooldown window must not '
                         're-issue')

    def test_expired_graduation_reissues_once_per_window(self):
        now = 1_000_000_000_000
        state = _graduated_state(now, now - 25 * 3600_000)
        qw = _run_sweep(state, now)
        self.assertEqual(qw.call_count, 1)
        self.assertEqual(state['_staleWorkReplans']['grad:' + TITLE[:120]],
                         now, 'the budget must record a timestamp, not a '
                              'bare count')

    def test_legacy_count_entry_rearms(self):
        now = 1_000_000_000_000
        state = _graduated_state(now, 1)
        qw = _run_sweep(state, now)
        self.assertEqual(qw.call_count, 1,
                         'legacy forever-cap entries must re-arm once so '
                         'starved cadence families recover')

    def test_second_graduation_same_day_skips(self):
        now = 1_000_000_000_000
        state = _graduated_state(now, now - 25 * 3600_000)
        _run_sweep(state, now)
        qw = _run_sweep(state, now + 60_000)
        self.assertEqual(qw.call_count, 0,
                         'the cooldown must bound re-issues, not remove the '
                         'budget')

    def test_graduated_reissue_keeps_reissue_link(self):
        now = 1_000_000_000_000
        state = _graduated_state(now, now - 25 * 3600_000)
        qw = _run_sweep(state, now)
        card = qw.call_args[0][1][0]
        self.assertEqual(card.get('reissueOf'), 'task-1')
        self.assertIn('archive/report.md', card.get('instructions') or '')


if __name__ == '__main__':
    unittest.main()
