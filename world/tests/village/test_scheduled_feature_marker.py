"""The scheduled-item feature marker survives every mint path (ELI-5/6).

The daily Telegram digest scan churned a watch-report re-card loop for five
days -- 33 refused completions and 77 completions of a "daily" card --
because `feature` (the scheduled:<id> marker the failure breaker counts)
was dropped by THREE whitelists: queue_work, _assign_due_item's extra dict,
and the repair/re-issue mints. The breaker's sweep only reads rows that
carry the marker, so the loop was invisible to it. These tests pin the
marker through each leg of the round trip.
"""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import sim


class QueueWorkCarriesFeature(unittest.TestCase):
    def test_queue_work_carries_the_scheduled_feature(self):
        st = {'workQueue': []}
        sim.queue_work(st, [{
            'title': '[AUDIT] Daily scan', 'room': 'pressoffice',
            'taskType': 'report', 'deliverable': 'report',
            'feature': 'scheduled:sch-rvp-telegram-digest'}])
        self.assertEqual(st['workQueue'][0]['feature'],
                         'scheduled:sch-rvp-telegram-digest')

    def test_queue_work_without_feature_stays_none(self):
        st = {'workQueue': []}
        sim.queue_work(st, [{
            'title': 'plain card', 'room': 'pressoffice'}])
        self.assertIsNone(st['workQueue'][0]['feature'])


class RepairChainCarriesFeature(unittest.TestCase):
    def test_peer_repair_card_carries_the_scheduled_feature(self):
        parent = {'id': 'task-1', 'title': '[AUDIT] Daily scan',
                  'room': 'pressoffice', 'status': 'failed',
                  'peerReviews': [], 'assignedTo': 'piper',
                  'feature': 'scheduled:sch-rvp-telegram-digest'}
        state = {'agents': {'piper': {'id': 'piper'}},
                 'workQueue': [], 'tasks': {}}
        item = sim._queue_peer_repair(state, parent, rationale='fix it')
        self.assertIsNotNone(item)
        self.assertEqual(item['feature'],
                         'scheduled:sch-rvp-telegram-digest')
        # The PROJETED queue entry (work_contract.project) carries it too:
        # a marker stripped there is a marker the breaker never sees.
        self.assertEqual(state['workQueue'][0]['feature'],
                         'scheduled:sch-rvp-telegram-digest')

    def test_pipeline_failure_recard_carries_the_scheduled_feature(self):
        task = {'id': 'task-9', 'title': '[AUDIT] Daily scan',
                'room': 'pressoffice', 'taskType': 'report',
                'feature': 'scheduled:sch-rvp-telegram-digest'}
        state = {'teams': []}
        captured = []
        original = sim.queue_work

        def capture(s, items):
            captured.extend(items)
        sim.queue_work = capture
        try:
            sim._send_back_after_failure(state, task, 'gate failed',
                                         is_infra=True)
            sim._send_back_after_failure(state, task, 'gate failed',
                                         is_infra=False)
        finally:
            sim.queue_work = original
        self.assertTrue(captured)
        for item in captured:
            self.assertEqual(item['feature'],
                             'scheduled:sch-rvp-telegram-digest')


class ReissueCarriesFeature(unittest.TestCase):
    def test_pause_requeue_keeps_the_feature(self):
        st = {'agents': {'ada': {'id': 'ada'}}, 'workQueue': [], 'tasks': {}}
        task = {'id': 'task-1', 'title': 'Sweep', 'room': 'pressoffice',
                'assignedTo': 'ada',
                'feature': 'scheduled:sch-rvp-telegram-digest'}
        sim._requeue_paused_work(st, task, now_ms=1_000_000)
        self.assertEqual(st['workQueue'][0]['feature'],
                         'scheduled:sch-rvp-telegram-digest')

    def test_unreachable_requeue_keeps_the_feature(self):
        st = {'agents': {'ada': {'id': 'ada'}}, 'workQueue': [], 'tasks': {}}
        task = {'id': 'task-1', 'title': 'Sweep', 'room': 'pressoffice',
                'assignedTo': 'ada',
                'feature': 'scheduled:sch-rvp-telegram-digest'}
        sim._requeue_unreachable_work(st, task, 'ada', now_ms=5_000_000)
        self.assertEqual(st['workQueue'][0]['feature'],
                         'scheduled:sch-rvp-telegram-digest')


class AssignedTaskCarriesFeature(unittest.TestCase):
    """The third leg: _assign_due_item's extra dict must keep the marker so
    assign_task stamps it on the real task (the durable mirror the refusal
    path logs from). assign_task is stubbed to capture the extra dict --
    the marker is read by assign_task itself (extra['feature'])."""

    def test_assign_due_item_extra_keeps_the_marker(self):
        st = {
            'agents': {'nora': {'id': 'nora', 'x': 10, 'y': 10,
                                'visible': True}},
            'agentRoster': [{'id': 'nora'}],
            'tasks': {}, 'workQueue': [],
        }
        pick = {'id': 'q-1', 'title': '[AUDIT] Daily scan', 'room': 'pressoffice',
                'taskType': 'report', 'deliverable': 'report',
                'instructions': 'scan', 'assignedTo': 'nora',
                'feature': 'scheduled:sch-rvp-telegram-digest',
                'priority': 'low'}
        holder = [10_000]
        captured = {}

        def fake_assign_task(state, agent_id, title, room, instructions,
                             label, extra, grid, doors, now_ms, task_holder):
            captured['extra'] = extra
            return {'id': 'task-x'}

        with unittest.mock.patch.object(sim, 'assign_task', fake_assign_task), \
                unittest.mock.patch.object(sim, '_dependency_answer_note',
                                           return_value=None), \
                unittest.mock.patch.object(sim, '_team_lesson_note_for',
                                           return_value=None):
            sim._assign_due_item(st, pick, False, None, {}, 1_000_000,
                                 task_id_holder=holder)
        self.assertEqual(captured['extra']['feature'],
                         'scheduled:sch-rvp-telegram-digest')


if __name__ == '__main__':
    unittest.main()
