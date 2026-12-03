"""Orphan-reclaim suppression stop + attempt counter (2026-12-03).

The [BUG] Felix family (19 blocked copies of the same card) re-minted around
two restarts: every copy pointed at a closed/archived root story whose
workspace had been reaped, so the coding executor refused each run with
"the parent story is closed and its workspace was reaped". The reclaim sweep
re-issued each orphan past the failure-time pattern suppression, and its
workItemMaxAttempts cap never tripped because `attempts` was dropped by the
queue/assignment whitelists.

The fix consults the pattern ledger inside the reclaim sweep and carries
`attempts` all the way to the durable task.
"""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve  # noqa: E402
import sim  # noqa: E402


class ReclaimSuppression(unittest.TestCase):
    def _state(self, task):
        return {'agents': {'ada': {'id': 'ada', 'task': None, 'busy': False}},
                'tasks': {task['id']: task}, 'workQueue': []}

    def _orphan(self, **over):
        task = {'id': 'task-1', 'title': 'Fix the audit spike report contract',
                'room': 'pressoffice', 'status': 'walking', 'assignedTo': 'ada',
                'taskType': 'bug', 'reviewOf': 'task-archived', 'createdAt': 1}
        task.update(over)
        return task

    def test_suppressed_family_is_abandoned_not_reissued(self):
        state = self._state(self._orphan())
        info = {'key': 'title:Fix the audit spike report contract',
                'keys': ['title:Fix the audit spike report contract'],
                'failures': 4, 'storm': False, 'taskIds': []}
        with unittest.mock.patch.object(sim, '_card_pattern_suppressed',
                                        return_value=info), \
                unittest.mock.patch.object(serve, 'log_action'):
            sim._reclaim_orphaned_walking_tasks(state)
        self.assertEqual(state['workQueue'], [])
        self.assertNotIn('task-1', state['tasks'])

    def test_unsuppressed_orphan_still_reissues(self):
        state = self._state(self._orphan())
        with unittest.mock.patch.object(sim, '_card_pattern_suppressed',
                                        return_value=None):
            sim._reclaim_orphaned_walking_tasks(state)
        self.assertEqual(len(state['workQueue']), 1)
        self.assertEqual(state['workQueue'][0]['title'],
                         'Fix the audit spike report contract')

    def test_ledger_error_is_fail_open(self):
        state = self._state(self._orphan())
        with unittest.mock.patch.object(sim, '_card_pattern_suppressed',
                                        side_effect=RuntimeError('db hiccup')):
            sim._reclaim_orphaned_walking_tasks(state)
        self.assertEqual(len(state['workQueue']), 1)


class AttemptsRoundTrip(unittest.TestCase):
    def test_attempts_survive_queue_work(self):
        state = {'agents': {}, 'researchTopics': [],
                 'tasks': {'task-1': {'id': 'task-1', 'status': 'walking'}}}
        sim.queue_work(state, [{
            'title': 'Fix the audit spike report contract',
            'room': 'pressoffice', 'taskType': 'bug',
            'reviewOf': 'task-1', 'attempts': 3}])
        self.assertEqual(state['workQueue'][0]['attempts'], 3)

    def test_attempts_reach_the_durable_task(self):
        state = {'agents': {'ada': {'id': 'ada', 'x': 0, 'y': 0,
                                    'busy': False, 'task': None,
                                    'offDuty': False}},
                 'tasks': {}}
        extra = {'taskType': 'bug', 'reviewOf': 'task-1', 'attempts': 3}
        with unittest.mock.patch.object(
                sim, 'find_path',
                return_value=[{'x': 0, 'y': 0}, {'x': 40, 'y': 40}]):
            task = sim.assign_task(
                state, 'ada', 'Fix the audit spike report contract',
                'pressoffice', 'Fix it.', None, extra, {},
                {'pressoffice': {'x': 0, 'y': 0, 'w': 40, 'h': 40}},
                now_ms=1000, task_id_holder=[0])
        self.assertIsNotNone(task)
        self.assertEqual(task['attempts'], 3)


if __name__ == '__main__':
    unittest.main()
