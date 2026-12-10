"""Collaboration layer slice 3 (operator, 2026-12-10): the meeting
scheduler's calendar rules. Rules of record in
library/skills/collaboration-layer.md:

1. An agent busy ONLY with sprint ceremonies must not be pulled away by an
   ordinary meeting with a SINGLE attendee -- the meeting defers. With 2+
   attendees the meeting proceeds regardless of ceremonies.
2. MANDATORY meetings (scheduled items, time-sensitive matters) proceed
   with who is able: ceremony-busy / on-call / task-busy agents are DROPPED
   from the attendee list (they read the transcript later), never the
   facilitator.
3. On-call agents are never pulled from the pager by an ordinary meeting.
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import sim  # noqa: E402


class ConflictCheck(unittest.TestCase):
    def _state(self, ada_kinds='free'):
        """ada's busy state controlled by one knob for readability."""
        state = {'agents': {'ada': {'id': 'ada', 'name': 'Ada',
                                    'teamId': 'ben'}},
                 'tasks': {}, 'sprints': {}, 'scheduledItems': [],
                 'agentRoster': [], 'teams': []}
        if ada_kinds == 'ceremony':
            state['sprints'] = {'s1': {'id': 's1', 'name': 'Sprint 4',
                                       'status': 'active',
                                       'teamIds': ['ben']}}
        return state

    def test_solo_ceremony_busy_attendee_defers(self):
        state = self._state('ceremony')
        action, attendees, opt = sim._meeting_conflict_check(
            state, 'ben', ['ada'], now_ms=1000)
        self.assertEqual(action, 'defer')
        self.assertEqual(attendees, ['ada'])
        self.assertEqual(opt, [])

    def test_two_attendees_proceed_despite_ceremony(self):
        state = self._state('ceremony')
        state['agents']['eli'] = {'id': 'eli', 'name': 'Eli',
                                  'teamId': 'eli'}
        action, attendees, opt = sim._meeting_conflict_check(
            state, 'ben', ['ada', 'eli'], now_ms=1000)
        self.assertEqual(action, 'go')
        self.assertEqual(attendees, ['ada', 'eli'])
        self.assertEqual(opt, [])

    def test_free_attendees_go(self):
        state = self._state()
        state['agents']['eli'] = {'id': 'eli', 'name': 'Eli', 'teamId': 'eli'}
        action, attendees, opt = sim._meeting_conflict_check(
            state, 'ben', ['ada', 'eli'], now_ms=1000)
        self.assertEqual(action, 'go')
        self.assertEqual(attendees, ['ada', 'eli'])
        self.assertEqual(opt, [])

    def test_facilitator_ceremony_busy_does_not_defer(self):
        # Rule 1 protects ATTENDEES from ceremony pull; the convenor chose
        # the slot and the meeting needs her (queue_meeting pins her).
        state = self._state('ceremony')
        action, attendees, opt = sim._meeting_conflict_check(
            state, 'ada', ['ada'], now_ms=1000)
        self.assertEqual(action, 'go')

    def test_mandatory_drops_busy_but_keeps_facilitator(self):
        state = self._state('ceremony')
        state['agents']['eli'] = {'id': 'eli', 'name': 'Eli',
                                  'teamId': 'eli',
                                  'task': 't9'}
        state['tasks'] = {'t9': {'id': 't9', 'title': 'x',
                                 'status': 'working'}}
        action, attendees, opt = sim._meeting_conflict_check(
            state, 'ben', ['ada', 'eli'], now_ms=1000, mandatory=True)
        self.assertEqual(action, 'go')
        self.assertEqual(attendees, [])  # ada (ceremony) + eli (task) dropped
        self.assertEqual(opt, [])


class OptionalAttendees(unittest.TestCase):
    """Slice 3.7: OPTIONAL attendees attend only if able. A busy or on-call
    optional attendee is dropped (they read the transcript later) and NEVER
    triggers a defer or counts toward the 2+ quorum; only REQUIRED
    attendees drive the defer decision."""

    def _state(self, ada_kinds='free'):
        state = {'agents': {'ada': {'id': 'ada', 'name': 'Ada',
                                    'teamId': 'ben'},
                            'eli': {'id': 'eli', 'name': 'Eli',
                                    'teamId': 'eli'}},
                 'tasks': {}, 'sprints': {}, 'scheduledItems': [],
                 'agentRoster': [], 'teams': []}
        if ada_kinds == 'ceremony':
            state['sprints'] = {'s1': {'id': 's1', 'name': 'S',
                                       'status': 'active',
                                       'teamIds': ['ben']}}
        return state

    def test_busy_optional_attendee_does_not_defer(self):
        # Required ada ceremony-busy, but eli attends as OPTIONAL: the
        # optional side neither triggers nor defuses the defer decision.
        # On defer the optional roster is preserved unfiltered -- the
        # caller re-attempts on a later pass with the same list.
        state = self._state('ceremony')
        action, req, opt = sim._meeting_conflict_check(
            state, 'ben', ['ada'], now_ms=1000, optional_attendees=['eli'])
        self.assertEqual(action, 'defer')
        self.assertEqual(req, ['ada'])
        self.assertEqual(opt, ['eli'])

    def test_free_optional_attendee_joins(self):
        state = self._state()
        action, req, opt = sim._meeting_conflict_check(
            state, 'ben', ['ada'], now_ms=1000, optional_attendees=['eli'])
        self.assertEqual(action, 'go')
        self.assertEqual(req, ['ada'])
        self.assertEqual(opt, ['eli'])

    def test_ceremony_busy_optional_attendee_is_dropped(self):
        state = self._state('ceremony')
        action, req, opt = sim._meeting_conflict_check(
            state, 'ben', ['eli'], now_ms=1000, optional_attendees=['ada'])
        self.assertEqual(action, 'go')
        self.assertEqual(req, ['eli'])      # required attendee, free
        self.assertEqual(opt, [])           # optional dropped (ceremony)

    def test_oncall_optional_attendee_is_dropped(self):
        state = self._state()
        with mock.patch.object(sim, 'on_call_agent', return_value='eli'):
            action, req, opt = sim._meeting_conflict_check(
                state, 'ben', ['ada'], now_ms=1000,
                optional_attendees=['eli'])
        self.assertEqual(action, 'go')
        self.assertEqual(opt, [])           # on-call never leaves the pager

    def test_quorum_counts_required_only(self):
        # Rule 1's 2+ quorum counts REQUIRED attendance: a solo required
        # ceremony-busy attendee defers even when optional free agents
        # would have made two bodies in the room.
        state = self._state('ceremony')
        action, req, opt = sim._meeting_conflict_check(
            state, 'ben', ['ada'], now_ms=1000,
            optional_attendees=['eli', 'ada'])
        self.assertEqual(action, 'defer')

    def test_optional_attendee_deduped_against_required(self):
        state = self._state()
        action, req, opt = sim._meeting_conflict_check(
            state, 'ben', ['ada'], now_ms=1000, optional_attendees=['ada'])
        self.assertEqual(action, 'go')
        self.assertEqual(req, ['ada'])
        self.assertEqual(opt, [])           # ada stays required-only

    def test_mandatory_keeps_only_free_optional(self):
        state = self._state('ceremony')
        action, req, opt = sim._meeting_conflict_check(
            state, 'ben', [], now_ms=1000, mandatory=True,
            optional_attendees=['ada', 'eli'])
        self.assertEqual(action, 'go')
        self.assertEqual(req, [])
        self.assertEqual(opt, ['eli'])      # ada (ceremony) dropped


class QueueMeetingRules(unittest.TestCase):
    """queue_meeting applies the check when attendees is a CONCRETE list
    (scope strings resolve at grooming and are not checked here)."""

    def _state(self, ada_kinds='free'):
        state = {'agents': {'ada': {'id': 'ada', 'name': 'Ada',
                                    'teamId': 'ben'}},
                 'tasks': {}, 'workQueue': [], 'taskIdSeq': 0,
                 'sprints': {}, 'scheduledItems': [], 'agentRoster': [],
                 'teams': []}
        if ada_kinds == 'ceremony':
            state['sprints'] = {'s1': {'id': 's1', 'name': 'S',
                                       'status': 'active',
                                       'teamIds': ['ben']}}
        return state

    def test_solo_ceremony_busy_returns_none_no_card(self):
        state = self._state('ceremony')
        card = sim.queue_meeting(state, 'Sync', 'pressoffice', 'ben',
                                 ['ada'], now_ms=1000)
        self.assertIsNone(card)
        self.assertEqual(len(state['workQueue']), 0)

    def test_free_attendees_mint_a_card(self):
        state = self._state()
        card = sim.queue_meeting(state, 'Sync', 'pressoffice', 'ben',
                                 ['ada'], now_ms=1000)
        self.assertIsNotNone(card)
        self.assertEqual(len(state['workQueue']), 1)

    def test_mandatory_flag_rides_the_card(self):
        state = self._state()
        sim.queue_meeting(state, 'Incident review', 'pressoffice', 'ben',
                          ['ada'], now_ms=1000, mandatory=True)
        self.assertTrue(state['workQueue'][0]['mandatory'])

    def test_scope_string_is_not_checked(self):
        # 'team' resolves at grooming; the pre-check must not drop it.
        state = self._state()
        card = sim.queue_meeting(state, 'Sync', 'pressoffice', 'ben',
                                 'team', now_ms=1000)
        self.assertIsNotNone(card)


class MeetingRequestFields(unittest.TestCase):
    """Slice 3.5 (operator, 2026-12-10): meeting requests carry a SUBJECT
    (title) and a DESCRIPTION (the why/context), distinct from the
    facilitator's instructions (the execution agenda)."""

    def _state(self):
        return {'agents': {'ada': {'id': 'ada', 'name': 'Ada',
                                   'teamId': 'ben'}},
                'tasks': {}, 'workQueue': [], 'taskIdSeq': 0,
                'sprints': {}, 'scheduledItems': [], 'agentRoster': [],
                'teams': []}

    def test_description_rides_the_card(self):
        state = self._state()
        card = sim.queue_meeting(
            state, 'Sync', 'pressoffice', 'ben', ['ada'], now_ms=1000,
            instructions='Discuss the sync agenda.',
            description='Why: sprint 4 kickoff needs alignment.')
        self.assertIsNotNone(card)
        self.assertEqual(state['workQueue'][0]['description'],
                         'Why: sprint 4 kickoff needs alignment.')
        # The agenda and the description stay distinct fields.
        self.assertEqual(state['workQueue'][0]['instructions'],
                         'Discuss the sync agenda.')
        self.assertEqual(state['workQueue'][0]['title'], 'Sync')

    def test_description_defaults_to_none(self):
        state = self._state()
        sim.queue_meeting(state, 'Sync', 'pressoffice', 'ben', ['ada'],
                          now_ms=1000)
        self.assertIsNone(state['workQueue'][0]['description'])

    def test_description_whitespace_collapses_to_none(self):
        state = self._state()
        sim.queue_meeting(state, 'Sync', 'pressoffice', 'ben', ['ada'],
                          now_ms=1000, description='   \n  ')
        self.assertIsNone(state['workQueue'][0]['description'])

    def test_description_is_whitelisted_through_the_contract(self):
        # work_contract.project must NOT strip the new field off the card.
        state = self._state()
        sim.queue_meeting(state, 'Sync', 'pressoffice', 'ben', ['ada'],
                          now_ms=1000, description='why the meeting exists')
        card = state['workQueue'][0]
        self.assertIn('description', card)
        self.assertEqual(card['description'], 'why the meeting exists')
        self.assertIn('mandatory', card)

    def test_screen_rides_the_card(self):
        # Slice 3.6: the shared screen (repo path everyone is looking at)
        # rides the card and the whitelist keeps it through the contract.
        state = self._state()
        sim.queue_meeting(state, 'Sync', 'pressoffice', 'ben', ['ada'],
                          now_ms=1000, screen='library/skills/plan.md')
        card = state['workQueue'][0]
        self.assertEqual(card['screen'], 'library/skills/plan.md')
        self.assertIn('screen', card)

    def test_screen_defaults_to_none_and_collapses_whitespace(self):
        state = self._state()
        sim.queue_meeting(state, 'Sync', 'pressoffice', 'ben', ['ada'],
                          now_ms=1000)
        self.assertIsNone(state['workQueue'][0]['screen'])
        sim.queue_meeting(state, 'Sync2', 'pressoffice', 'ben', ['ada'],
                          now_ms=1001, screen='   ')
        self.assertIsNone(state['workQueue'][1]['screen'])

    def test_optional_attendees_ride_the_card(self):
        # Slice 3.7: optional attendees ride as a SEPARATE list (the
        # required `attendees` list and all of its existing readers stay
        # intact), and the whitelist keeps them through the contract.
        state = self._state()
        sim.queue_meeting(state, 'Sync', 'pressoffice', 'ben', ['ada'],
                          now_ms=1000, optional_attendees=['eli', ''])
        card = state['workQueue'][0]
        self.assertEqual(card['attendees'], ['ada'])
        self.assertEqual(card['optionalAttendees'], ['eli'])
        self.assertIn('optionalAttendees', card)

    def test_optional_attendees_default_to_empty(self):
        state = self._state()
        sim.queue_meeting(state, 'Sync', 'pressoffice', 'ben', ['ada'],
                          now_ms=1000)
        self.assertEqual(state['workQueue'][0]['optionalAttendees'], [])

    def test_free_optional_attendee_kept_on_the_card(self):
        state = self._state()
        state['agents']['eli'] = {'id': 'eli', 'name': 'Eli',
                                  'teamId': 'eli'}
        sim.queue_meeting(state, 'Sync', 'pressoffice', 'ben', ['ada'],
                          now_ms=1000, optional_attendees=['eli'])
        self.assertEqual(state['workQueue'][0]['optionalAttendees'], ['eli'])

    def test_busy_optional_attendee_dropped_not_deferred(self):
        # Optional eli is task-busy: dropped, and the REQUIRED ada's free
        # status still lets the meeting mint (no defer from the optional).
        state = self._state()
        state['agents']['eli'] = {'id': 'eli', 'name': 'Eli',
                                  'teamId': 'eli', 'task': 't9'}
        state['tasks'] = {'t9': {'id': 't9', 'title': 'x',
                                 'status': 'working'}}
        card = sim.queue_meeting(state, 'Sync', 'pressoffice', 'ben',
                                 ['ada'], now_ms=1000,
                                 optional_attendees=['eli'])
        self.assertIsNotNone(card)
        self.assertEqual(state['workQueue'][0]['optionalAttendees'], [])

    def test_ceremony_busy_optional_does_not_defer_the_meeting(self):
        state = self._state()
        state['agents']['eli'] = {'id': 'eli', 'name': 'Eli',
                                  'teamId': 'eli'}
        state['sprints'] = {'s1': {'id': 's1', 'name': 'S',
                                   'status': 'active',
                                   'teamIds': ['eli']}}
        card = sim.queue_meeting(state, 'Sync', 'pressoffice', 'ben',
                                 ['ada'], now_ms=1000,
                                 optional_attendees=['eli'])
        self.assertIsNotNone(card)
        self.assertEqual(state['workQueue'][0]['optionalAttendees'], [])


if __name__ == '__main__':
    unittest.main()
