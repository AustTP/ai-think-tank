"""CI-premise staleness gate (2026-11-29, operator software-factory
directive).

A fix card ABOUT a CI failure on main is manufactured waste once a newer
green run superseded the red one: the failures are not independent (the
context is identical), so a second attempt has near-zero chance of being
useful -- it is a reissue storm, not a repair. The repo watch records the
latest completed main run in watches_github.json; sim's single queue_work
gate reads it and refuses fresh CI-failure cards while main is verifiably
green. Fail-open everywhere: no snapshot, stale snapshot, or red snapshot
queues the card unchanged, and force always bypasses.
"""
import json
import os
import sys
import tempfile
import time
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve  # noqa: E402
import sim  # noqa: E402


def _watch(**main_ci):
    snap = {'updatedAt': time.time(), 'runs': [], 'issues': []}
    if main_ci:
        snap['mainCi'] = {'conclusion': main_ci['conclusion'],
                          'runId': 42, 'headSha': 'abc123',
                          'checkedAt': main_ci.get('checkedAt', time.time())}
    return snap


class MainCiSnapshot(unittest.TestCase):
    def test_latest_completed_main_run_wins(self):
        runs = {'workflow_runs': [
            {'id': 2, 'head_branch': 'feat', 'status': 'completed',
             'conclusion': 'failure'},
            {'id': 1, 'head_branch': 'main', 'status': 'in_progress'},
            {'id': 3, 'head_branch': 'main', 'status': 'completed',
             'conclusion': 'success', 'head_sha': 'deadbeefcafe'},
        ]}
        snap = serve._main_ci_snapshot(runs)
        self.assertEqual('success', snap['conclusion'])
        self.assertEqual(3, snap['runId'])
        self.assertEqual('deadbeefcafe', snap['headSha'])
        self.assertIn('checkedAt', snap)

    def test_no_completed_main_run_is_none(self):
        runs = {'workflow_runs': [
            {'id': 2, 'head_branch': 'feat', 'status': 'completed',
             'conclusion': 'failure'},
        ]}
        self.assertIsNone(serve._main_ci_snapshot(runs))
        self.assertIsNone(serve._main_ci_snapshot(None))
        self.assertIsNone(serve._main_ci_snapshot({}))


class MainCiGreen(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._path = os.path.join(self._tmp.name, 'watches_github.json')
        self._patcher = unittest.mock.patch.object(
            sim, '_ci_watch_path', return_value=self._path)
        self._patcher.start()
        self._cache = dict(sim._CI_WATCH_CACHE)
        sim._CI_WATCH_CACHE.clear()
        sim._CI_WATCH_CACHE.update({'mtime': 0.0, 'loaded': False,
                                    'mainCi': None})

    def tearDown(self):
        self._patcher.stop()
        sim._CI_WATCH_CACHE.clear()
        sim._CI_WATCH_CACHE.update(self._cache)
        self._tmp.cleanup()

    def _write(self, snap):
        with open(self._path, 'w', encoding='utf-8') as fh:
            json.dump(snap, fh)

    def test_fresh_success_is_green(self):
        self._write(_watch(conclusion='success'))
        self.assertTrue(sim._ci_main_green())

    def test_failure_is_not_green(self):
        self._write(_watch(conclusion='failure'))
        self.assertFalse(sim._ci_main_green())

    def test_missing_snapshot_is_not_green(self):
        self._write({'updatedAt': time.time()})
        self.assertFalse(sim._ci_main_green())

    def test_absent_file_is_not_green(self):
        self.assertFalse(sim._ci_main_green())

    def test_stale_snapshot_is_not_green(self):
        self._write(_watch(conclusion='success',
                           checkedAt=time.time() - 3 * 3600))
        self.assertFalse(sim._ci_main_green())

    def test_mtime_change_is_picked_up(self):
        self._write(_watch(conclusion='failure'))
        self.assertFalse(sim._ci_main_green())
        self._write(_watch(conclusion='success'))
        self.assertTrue(sim._ci_main_green())


class PremiseGate(unittest.TestCase):
    def setUp(self):
        self._patcher = unittest.mock.patch.object(
            sim, '_ci_main_green', return_value=True)
        self._patcher.start()

    def tearDown(self):
        self._patcher.stop()

    def test_fresh_failure_card_is_stale(self):
        self.assertTrue(sim._ci_premise_stale(
            'Fix the failing CI step or test in the repository main branch.'))
        self.assertTrue(sim._ci_premise_stale(
            'Design the fix for the identified CI failure'))
        self.assertTrue(sim._ci_premise_stale(
            'CI run on main @ 3c4f287 finished: failure (ci)'))

    def test_green_confirmation_cards_are_not_stale(self):
        self.assertFalse(sim._ci_premise_stale(
            'Merge the verified fix to main and confirm the master CI '
            'pipeline passes'))
        self.assertFalse(sim._ci_premise_stale(
            'Verify the fix passes local and CI validation'))
        self.assertFalse(sim._ci_premise_stale('Ship the report'))

    def test_review_pr_cards_are_exempt(self):
        # 2027-01-01 (live, PR #166): the merge sweeper's approval-chain
        # cards judge the PR itself; eating them on a stale CI premise in
        # the PR's TITLE stranded the green PR unapproved forever.
        self.assertFalse(sim._ci_premise_stale(
            'Review PR #166: Complete the step: GitHub AustTP -- CI run on '
            'main @ 7b58904 finished: failure (ci)'))
        self.assertFalse(sim._ci_premise_stale(
            'Review PR #167: Fix issues found in review testing'))

    def test_force_bypasses(self):
        self.assertFalse(sim._ci_premise_stale(
            'Fix the failing CI step', force=True))

    def test_operator_kill_switch_bypasses(self):
        self.assertFalse(sim._ci_premise_stale(
            'Fix the failing CI step', state={'_ciPremiseGateDisabled': True}))


class QueueGate(unittest.TestCase):
    def test_queue_work_drops_stale_ci_failure_card(self):
        state = {'agents': {}, 'researchTopics': []}
        with unittest.mock.patch.object(sim, '_ci_main_green',
                                        return_value=True), \
                unittest.mock.patch('serve.log_action'):
            sim.queue_work(state, [{
                'title': 'Fix the failing CI step or test in the '
                         'repository main branch.',
                'room': 'pressoffice', 'taskType': 'code'}])
            self.assertEqual(state['workQueue'], [])
            sim.queue_work(state, [{
                'title': 'Draft the sprint retro',
                'room': 'pressoffice', 'taskType': 'task'}])
        self.assertEqual(len(state['workQueue']), 1)
        self.assertEqual('Draft the sprint retro',
                         state['workQueue'][0]['title'])

    def test_queue_work_queues_failure_card_when_red(self):
        state = {'agents': {}, 'researchTopics': []}
        with unittest.mock.patch.object(sim, '_ci_main_green',
                                        return_value=False):
            sim.queue_work(state, [{
                'title': 'Fix the failing CI step or test in the '
                         'repository main branch.',
                'room': 'pressoffice', 'taskType': 'code'}])
        self.assertEqual(len(state['workQueue']), 1)


if __name__ == '__main__':
    unittest.main()
