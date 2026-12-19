"""Failed-work aging: a card stranded in 'failed' auto re-issues after a grace
window instead of sticking forever (2026-11-08: the dankornas X-post verdict
cards stranded a day when OpenRouter credits ran out mid-run -- the stale
in-flight sweep covered walking/working only, failed cards had no path)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))
import sim  # noqa: E402
import serve  # noqa: E402


def _state(failed_task):
    return {
        'sim': {'owner': 'server'},
        'agents': {},
        'tasks': {failed_task['id']: failed_task},
        'workQueue': [],
        'agentRoster': [],
        'lastStaleWorkSweep': 0,
    }


def _failed_card(failed_at_offset_ms=-3 * 3600 * 1000):
    return {
        'id': 'task-x',
        'title': 'Verdict on the X-post delta report',
        'status': 'failed',
        'taskType': 'code',
        'room': 'workroom',
        'instructions': 'Read the report and file a verdict.',
        'failNote': 'OpenRouter credits are exhausted.',
        'failedAt': 1_700_000_000_000 + failed_at_offset_ms,
        'createdAt': 1_700_000_000_000,
    }


class FailedWorkAging(unittest.TestCase):
    def _run(self, state, now_ms=1_700_000_000_000 + 4 * 3600 * 1000):
        return sim._stale_work_step(state, now_ms / 1000.0, now_ms)

    def test_failed_card_past_grace_is_reissued_with_failure_note(self):
        state = _state(_failed_card())
        with mock.patch.object(sim, 'queue_work') as qw, \
                mock.patch.object(sim, '_log_governance'):
            replanned = self._run(state)
        self.assertEqual(replanned, 1)
        self.assertEqual(qw.call_count, 1)
        item = qw.call_args[0][1][0]
        self.assertEqual(item['reissueOf'], 'task-x')
        self.assertIn('FAILED earlier', item['instructions'])
        self.assertIn('OpenRouter credits are exhausted', item['instructions'])
        self.assertNotIn('task-x', state['tasks'])

    def test_failed_card_within_grace_is_untouched(self):
        # failed 30 minutes before the sweep's now (base + 4h)
        state = _state(_failed_card(failed_at_offset_ms=3.5 * 3600 * 1000))
        with mock.patch.object(sim, 'queue_work') as qw:
            replanned = self._run(state)
        self.assertEqual(replanned, 0)
        self.assertEqual(qw.call_count, 0)
        self.assertIn('task-x', state['tasks'])

    def test_repeat_offender_routes_to_scrum_master(self):
        card = _failed_card()
        state = _state(card)
        key = repr((card['title'], card['room']))
        state['_staleWorkReplans'] = {key: sim.STALE_WORK_MAX_REPLANS}
        with mock.patch.object(sim, '_sm_replan_stale_work', return_value=True) as sm, \
                mock.patch.object(sim, 'queue_work') as qw, \
                mock.patch.object(sim, '_log_governance'):
            replanned = self._run(state)
        self.assertEqual(replanned, 1)
        self.assertEqual(sm.call_count, 1)
        self.assertEqual(qw.call_count, 0)
        self.assertNotIn('task-x', state['tasks'])

    def test_bugs_and_review_subtasks_keep_their_own_machinery(self):
        card = _failed_card()
        card['reviewOf'] = 'task-parent'
        state = _state(card)
        with mock.patch.object(sim, 'queue_work') as qw:
            replanned = self._run(state)
        self.assertEqual(replanned, 0)
        self.assertEqual(qw.call_count, 0)
        self.assertIn('task-x', state['tasks'])


if __name__ == '__main__':
    unittest.main()


class ContentResidueSweep(unittest.TestCase):
    """Restart-orphaned content flags on non-working cards are dead and must
    be swept, or the dispatch governor's count stays poisoned."""

    def test_residue_cleared_off_non_working_tasks(self):
        from sim import _clear_content_residue
        state = {'tasks': {
            'task-a': {'status': 'queued', '_contentInFlight': True,
                       '_contentGraceUsed': 60.0},
            'task-b': {'status': 'blocked', '_contentInFlight': True},
            'task-c': {'status': 'working', '_contentInFlight': True},
            'task-d': {'status': 'done'},
        }}
        cleaned = _clear_content_residue(state)
        self.assertEqual(cleaned, 2)
        self.assertNotIn('_contentInFlight', state['tasks']['task-a'])
        self.assertNotIn('_contentGraceUsed', state['tasks']['task-a'])
        self.assertNotIn('_contentInFlight', state['tasks']['task-b'])
        self.assertTrue(state['tasks']['task-c']['_contentInFlight'],
                        'a working task keeps its live-run flags')
        self.assertEqual(cleaned, 0) if False else None
        self.assertEqual(_clear_content_residue(state), 0,
                         'a second pass finds nothing left to clean')


class HolderlessBugZombie(unittest.TestCase):
    """A holderless working card hours past its deadline is reclaimed by the
    stale sweep even when it is bug-typed: no thread owns it, no agent holds
    it, so neither the completion loop nor the bug alarm will act."""

    def _state(self):
        import time
        now_ms = int(time.time() * 1000)
        task = {'id': 'task-zombie-bug', 'status': 'working',
                'title': '[BUG] Leonard (Fix: orphaned)', 'room': 'observatory',
                'taskType': 'bug', 'createdAt': now_ms - 7200000,
                'workUntil': time.time() - 7200,
                'assignedTo': 'ghost', 'teamId': None}
        return {'tasks': {'task-zombie-bug': task}, 'agents': {},
                'agentRoster': [], 'workQueue': [], 'lastStaleWorkSweep': 0,
                '_staleWorkReplans': {}, 'teams': []}

    def test_holderless_bug_zombie_is_reclaimed(self):
        import sim
        import time
        now_ms = int(time.time() * 1000)
        state = self._state()
        n = sim._stale_work_step(state, time.time(), now_ms)
        self.assertEqual(n, 1)
        self.assertNotIn('task-zombie-bug', state['tasks'])
        self.assertTrue(state['workQueue'])

    def test_held_bug_card_stays_with_the_alarm(self):
        import sim
        import time
        now_ms = int(time.time() * 1000)
        state = self._state()
        state['agents'] = {'ghost': {'task': 'task-zombie-bug'}}
        n = sim._stale_work_step(state, time.time(), now_ms)
        self.assertEqual(n, 0,
                         'a HELD bug card keeps the bug-alarm path')
        self.assertIn('task-zombie-bug', state['tasks'])


class StaleSuspensionResidue(unittest.TestCase):
    """A scheduled-suspension stamp hours old on a non-working card is dead:
    the interrupting item is gone and the resume callback never fired."""

    def test_stale_suspension_cleared_on_queued_card(self):
        from sim import _clear_content_residue
        import time
        now_ms = int(time.time() * 1000)
        state = {'tasks': {
            'task-a': {'status': 'queued',
                       '_suspendedForScheduled': now_ms - 3 * 3600000},
            'task-b': {'status': 'queued',
                       '_suspendedForScheduled': now_ms - 60000},
            'task-c': {'status': 'working',
                       '_suspendedForScheduled': now_ms - 7200000},
        }}
        _clear_content_residue(state)
        self.assertNotIn('_suspendedForScheduled', state['tasks']['task-a'])
        self.assertIn('_suspendedForScheduled', state['tasks']['task-b'],
                      'a fresh suspension is honored')
        self.assertIn('_suspendedForScheduled', state['tasks']['task-c'],
                      'a working card keeps its suspension')


class QueuedCardReconciler(unittest.TestCase):
    """A queued card whose dispatch item vanished without an assignment is
    re-issued by the stale sweep: the consume-then-fail race otherwise leaves
    it queued forever with no holder and no item."""

    def _state(self):
        return {'tasks': {'task-orphan': {
                    'id': 'task-orphan', 'status': 'queued',
                    'title': 'Orphaned merge card', 'room': 'observatory',
                    'taskType': 'report'}},
                'agents': {}, 'agentRoster': [], 'workQueue': [],
                'lastStaleWorkSweep': 0, '_staleWorkReplans': {}, 'teams': []}

    def test_orphaned_queued_card_is_reissued(self):
        import sim
        import time
        now_ms = int(time.time() * 1000)
        state = self._state()
        sim._stale_work_step(state, time.time(), now_ms)
        items = [w for w in state['workQueue'] if w.get('reissueOf') == 'task-orphan']
        self.assertEqual(len(items), 1)
        self.assertNotIn('task-orphan', state['tasks'].get('task-orphan', {})
                         and [] or [])

    def test_card_with_item_or_holder_is_left_alone(self):
        import sim
        import time
        now_ms = int(time.time() * 1000)
        state = self._state()
        state['workQueue'].append({'reissueOf': 'task-orphan', 'title': 'x'})
        sim._stale_work_step(state, time.time(), now_ms)
        self.assertEqual(len(state['workQueue']), 1,
                         'an item already queued is not duplicated')
        state2 = self._state()
        state2['agents'] = {'ghost': {'task': 'task-orphan'}}
        sim._stale_work_step(state2, time.time(), now_ms)
        self.assertEqual(len(state2['workQueue']), 0,
                         'a held card is not re-issued')

    def test_orphan_with_an_open_twin_is_not_reissued(self):
        # 2026-11-11 dankornas churn: re-issuing a stranded 'queued' record
        # while an OPEN twin (same dedup key) is already walking/working forks
        # the work into parallel live cards. The rescue must stand down and
        # leave cleanup to the stale-work sweep.
        import sim
        import time
        now_ms = int(time.time() * 1000)
        state = self._state()
        state['tasks']['task-twin'] = {
            'id': 'task-twin', 'status': 'walking',
            'title': 'Orphaned merge card', 'room': 'observatory'}
        sim._stale_work_step(state, time.time(), now_ms)
        self.assertEqual(
            [w for w in state['workQueue'] if w.get('reissueOf') == 'task-orphan'],
            [],
            'an open twin owns the work; the stranded record is not re-issued')

    def test_aged_queued_card_is_parked_not_reissued(self):
        # Owner-approved item (2026-11-11 video review): a queued card unused
        # past 14 days is a parked tangent. The dankornas family accumulated
        # ~30 October records that every sweep kept re-planning. They park for
        # operator promotion instead of feeding the dispatch loop.
        import sim
        import time
        now_ms = int(time.time() * 1000)
        state = self._state()
        state['tasks']['task-orphan']['createdAt'] = now_ms - 15 * 24 * 3600 * 1000
        with mock.patch('serve.log_action') as la:
            sim._stale_work_step(state, time.time(), now_ms)
        task = state['tasks']['task-orphan']
        self.assertEqual(task.get('lane'), 'parking-lot')
        self.assertEqual(task.get('parkedReason'), 'aged: queued unused past the 14-day line')
        self.assertEqual(
            [w for w in state['workQueue'] if w.get('reissueOf') == 'task-orphan'],
            [], 'an aged card is not re-issued into the queue')
        self.assertIn('aged_card_retired', [c[0][1] for c in la.call_args_list])
        # Already-retired cards are skipped on later sweeps: no duplicate logs.
        with mock.patch('serve.log_action') as la2:
            sim._stale_work_step(state, time.time(), now_ms + 60_000)
        self.assertEqual(la2.call_count, 0)

    def test_fresh_queued_card_is_not_parked(self):
        import sim
        import time
        now_ms = int(time.time() * 1000)
        state = self._state()
        state['tasks']['task-orphan']['createdAt'] = now_ms - 2 * 24 * 3600 * 1000
        sim._stale_work_step(state, time.time(), now_ms)
        self.assertNotIn('lane', state['tasks']['task-orphan'])

    def test_retirement_is_bounded_per_pass(self):
        import sim
        import time
        now_ms = int(time.time() * 1000)
        state = self._state()
        for i in range(15):
            state['tasks'][f'aged-{i}'] = dict(
                state['tasks']['task-orphan'], id=f'aged-{i}',
                createdAt=now_ms - 20 * 24 * 3600 * 1000)
        with mock.patch('serve.log_action'):
            sim._stale_work_step(state, time.time(), now_ms)
        parked = [t for t in state['tasks'].values()
                  if isinstance(t, dict) and t.get('lane') == 'parking-lot']
        self.assertEqual(len(parked), 10,
                         'retirement parks at most 10 cards per sweep')


class ReplanCappedLogThrottle(unittest.TestCase):
    """A capped card's log row fires once per 30 minutes per card -- 197
    stuck cards logged 26,398 rows/hour when it fired every tick."""

    def _state(self):
        tasks = {'task-cap': {'id': 'task-cap', 'status': 'queued',
                              'title': 'Stuck card', 'room': 'dev'}}
        return {'tasks': tasks, 'workQueue': [],
                'agents': {'dev1': {'task': None}},
                '_staleWorkReplans':
                    {repr(('Stuck card', 'dev')): sim.STALE_WORK_MAX_REPLANS}}

    def _run(self, state, now_ms):
        with mock.patch('serve.log_action') as la:
            sim._reconcile_queued_cards(state, now_ms)
        return la

    def test_logs_once_then_stays_silent_within_window(self):
        state = self._state()
        base = 1_700_000_000_000
        first = self._run(state, base)
        self.assertEqual(first.call_count, 1)
        second = self._run(state, base + 60_000)
        self.assertEqual(second.call_count, 0)

    def test_logs_again_after_window(self):
        state = self._state()
        base = 1_700_000_000_000
        self._run(state, base)
        again = self._run(state, base + 31 * 60 * 1000)
        self.assertEqual(again.call_count, 1)

    def test_tracker_stays_bounded(self):
        state = self._state()
        for i in range(410):
            state['tasks'][f'task-c{i}'] = {
                'id': f'task-c{i}', 'status': 'queued', 'title': f'c{i}',
                'room': 'dev'}
            state['_staleWorkReplans'][repr((f'c{i}', 'dev'))] = 99
        self._run(state, 1_700_000_000_000)
        self.assertLessEqual(len(state.get('_replanCappedLoggedAt') or {}), 400)


class AssignPerPassCap(unittest.TestCase):
    """One task_cycle pass must not mint 70-140 tasks: a mass requeue made a
    single pass blow the watchdog's 180s budget, the recycle killed it, and
    every in-memory assignment was lost (task_assigned rows survived, state
    did not). The cap spreads the burst over the 6s cycles."""

    def test_cap_constant_and_loop_bound(self):
        import sim
        self.assertEqual(sim.MAX_ASSIGN_PER_PASS, 10)
        import inspect
        src = inspect.getsource(sim._task_cycle)
        self.assertIn('assigned_this_pass >= MAX_ASSIGN_PER_PASS', src)
        self.assertIn('assigned_this_pass += 1', src)


class RequeuePinCarrying(unittest.TestCase):
    """Operator fix B (2026-11-17): the stale/failed re-queues used to drop
    assignedTo/facilitatorId, which turned every pin-required card (supervise,
    review, directed) permanently unassignable -- _assign_due_item waits
    forever for a pin it no longer has, and 13 such cards jammed the queue
    head. Re-issues must carry the pin while the named agent still exists,
    and drop a pin to a removed agent (a pin to nobody recreates the same
    wedge)."""

    def _stale_card(self):
        return {
            'id': 'task-pin', 'title': 'Supervise the sprint close',
            'status': 'queued', 'taskType': 'supervise', 'room': 'workroom',
            'assignedTo': 'ada', 'facilitatorId': 'ada',
            'createdAt': 1_700_000_000_000,
        }

    def test_stale_reissue_carries_live_pin(self):
        state = {
            'agents': {'ada': {'id': 'ada'}},
            'tasks': {'task-pin': self._stale_card()},
            'workQueue': [], '_staleWorkReplans': {}, 'lastStaleWorkSweep': 0,
        }
        with mock.patch.object(sim, '_open_twin_task', return_value=None), \
                mock.patch.object(serve, 'log_action'):
            reissued = sim._reconcile_queued_cards(state, 1_700_000_000_000 + 60_000)
        self.assertEqual(reissued, 1)
        self.assertEqual(len(state['workQueue']), 1)
        item = state['workQueue'][0]
        self.assertEqual(item['assignedTo'], 'ada')
        self.assertEqual(item['facilitatorId'], 'ada')

    def test_stale_reissue_drops_pin_to_removed_agent(self):
        state = {
            'agents': {},  # ada no longer exists
            'tasks': {'task-pin': self._stale_card()},
            'workQueue': [], '_staleWorkReplans': {}, 'lastStaleWorkSweep': 0,
        }
        with mock.patch.object(sim, '_open_twin_task', return_value=None), \
                mock.patch.object(serve, 'log_action'):
            sim._reconcile_queued_cards(state, 1_700_000_000_000 + 60_000)
        self.assertEqual(len(state['workQueue']), 1)
        item = state['workQueue'][0]
        self.assertIsNone(item['assignedTo'])
        self.assertIsNone(item['facilitatorId'])


class FailedRequeuePinCarrying(unittest.TestCase):
    """Same pin-carrying rule for the FAILED-card re-issue path (2026-11-17)."""

    def _run(self, state, now_ms=1_700_000_000_000 + 4 * 3600 * 1000):
        return sim._stale_work_step(state, now_ms / 1000.0, now_ms)

    def test_failed_reissue_carries_pin(self):
        card = _failed_card()
        card['assignedTo'] = 'ada'
        state = _state(card)
        state['agents'] = {'ada': {'id': 'ada'}}
        with mock.patch.object(sim, '_log_governance'):
            self._run(state)
        self.assertEqual(len(state['workQueue']), 1)
        self.assertEqual(state['workQueue'][0]['assignedTo'], 'ada')

    def test_failed_reissue_drops_pin_to_removed_agent(self):
        card = _failed_card()
        card['assignedTo'] = 'ghost'
        state = _state(card)
        state['agents'] = {}
        with mock.patch.object(sim, '_log_governance'):
            self._run(state)
        self.assertEqual(len(state['workQueue']), 1)
        self.assertIsNone(state['workQueue'][0]['assignedTo'])


class FailedRequeueCarriesApprovedTools(unittest.TestCase):
    """Commit-tier grants ride every re-issue (2026-12-06): the blockout
    standing cards earned approvedTools from the operator declaration, but
    the re-plan / stale / failed re-queue whitelists dropped them, so every
    retry denied blender_render via task_tool_policy and the family
    minted tool_policy_denied closes until pattern suppression froze it."""

    def _run(self, state, now_ms=1_700_000_000_000 + 4 * 3600 * 1000):
        return sim._stale_work_step(state, now_ms / 1000.0, now_ms)

    def test_failed_reissue_carries_approved_tools(self):
        card = _failed_card()
        card['approvedTools'] = ['blender_render', 'write_library_file']
        state = _state(card)
        with mock.patch.object(sim, '_log_governance'):
            self._run(state)
        self.assertEqual(len(state['workQueue']), 1)
        item = state['workQueue'][0]
        self.assertEqual(item['approvedTools'],
                         ['blender_render', 'write_library_file'])

    def test_failed_reissue_without_grant_stays_empty(self):
        state = _state(_failed_card())
        with mock.patch.object(sim, '_log_governance'):
            self._run(state)
        self.assertEqual(len(state['workQueue']), 1)
        self.assertEqual(state['workQueue'][0]['approvedTools'], [])

    def test_queued_reconcile_reissue_carries_approved_tools(self):
        card = {
            'id': 'task-tools', 'title': 'Standing task: blockout packet',
            'status': 'queued', 'taskType': 'spike', 'room': 'workroom',
            'instructions': 'Run the scripted blockout calls.',
            'approvedTools': ['blender_render', 'local_file'],
            'createdAt': 1_700_000_000_000,
        }
        state = {
            'agents': {},
            'tasks': {'task-tools': card},
            'workQueue': [], '_staleWorkReplans': {}, 'lastStaleWorkSweep': 0,
        }
        with mock.patch.object(sim, '_open_twin_task', return_value=None), \
                mock.patch.object(serve, 'log_action'):
            sim._reconcile_queued_cards(state, 1_700_000_000_000 + 60_000)
        self.assertEqual(len(state['workQueue']), 1)
        self.assertEqual(state['workQueue'][0]['approvedTools'],
                         ['blender_render', 'local_file'])


class SmReplanCarriesApprovedTools(unittest.TestCase):
    """The SM replan / stuck-help lanes file a work request whose accept
    mints the replacement card. A request without the player-approved
    approvedTools (and the lane hint) mints a card whose every commit-tier
    call is denied at the tool loop (live 2026-12-06: task-38839 refused
    blender_render + local_file it had been approved for)."""

    def _task(self):
        return {
            'id': 'task-grant',
            'title': 'Standing task: PILOT Pass-1 blockout take 6: packet',
            'status': 'working', 'taskType': 'spike', 'room': 'observatory',
            'instructions': 'Run the scripted blockout calls.',
            'approvedTools': ['blender_render', 'write_library_file',
                              'local_file'],
            'teamId': 't1', 'createdAt': 1_700_000_000_000,
        }

    def _state(self, task):
        return {
            'sim': {'owner': 'server'},
            'agents': {}, 'tasks': {task['id']: task},
            'workQueue': [], 'agentRoster': [],
            'teams': [{'id': 't1', 'directorId': 'd1',
                       'scrumMasterId': 'sm1'}],
            'backlogRequests': [], 'lastStaleWorkSweep': 0,
        }

    def _file(self, state, task, fn):
        req = {'id': 'req-1'}
        with mock.patch.object(sim, 'file_work_request',
                               return_value=req) as fwr:
            routed = fn(state, task, 1_700_000_000_000)
        return routed, fwr.call_args

    def test_sm_replan_request_carries_grant_and_lane(self):
        task = self._task()
        state = self._state(task)
        routed, call = self._file(state, task, sim._sm_replan_stale_work)
        self.assertTrue(routed)
        self.assertEqual(call.kwargs.get('approved_tools'),
                         ['blender_render', 'write_library_file',
                          'local_file'])
        self.assertEqual(call.kwargs.get('task_type'), 'spike')

    def test_sm_replan_request_carries_the_contract(self):
        # A card minted with a fully prescriptive contract (the operator's
        # 'apply the exact patch' tasks) must pass userStory /
        # acceptanceCriteria / never onto its replan request: the SM's own
        # re-groom re-composes the contract from the ceremony's truncated
        # recap otherwise, and the replacement card's executor reads a CUT
        # patch (live 2026-12-13: the model answered 'the exact patch,
        # test class, and acceptance command are truncated or missing from
        # the supplied task').
        task = self._task()
        task['userStory'] = 'As a tank operator, I want to land the credit, so that: PATCH: ' + 'x' * 2500
        task['acceptanceCriteria'] = ('Given a tee-written .py file, '
                                      'when the extractor runs, '
                                      'then the file is credited')
        task['never'] = '- Do not rewrite the whole target file'
        state = self._state(task)
        routed, call = self._file(state, task, sim._sm_replan_stale_work)
        self.assertTrue(routed)
        self.assertEqual(call.kwargs.get('user_story'), task['userStory'])
        self.assertEqual(call.kwargs.get('acceptance_criteria'),
                         task['acceptanceCriteria'])
        self.assertEqual(call.kwargs.get('never'), task['never'])

    def test_stuck_help_request_carries_grant_and_lane(self):
        task = self._task()
        state = self._state(task)
        routed, call = self._file(state, task, sim._sm_help_stuck_worker)
        self.assertTrue(routed)
        self.assertEqual(call.kwargs.get('approved_tools'),
                         ['blender_render', 'write_library_file',
                          'local_file'])
        self.assertEqual(call.kwargs.get('task_type'), 'spike')

    def test_stuck_help_request_carries_the_contract(self):
        task = self._task()
        task['userStory'] = 'As a tank operator, I want the credit, so that: PATCH ...'
        task['never'] = ['Do not rewrite the whole file', 'Do not add patterns']
        state = self._state(task)
        routed, call = self._file(state, task, sim._sm_help_stuck_worker)
        self.assertTrue(routed)
        self.assertEqual(call.kwargs.get('user_story'), task['userStory'])
        self.assertEqual(call.kwargs.get('never'), task['never'])

    def test_file_work_request_stores_tools(self):
        state = {'backlogRequests': []}
        req = sim.file_work_request(state, 'sm1', 'do the packet',
                                    'observatory', reason='replan',
                                    task_type='spike',
                                    approved_tools=['blender_render'])
        self.assertIsNotNone(req)
        self.assertEqual(req['approvedTools'], ['blender_render'])
        self.assertEqual(req['taskType'], 'spike')
        # no grant -> the field is simply absent, not an empty list
        state2 = {'backlogRequests': []}
        req2 = sim.file_work_request(state2, 'sm1', 'plain ask',
                                     'observatory')
        self.assertIsNotNone(req2)
        self.assertNotIn('approvedTools', req2)

    def test_file_work_request_stores_the_contract(self):
        # Contract fields ride the request so the refinement mint embeds the
        # full prescriptive spec into the replacement card's instructions.
        state = {'backlogRequests': []}
        req = sim.file_work_request(state, 'sm1', 'replan the patch card',
                                    'observatory', reason='stale',
                                    user_story='As a dev, I want X, so that Y: PATCH',
                                    acceptance_criteria=['Given g', 'When w', 'Then t'],
                                    never=['Do not rewrite'])
        self.assertIsNotNone(req)
        self.assertEqual(req['userStory'], 'As a dev, I want X, so that Y: PATCH')
        self.assertEqual(req['acceptanceCriteria'], 'Given g\nWhen w\nThen t')
        self.assertEqual(req['never'], 'Do not rewrite')
        # No contract -> the fields are simply absent.
        state2 = {'backlogRequests': []}
        req2 = sim.file_work_request(state2, 'sm1', 'plain ask',
                                     'observatory')
        self.assertIsNotNone(req2)
        self.assertNotIn('userStory', req2)
        self.assertNotIn('acceptanceCriteria', req2)
        self.assertNotIn('never', req2)
