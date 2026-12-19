"""Collaboration layer slice 2 (operator, 2026-12-10): DERIVED per-agent
calendars. The tank is tick-based and busy-state lives in four structures
(task pointer, active sprint, on-call rotation, scheduled-item ownership);
a stored calendar would drift, so the calendar is a fresh projection --
same precedent as on_call_agent (derived-not-stored).

Rules of record: library/skills/collaboration-layer.md.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import sim  # noqa: E402


class AgentCalendar(unittest.TestCase):
    def _state(self, agent_extra=None):
        return {
            'agents': {'ada': dict({'id': 'ada', 'name': 'Ada',
                                    'teamId': 'ben'}, **(agent_extra or {}))},
            'tasks': {}, 'sprints': {}, 'scheduledItems': [],
            'agentRoster': [], 'teams': [],
        }

    def test_free_agent_has_no_events(self):
        events = sim._agent_calendar_events(self._state(), 'ada')
        self.assertEqual(events, [])
        self.assertEqual(sim._agent_busy_kinds(self._state(), 'ada'), set())

    def test_assigned_card_is_a_task_event(self):
        state = self._state({'task': 't1'})
        state['tasks'] = {'t1': {'id': 't1', 'title': 'Write the bit',
                                 'status': 'working'}}
        events = sim._agent_calendar_events(state, 'ada')
        kinds = [e['kind'] for e in events]
        self.assertIn('task', kinds)
        task_ev = next(e for e in events if e['kind'] == 'task')
        self.assertTrue(task_ev['busy'])
        self.assertEqual(task_ev['sourceRef'], 't1')

    def test_walking_card_counts_but_done_does_not(self):
        state = self._state({'task': 't1'})
        state['tasks'] = {'t1': {'id': 't1', 'title': 'x', 'status': 'walking'}}
        self.assertIn('task', sim._agent_busy_kinds(state, 'ada'))
        state['tasks']['t1']['status'] = 'done'
        self.assertNotIn('task', sim._agent_busy_kinds(state, 'ada'))

    def test_active_sprint_membership_is_a_ceremony_event(self):
        state = self._state()
        state['sprints'] = {'s1': {'id': 's1', 'name': 'Sprint 4',
                                   'status': 'active', 'teamIds': ['ben']}}
        kinds = sim._agent_busy_kinds(state, 'ada')
        self.assertIn('ceremony', kinds)
        ev = next(e for e in sim._agent_calendar_events(state, 'ada')
                  if e['kind'] == 'ceremony')
        self.assertEqual(ev['sourceRef'], 's1')

    def test_inactive_sprint_is_not_a_ceremony(self):
        state = self._state()
        state['sprints'] = {'s1': {'id': 's1', 'name': 'Sprint 4',
                                   'status': 'closed', 'teamIds': ['ben']}}
        self.assertNotIn('ceremony', sim._agent_busy_kinds(state, 'ada'))

    def test_scheduled_item_ownership_is_a_scheduled_event(self):
        state = self._state()
        state['scheduledItems'] = [{'id': 'sched-1', 'enabled': True,
                                    'ownerRole': 'chief-of-staff',
                                    'title': 'Weekly scan'}]
        state['agentRoster'] = [{'id': 'ada', 'isAdmin': True}]
        self.assertIn('scheduled', sim._agent_busy_kinds(state, 'ada'))

    def test_unknown_agent_is_free(self):
        self.assertEqual(sim._agent_busy_kinds(self._state(), 'ghost'), set())


if __name__ == '__main__':
    unittest.main()
