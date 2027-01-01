"""DEV-259 (operator, 2026-12-15): the groom judge rejected two consecutive
player-authored operator orders (ELI-50/ELI-51) at p=0.84 within 30s of
filing, with only boilerplate in the decline mail. Acceptance criteria:

1. A player-authored card with acceptance criteria, when groomed, is either
   accepted or escalated to the player with a stated reason -- NEVER a bare
   reject.
2. An accepted work request with no task minted within 30 minutes is
   flagged or reminted by a stale-work sweep.

NEVER: change the JEV model or its budget.
"""

import unittest
import unittest.mock

import serve
import sim


_RESOLVE_MOCKS = (
    unittest.mock.patch.object(sim.comprehension, 'comprehend_batch',
                               return_value={}),
    unittest.mock.patch.object(sim, '_overrun_factor_for', return_value=1.0),
    unittest.mock.patch.object(sim, 'budget_usd_for_task', return_value=1.0),
    unittest.mock.patch.object(sim, '_refinement_context_for_room',
                               return_value=''),
    unittest.mock.patch.object(sim, '_reassign_rolled_over_cards'),
    unittest.mock.patch.object(sim, '_restore_refinement_agent'),
    unittest.mock.patch('serve.log_action'),
    unittest.mock.patch('serve.log_refinement_digest'),
)


def _player_req(**extra):
    req = {'id': 'r1', 'status': 'pending', 'filedBy': 'player',
           'room': 'pressoffice', 'title': 'Operator order', 'reason': 'why',
           'issueKey': 'ELI-99', 'teamId': 't1'}
    req.update(extra)
    return req


def _state(req):
    return {'agents': {'sm': {'name': 'SM'}},
            'agentRoster': [{'id': 'sm', 'name': 'SM'}],
            'backlogRequests': [req], 'tasks': {}, 'workQueue': [],
            'teams': [{'id': 't1', 'name': 'Press Office'}]}


class TestOperatorOrderOverride(unittest.TestCase):
    """Criterion 1: the judge's reject on a player-authored card is an
    objection to record, never a decision to enforce."""

    def test_judge_reject_is_overridden_to_accept_with_notice(self):
        req = _player_req()
        state = _state(req)
        pending = {'scrumMasterId': 'sm', 'reqIds': ['r1'], 'teamId': 't1'}
        with _RESOLVE_MOCKS[0], _RESOLVE_MOCKS[1], _RESOLVE_MOCKS[2], \
                _RESOLVE_MOCKS[3], _RESOLVE_MOCKS[4], _RESOLVE_MOCKS[5], \
                _RESOLVE_MOCKS[6] as log_action, _RESOLVE_MOCKS[7]:
            sim._resolve_refinement(
                state, pending, 1000,
                decider=lambda instructions, criteria: 'reject',
                reader=lambda r: None)
        self.assertEqual(req['status'], 'accepted',
                         'a bare reject must never land on an operator order')
        self.assertEqual(len(state['workQueue']), 1, 'the card minted')
        self.assertTrue(state['workQueue'][0].get('playerAuthored'),
                        'the minted card keeps its player-authority tag')
        carryaways = [call for call in log_action.call_args_list
                      if call.args[1:2] == ('refinement_carryaway',)]
        details = [call.args[2] for call in carryaways
                   if call.args[2].get('request') == 'r1']
        self.assertTrue(details, 'carryaway decision logged')
        self.assertTrue(details[0].get('playerOverrideAccepted'),
                        'the override is durable and queryable')
        self.assertNotIn('selfProposedRejected', details[0],
                         'an operator order is not agent proposal churn')
        notes = [n for n in state.get('playerInbox', [])
                 if 'objection' in (n.get('answer') or '')]
        self.assertTrue(notes, 'the player sees the stated objection')

    def test_outage_fallback_reject_is_also_overridden(self):
        """An unavailable judge is not consent to drop an operator order."""
        req = _player_req(room='unknown-room')
        state = _state(req)
        pending = {'scrumMasterId': 'sm', 'reqIds': ['r1'], 'teamId': 't1'}
        with _RESOLVE_MOCKS[0], _RESOLVE_MOCKS[1], _RESOLVE_MOCKS[2], \
                _RESOLVE_MOCKS[3], _RESOLVE_MOCKS[4], _RESOLVE_MOCKS[5], \
                _RESOLVE_MOCKS[6], _RESOLVE_MOCKS[7]:
            sim._resolve_refinement(
                state, pending, 1000,
                decider=lambda instructions, criteria: None,
                reader=lambda r: None)
        self.assertEqual(req['status'], 'accepted')

    def test_pattern_suppression_still_rejects_player_card(self):
        """The 3-strikes-in-24h guard is budget + dedup protection, not a
        judgment call: it wins over the operator override."""
        req = _player_req()
        state = _state(req)
        pending = {'scrumMasterId': 'sm', 'reqIds': ['r1'], 'teamId': 't1'}
        with _RESOLVE_MOCKS[0], _RESOLVE_MOCKS[1], _RESOLVE_MOCKS[2], \
                _RESOLVE_MOCKS[3], _RESOLVE_MOCKS[4], _RESOLVE_MOCKS[5], \
                _RESOLVE_MOCKS[6], _RESOLVE_MOCKS[7], \
                unittest.mock.patch.object(sim, '_card_pattern_suppressed',
                                           return_value='x3-strikes'):
            sim._resolve_refinement(
                state, pending, 1000,
                decider=lambda instructions, criteria: 'reject',
                reader=lambda r: None)
        self.assertEqual(req['status'], 'rejected')

    def test_agent_authored_judge_reject_still_rejects(self):
        """The override is scoped to operator orders: agent-filed cards keep
        the judge's decision unchanged."""
        req = _player_req(filedBy='cora')
        state = _state(req)
        pending = {'scrumMasterId': 'sm', 'reqIds': ['r1'], 'teamId': 't1'}
        with _RESOLVE_MOCKS[0], _RESOLVE_MOCKS[1], _RESOLVE_MOCKS[2], \
                _RESOLVE_MOCKS[3], _RESOLVE_MOCKS[4], _RESOLVE_MOCKS[5], \
                _RESOLVE_MOCKS[6], _RESOLVE_MOCKS[7]:
            sim._resolve_refinement(
                state, pending, 1000,
                decider=lambda instructions, criteria: 'reject',
                reader=lambda r: None)
        self.assertEqual(req['status'], 'rejected')

    def test_accept_stamps_the_accepted_at_clock(self):
        """Criterion 2 needs an accepted-at stamp to measure the 30 minutes."""
        req = _player_req()
        state = _state(req)
        pending = {'scrumMasterId': 'sm', 'reqIds': ['r1'], 'teamId': 't1'}
        with _RESOLVE_MOCKS[0], _RESOLVE_MOCKS[1], _RESOLVE_MOCKS[2], \
                _RESOLVE_MOCKS[3], _RESOLVE_MOCKS[4], _RESOLVE_MOCKS[5], \
                _RESOLVE_MOCKS[6], _RESOLVE_MOCKS[7]:
            sim._resolve_refinement(
                state, pending, 1000,
                decider=lambda instructions, criteria: 'accept',
                reader=lambda r: None)
        self.assertEqual(req.get('acceptedAt'), 1000)


class TestStaleAcceptedSweep(unittest.TestCase):
    """Criterion 2: accepted-but-never-minted cards get flagged."""

    def _run_sweep(self, state, now_ms):
        with unittest.mock.patch('serve.log_action') as log_action:
            sim._stale_accepted_sweep(state, now_ms)
        return log_action

    def test_stale_accepted_request_is_flagged_once(self):
        req = _player_req(status='accepted', acceptedAt=1000 - 31 * 60_000)
        state = _state(req)
        state['lastStaleAcceptedSweepAt'] = 1000 - 10 * 60_000
        log_action = self._run_sweep(state, 1000)
        self.assertTrue(req.get('staleFlaggedAt'))
        notes = [n for n in state.get('playerInbox', [])
                 if 'no task was minted' in (n.get('answer') or '')]
        self.assertTrue(notes)
        self.assertTrue(any(
            call.args[:2] == (None, 'stale_accepted_flagged')
            for call in log_action.call_args_list))
        # Second pass (after the sweep cadence): no nagging.
        log_action2 = self._run_sweep(state, 1000 + 10 * 60_000)
        self.assertEqual(len(state['playerInbox']), 1)
        self.assertFalse(log_action2.call_args_list)

    def test_task_with_matching_issue_key_prevents_the_flag(self):
        req = _player_req(status='accepted', acceptedAt=1000 - 31 * 60_000)
        state = _state(req)
        state['lastStaleAcceptedSweepAt'] = 1000 - 10 * 60_000
        state['tasks'] = {'task-1': {'issueKey': 'ELI-99', 'status': 'working'}}
        self._run_sweep(state, 1000)
        self.assertFalse(req.get('staleFlaggedAt'))

    def test_fresh_accepted_request_is_not_flagged(self):
        req = _player_req(status='accepted', acceptedAt=1000 - 5 * 60_000)
        state = _state(req)
        state['lastStaleAcceptedSweepAt'] = 1000 - 10 * 60_000
        self._run_sweep(state, 1000)
        self.assertFalse(req.get('staleFlaggedAt'))

    def test_legacy_accepted_request_starts_its_grace_at_first_sight(self):
        req = _player_req(status='accepted')
        state = _state(req)
        state['lastStaleAcceptedSweepAt'] = 1000 - 10 * 60_000
        self._run_sweep(state, 1000)
        self.assertEqual(req.get('acceptedAt'), 1000)
        self.assertFalse(req.get('staleFlaggedAt'))

    def test_issue_less_agent_request_is_out_of_scope(self):
        """Without an issueKey there is no falsifiable mint check: the sweep
        must not risk false flags on agent chatter."""
        req = _player_req(status='accepted', acceptedAt=0)
        req.pop('issueKey')
        state = _state(req)
        self._run_sweep(state, 1000)
        self.assertFalse(req.get('staleFlaggedAt'))


class TestStaleWedgeHold(unittest.TestCase):
    """DEV-560: a machinery close inside the wedge lookback is wedge
    evidence, not dead-work evidence -- the sweep holds instead of
    flagging, logs stale_sweep_held once, and flags later only if the
    normal conditions still hold."""

    NOW = 1_800_000_000_000  # realistic epoch ms so the s/ms heuristic holds

    def _archived(self, status='failed', progress_ms=None):
        return {'issueKey': 'DEV-999', 'status': status,
                'lastProgressAt': progress_ms}

    def _sweep(self, state, now_ms, archive):
        with unittest.mock.patch('serve.log_action'), \
                unittest.mock.patch.object(
                    serve, '_TASK_ARCHIVE_LOCK',
                    unittest.mock.MagicMock()), \
                unittest.mock.patch.object(
                    serve, '_task_archive_load_locked',
                    return_value=archive):
            sim._stale_accepted_sweep(state, now_ms)
        return state

    def test_recent_machinery_close_holds_the_flag(self):
        now = self.NOW
        req = _player_req(status='accepted',
                          acceptedAt=now - 31 * 60_000,
                          issueKey='DEV-999')
        state = _state(req)
        state['lastStaleAcceptedSweepAt'] = now - 10 * 60_000
        archive = {'task-9': self._archived(
            progress_ms=now - 30 * 60_000)}
        self._sweep(state, now, archive)
        self.assertFalse(req.get('staleFlaggedAt'))
        self.assertTrue(req.get('staleHeldLogged'))

    def test_hold_logs_once_not_every_pass(self):
        now = self.NOW
        req = _player_req(status='accepted',
                          acceptedAt=now - 31 * 60_000,
                          issueKey='DEV-999')
        state = _state(req)
        archive = {'task-9': self._archived(progress_ms=now - 30 * 60_000)}
        state['lastStaleAcceptedSweepAt'] = now - 10 * 60_000
        with unittest.mock.patch.object(sim, '_log_governance') as gov:
            self._sweep(state, now, archive)
            state['lastStaleAcceptedSweepAt'] = 0
            self._sweep(state, now + 10 * 60_000, archive)
        held = [c for c in gov.call_args_list
                if c.args[2:3] == ('stale_sweep_held',)]
        self.assertEqual(len(held), 1)

    def test_aged_machinery_close_flags_normally(self):
        now = self.NOW
        req = _player_req(status='accepted',
                          acceptedAt=now - 31 * 60_000,
                          issueKey='DEV-999')
        state = _state(req)
        state['lastStaleAcceptedSweepAt'] = now - 10 * 60_000
        archive = {'task-9': self._archived(
            progress_ms=now - 7 * 60 * 60 * 1000)}
        self._sweep(state, now, archive)
        self.assertTrue(req.get('staleFlaggedAt'))

    def test_done_archive_entry_does_not_trip_the_guard(self):
        now = self.NOW
        req = _player_req(status='accepted',
                          acceptedAt=now - 31 * 60_000,
                          issueKey='DEV-999')
        state = _state(req)
        state['lastStaleAcceptedSweepAt'] = now - 10 * 60_000
        archive = {'task-9': self._archived(
            status='done', progress_ms=now - 30 * 60_000)}
        self._sweep(state, now, archive)
        self.assertTrue(req.get('staleFlaggedAt'))

    def test_unreadable_archive_never_trips_the_guard(self):
        now = self.NOW
        req = _player_req(status='accepted',
                          acceptedAt=now - 31 * 60_000,
                          issueKey='DEV-999')
        state = _state(req)
        state['lastStaleAcceptedSweepAt'] = now - 10 * 60_000
        with unittest.mock.patch('serve.log_action'), \
                unittest.mock.patch.object(
                    serve, '_TASK_ARCHIVE_LOCK',
                    side_effect=RuntimeError('boom')):
            sim._stale_accepted_sweep(state, now)
        self.assertTrue(req.get('staleFlaggedAt'))


if __name__ == '__main__':
    unittest.main()
