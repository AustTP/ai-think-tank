"""Tests for the JIRA-like issue register (PREFIX-0128).

The think tank gained a first-class, per-team-issued ticket store fed by
POST /api/intent/issues. This covers the pure sim.py helpers:

1. Required-field validation: `file_issue` refuses to file when any of
   team_id / type / summary / feature / reporter_id is missing, unknown type,
   or the team is unknown.
2. Per-team counter independence, honest keys (DEV-1, DEV-12 -- no leading
   zeros; padding reads as an artificial sequence and is harder to scan), and a
   distinct one-line `title` that defaults to `summary`.
3. Counter survives a "restart" -- a fresh state that re-seeds the same team
   appends the next number, never a collision.
4. Filing also writes into the backlogRequests pipe (tagged issueKey + teamId)
   so the scrum-master refinement ceremony can groom the card into a sprint.
5. `_refinement_team` routes a teamId-tagged request to that team even though
   the filer is the player (no director to derive a team from) -- and still
   falls back to the filer's reporting tree for ordinary work-requests.
6. Prefix set/get: explicit prefix wins over the derived default; clearing
   falls back; invalid prefixes are rejected.
7. Status transition mirrors onto the linked pending backlog request.
8. Description normalization: the two canonical Jira description blocks (user
   story "As a/I want to/so that" and acceptance criteria "Given/When/Then")
   are normalized; a malformed block is dropped rather than stored.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import sim  # noqa: E402

_NOW_MS = 1_725_000_000_000  # 2026-09


def _state(**over):
    base = {
        'sim': {'owner': 'server'},
        'agentRoster': [
            {'id': 'dev', 'name': 'Dev', 'isDirector': True, 'director': None},
            {'id': 'nadia', 'name': 'Nadia', 'isDirector': False, 'director': 'dev'},
            {'id': 'priya', 'name': 'Priya', 'isDirector': False, 'director': 'dev'},
        ],
        'agents': {
            'dev': {'id': 'dev', 'name': 'Dev'},
            'nadia': {'id': 'nadia', 'name': 'Nadia'},
            'priya': {'id': 'priya', 'name': 'Priya'},
        },
        'teams': [
            {'id': 'dev', 'name': "Dev's Crew", 'directorId': 'dev',
             'purpose': 'X', 'members': ['nadia', 'priya'], 'createdAt': 1},
        ],
        'researchTopics': [],
        'tasks': {},
        'workQueue': [],
    }
    base.update(over)
    return base


class IssueDeliverable(unittest.TestCase):
    def test_defaults_from_issue_type(self):
        state = _state()
        bug = sim.file_issue(state, 'dev', 'bug', 'Fix it', 'checkout',
                             'player', now_ms=_NOW_MS)
        spike = sim.file_issue(state, 'dev', 'spike', 'Investigate it',
                               'checkout', 'player', now_ms=_NOW_MS)
        task = sim.file_issue(state, 'dev', 'task', 'Reset the stale cards',
                              'checkout', 'player', now_ms=_NOW_MS)
        self.assertEqual(bug['deliverable'], 'code')
        self.assertEqual(spike['deliverable'], 'report')
        self.assertEqual(task['deliverable'], 'note')
        req = next(r for r in state['backlogRequests']
                   if r.get('issueKey') == spike['key'])
        self.assertEqual(req['deliverable'], 'report')

    def test_explicit_report_deliverable_survives_on_the_issue(self):
        state = _state()
        issue = sim.file_issue(state, 'dev', 'bug', 'Save the report',
                               'checkout', 'player', now_ms=_NOW_MS,
                               deliverable='report')
        self.assertEqual(issue['type'], 'bug')
        self.assertEqual(issue['deliverable'], 'report')

    def test_invalid_deliverable_is_rejected(self):
        state = _state()
        self.assertIsNone(sim.file_issue(
            state, 'dev', 'bug', 'Fix it', 'checkout', 'player',
            now_ms=_NOW_MS, deliverable='nonsense'))


class DeliverableRoundTrip(unittest.TestCase):
    def test_queue_work_preserves_deliverable(self):
        state = {'workQueue': []}
        sim.queue_work(state, [{'title': 'Save the report',
                                'deliverable': 'report'}])
        self.assertEqual(state['workQueue'][0]['deliverable'], 'report')

    def test_queue_work_preserves_team_pin(self):
        state = {'workQueue': []}
        sim.queue_work(state, [{'title': 'Route me to dev',
                                'teamId': 'dev'}])
        self.assertEqual(state['workQueue'][0]['teamId'], 'dev')


class FindingsDedup(unittest.TestCase):
    def _state(self):
        return _state(teams=[
            {'id': 'ben', 'name': "Ben's Crew", 'directorId': 'ben',
             'purpose': 'X', 'members': ['clara'], 'createdAt': 1},
            {'id': 'ada', 'name': "Ada's Crew", 'directorId': 'ada',
             'purpose': 'X', 'members': ['milo'], 'createdAt': 2},
        ], agents={
            'ben': {'id': 'ben', 'name': 'Ben'},
            'ada': {'id': 'ada', 'name': 'Ada'},
            'clara': {'id': 'clara', 'name': 'Clara'},
            'milo': {'id': 'milo', 'name': 'Milo'},
        })

    def test_cross_team_findings_repeat_is_stamped_duplicate(self):
        # 2026-11-08 disk-full chain: 40+ '# Findings:' issues across teams
        # for one root cause. A findings note naming a task id that another
        # team's OPEN findings note already names is stamped duplicateOf.
        st = self._state()
        first = sim.file_issue(st, 'ben', 'bug', 'Findings: task-12289 disk-full chain',
                               'ben-backlog', 'clara',
                               title='# Findings: task-12289 disk-full chain')
        self.assertIsNotNone(first)
        second = sim.file_issue(st, 'ada', 'bug', 'Findings: task-12289 disk-full chain',
                                'ada-backlog', 'milo',
                                title='# Findings: task-12289 disk-full chain parked')
        self.assertIsNotNone(second)
        self.assertEqual(second['duplicateOf'], first['key'])

    def test_non_findings_issue_is_not_cross_team_stamped(self):
        st = self._state()
        first = sim.file_issue(st, 'ben', 'bug', 'Fix disk-full on task-12289',
                               'ben-backlog', 'clara')
        second = sim.file_issue(st, 'ada', 'bug', 'Investigate task-12289 latency',
                                'ada-backlog', 'milo')
        self.assertIsNotNone(first)
        self.assertIsNone(second['duplicateOf'])

    def test_findings_on_a_different_task_is_not_stamped(self):
        st = self._state()
        first = sim.file_issue(st, 'ben', 'bug', 'Findings: task-12289 disk-full chain',
                               'ben-backlog', 'clara',
                               title='# Findings: task-12289 disk-full chain')
        second = sim.file_issue(st, 'ada', 'bug', 'Findings: task-15000 disk-full chain',
                                'ada-backlog', 'milo',
                                title='# Findings: task-15000 disk-full chain')
        self.assertIsNotNone(first)
        self.assertIsNone(second['duplicateOf'])


class IssueValidation(unittest.TestCase):
    def test_requires_team_id(self):
        state = _state()
        self.assertIsNone(sim.file_issue(state, '', 'story', 'do a thing',
                                         'checkout', 'player', now_ms=_NOW_MS))

    def test_requires_type(self):
        state = _state()
        self.assertIsNone(sim.file_issue(state, 'dev', '', 'do a thing',
                                         'checkout', 'player', now_ms=_NOW_MS))

    def test_requires_summary(self):
        state = _state()
        self.assertIsNone(sim.file_issue(state, 'dev', 'story', '   ',
                                         'checkout', 'player', now_ms=_NOW_MS))

    def test_requires_feature(self):
        state = _state()
        self.assertIsNone(sim.file_issue(state, 'dev', 'story', 'do a thing',
                                         '   ', 'player', now_ms=_NOW_MS))

    def test_requires_reporter(self):
        state = _state()
        self.assertIsNone(sim.file_issue(state, 'dev', 'story', 'do a thing',
                                         'checkout', '', now_ms=_NOW_MS))

    def test_rejects_unknown_type(self):
        state = _state()
        self.assertIsNone(sim.file_issue(state, 'dev', 'saga', 'do a thing',
                                         'checkout', 'player', now_ms=_NOW_MS))

    def test_rejects_unknown_team(self):
        state = _state()
        self.assertIsNone(sim.file_issue(state, 'ghost-team', 'story',
                                         'do a thing', 'checkout', 'player',
                                         now_ms=_NOW_MS))


class IssueRoomRouting(unittest.TestCase):
    def test_spike_issue_can_work_from_pressoffice(self):
        state = _state()
        sim.file_issue(state, 'dev', 'spike', 'Investigate pricing',
                       'search', 'player', now_ms=_NOW_MS)
        self.assertEqual(state['backlogRequests'][0]['room'], 'pressoffice')

    def test_story_issue_stays_in_pressoffice(self):
        state = _state()
        sim.file_issue(state, 'dev', 'story', 'Build checkout',
                       'checkout', 'player', now_ms=_NOW_MS)
        self.assertEqual(state['backlogRequests'][0]['room'], 'pressoffice')


class IssueSequencing(unittest.TestCase):
    def test_per_team_counters_independent(self):
        state = _state()
        # Add a second team to prove counters don't collide.
        state['teams'].append({'id': 'nora', 'name': "Nora's Team",
                               'directorId': 'nora', 'purpose': 'Y',
                               'members': [], 'createdAt': 1})
        state['agentRoster'].append({'id': 'nora', 'name': 'Nora',
                                     'isDirector': True, 'director': None})
        dev1 = sim.file_issue(state, 'dev', 'story', 'a', 'checkout',
                              'player', now_ms=_NOW_MS)
        nora1 = sim.file_issue(state, 'nora', 'spike', 'b', 'search',
                               'player', now_ms=_NOW_MS)
        dev2 = sim.file_issue(state, 'dev', 'bug', 'c', 'checkout',
                              'player', now_ms=_NOW_MS)
        self.assertEqual(dev1['key'], 'DEV-1')
        self.assertEqual(nora1['key'], 'NORA-1')
        self.assertEqual(dev2['key'], 'DEV-2')
        self.assertEqual(dev1['teamKey'], 'DEV')
        self.assertEqual(nora1['teamKey'], 'NORA')

    def test_collision_free_across_restart(self):
        # First process files up to 12, then a "restarted" state with the
        # same counter continues at 13 (a stored issue scan never reissues).
        state = _state()
        state.setdefault('issueCounters', {})['DEV'] = 12
        state.setdefault('issues', {})['DEV-12'] = {'key': 'DEV-12',
                                                    'teamId': 'dev'}
        issued = sim.file_issue(state, 'dev', 'story', 'z', 'checkout',
                                'player', now_ms=_NOW_MS)
        self.assertEqual(issued['key'], 'DEV-13')

    def test_no_leading_zeros(self):
        # Story keys have no zero padding -- DEV-1, DEV-2, ..., DEV-12 (not
        # DEV-0001). Leading zeros are dropped per product decision: padding
        # makes keys harder to scan and reads as an artificial sequence.
        state = _state()
        state.setdefault('issueCounters', {})['DEV'] = 11
        issued = sim.file_issue(state, 'dev', 'story', 'z', 'checkout',
                                'player', now_ms=_NOW_MS)
        self.assertEqual(issued['key'], 'DEV-12')

    def test_title_field(self):
        # A player-supplied title is kept distinct from the summary -- it is the
        # one-line scan headline. When omitted it falls back to the summary.
        state = _state()
        explicit = sim.file_issue(state, 'dev', 'story', 'do the thing',
                                  'checkout', 'player', title='Card headline',
                                  now_ms=_NOW_MS)
        self.assertEqual(explicit['title'], 'Card headline')
        self.assertEqual(explicit['summary'], 'do the thing')
        self.assertNotEqual(explicit['title'], explicit['summary'])
        fallback = sim.file_issue(state, 'dev', 'bug', 'just a summary',
                                  'checkout', 'player', now_ms=_NOW_MS)
        self.assertEqual(fallback['title'], 'just a summary')
        # Whitespace-only titles fall back to the summary rather than blank.
        blank = sim.file_issue(state, 'dev', 'spike', 'w title', 'checkout',
                               'player', title='   ', now_ms=_NOW_MS)
        self.assertEqual(blank['title'], 'w title')


class IssueFeedsBacklog(unittest.TestCase):
    def test_filing_writes_backlog_request(self):
        state = _state()
        issue = sim.file_issue(state, 'dev', 'story', 'Ship the thing', 'checkout',
                               'player', now_ms=_NOW_MS)
        reqs = state.get('backlogRequests') or []
        self.assertEqual(len(reqs), 1)
        req = reqs[0]
        self.assertEqual(req['issueKey'], issue['key'])
        self.assertEqual(req['teamId'], 'dev')
        self.assertEqual(req['origin'], 'jira_issue')
        self.assertEqual(req['status'], 'pending')
        self.assertIn(issue['key'], req['id'])
        # Title is decorated with the issue type.
        self.assertEqual(req['title'], '[STORY] Ship the thing')

    def test_authored_title_survives_as_issuetitle(self):
        # The filer's authored headline rides the request as issueTitle so
        # the minted code card carries it verbatim (contract-execution
        # lane markers key off the executor's backlog_item, which is built
        # from the card title).
        state = _state()
        sim.file_issue(state, 'dev', 'bug', 'Executor regex misses writes',
                       'machinery', 'player', now_ms=_NOW_MS,
                       title='Apply the exact patch to _extract_written_python_files')
        req = state['backlogRequests'][0]
        self.assertEqual(req['issueTitle'],
                         'Apply the exact patch to _extract_written_python_files')
        # The decorated backlog-display title is unchanged.
        self.assertEqual(req['title'], '[BUG] Executor regex misses writes')

    def test_no_authored_title_leaves_issuetitle_null(self):
        state = _state()
        sim.file_issue(state, 'dev', 'story', 'Ship the thing', 'checkout',
                       'player', now_ms=_NOW_MS)
        self.assertIsNone(state['backlogRequests'][0]['issueTitle'])

    def test_code_card_mint_carries_authored_title(self):
        # The refinement code-card mint prefers req['issueTitle'] over the
        # decorated summary title, so the executor's backlog_item starts
        # with the filer's exact text.
        state = _state()
        state['teams'][0]['scrumMasterId'] = 'priya'
        state['sim'] = {'owner': 'server', 'rr': {'task': 0}}
        issue = sim.file_issue(state, 'dev', 'bug', 'Executor regex misses writes',
                               'machinery', 'player', now_ms=_NOW_MS,
                               title='Apply the exact patch to _extract_written_python_files')
        pending = {'reqIds': [r['id'] for r in state['backlogRequests']],
                   'scrumMasterId': 'priya', 'people': {}}
        sim._resolve_refinement(state, pending, _NOW_MS + 1000,
                                decider=lambda instructions, criteria: 'accept')
        self.assertEqual(len(state['workQueue']), 1)
        self.assertEqual(state['workQueue'][0]['title'],
                         'Apply the exact patch to _extract_written_python_files')
        self.assertEqual(state['workQueue'][0]['issueKey'], issue['key'])

    def test_refinement_team_routes_player_filed_issue(self):
        # The player files an issue for the dev team: no director graph to
        # derive a team from, so the explicit teamId must route it home.
        state = _state()
        sim.file_issue(state, 'dev', 'story', 'Ship the thing', 'checkout',
                       'player', now_ms=_NOW_MS)
        req = state['backlogRequests'][0]
        team = sim._refinement_team(state, req)
        self.assertIsNotNone(team)
        self.assertEqual(team['id'], 'dev')


class IssueApprovedTools(unittest.TestCase):
    def test_approved_tools_survive_issue_and_backlog(self):
        state = _state()
        issue = sim.file_issue(
            state, 'dev', 'spike', 'Propose a governed edit', 'checkout',
            'player', now_ms=_NOW_MS, assigned_to='nadia',
            approved_tools=['self_edit', 'schedule_dormant_apply'])
        self.assertEqual(issue['approvedTools'],
                         ['self_edit', 'schedule_dormant_apply'])
        req = state['backlogRequests'][-1]
        self.assertEqual(req['approvedTools'],
                         ['self_edit', 'schedule_dormant_apply'])


class IssuePrefix(unittest.TestCase):
    def test_derived_default_prefix(self):
        state = _state()
        self.assertEqual(sim.team_prefix(state, 'dev'), 'DEV')

    def test_explicit_prefix_wins(self):
        state = _state()
        applied = sim.set_team_prefix(state, 'dev', 'DSPPZ')
        self.assertEqual(applied, 'DSPPZ')
        issued = sim.file_issue(state, 'dev', 'story', 'a', 'checkout',
                                'player', now_ms=_NOW_MS)
        self.assertEqual(issued['key'], 'DSPPZ-1')

    def test_clear_prefix_falls_back_to_default(self):
        state = _state()
        state['teams'][0]['prefix'] = 'DSPPZ'
        applied = sim.set_team_prefix(state, 'dev', '')
        self.assertEqual(applied, 'DEV')

    def test_rejects_too_long_prefix(self):
        state = _state()
        self.assertIsNone(sim.set_team_prefix(state, 'dev', 'TOOLONG'))
        self.assertEqual(sim.team_prefix(state, 'dev'), 'DEV')

    def test_unknown_team(self):
        state = _state()
        self.assertIsNone(sim.set_team_prefix(state, 'ghost', 'ABC'))


class IssueStatus(unittest.TestCase):
    def test_status_transition_mirrors_to_backlog(self):
        state = _state()
        issue = sim.file_issue(state, 'dev', 'story', 'Ship it', 'checkout',
                               'player', now_ms=_NOW_MS)
        updated = sim.set_issue_status(state, issue['key'], 'in_progress')
        self.assertEqual(updated['status'], 'in_progress')
        req = state['backlogRequests'][0]
        self.assertEqual(req['status'], 'accepted')
        updated = sim.set_issue_status(state, issue['key'], 'done')
        req = state['backlogRequests'][0]
        self.assertEqual(req['status'], 'resolved')

    def test_unknown_issue_or_invalid_status(self):
        state = _state()
        self.assertIsNone(sim.set_issue_status(state, 'DEV-0001', 'bogus'))
        self.assertIsNone(sim.set_issue_status(state, 'ghost', 'done'))


class IssueDescription(unittest.TestCase):
    def test_user_story_block_normalized(self):
        state = _state()
        issue = sim.file_issue(state, 'dev', 'story', 'Ship checkout',
                               'checkout', 'player',
                               description="As a shopper, I want to pay once, "
                                           "so that I can skip the queue",
                               now_ms=_NOW_MS)
        self.assertEqual(
            issue['userStory'],
            'As a shopper, I want to pay once, so that I can skip the queue')
        self.assertIsNone(issue['acceptanceCriteria'])

    def test_acceptance_criteria_block_normalized(self):
        state = _state()
        issue = sim.file_issue(state, 'dev', 'story', 'Ship checkout',
                               'checkout', 'player',
                               description={'acceptanceCriteria':
                                            'Given a cart, When I check out, '
                                            'Then I see a receipt'},
                               now_ms=_NOW_MS)
        self.assertIsNone(issue['userStory'])
        self.assertEqual(
            issue['acceptanceCriteria'],
            'Given a cart, When I check out, Then I see a receipt')

    def test_both_blocks_dict(self):
        state = _state()
        issue = sim.file_issue(state, 'dev', 'story', 'Ship checkout',
                               'checkout', 'player',
                               description={
                                   'userStory': 'As a shopper, I want to pay once, '
                                                'so that I can skip the queue',
                                   'acceptanceCriteria':
                                       'Given a cart, When I check out, '
                                       'Then I see a receipt'},
                               now_ms=_NOW_MS)
        self.assertIsNotNone(issue['userStory'])
        self.assertIsNotNone(issue['acceptanceCriteria'])

    def test_malformed_block_dropped(self):
        state = _state()
        issue = sim.file_issue(state, 'dev', 'story', 'Ship checkout',
                               'checkout', 'player',
                               description="this is not a real story",
                               now_ms=_NOW_MS)
        self.assertIsNone(issue['userStory'])
        self.assertIsNone(issue['acceptanceCriteria'])
        self.assertIsNone(issue['never'])


class NeverBlock(unittest.TestCase):
    """The NEVER constraints block: hard prohibitions that survive a card
    file_issue -> refinement -> queue -> task into the worker's instructions."""

    def test_dict_never_list_normalized(self):
        state = _state()
        issue = sim.file_issue(state, 'dev', 'story', 'Ship checkout',
                               'checkout', 'player',
                               description={'userStory': 'As a shopper, I want to pay once, '
                                                         'so that I can skip the queue',
                                            'never': ['never touch the live payment table',
                                                      'don\'t emit the card number']},
                               now_ms=_NOW_MS)
        self.assertEqual(issue['never'],
                         '- never touch the live payment table\n- don\'t emit the card number')
        # The constraint travels on the backlog request that feeds refinement.
        req = state['backlogRequests'][0]
        self.assertEqual(req['never'], issue['never'])

    def test_plain_string_never_section_parsed(self):
        state = _state()
        issue = sim.file_issue(state, 'dev', 'story', 'Ship checkout',
                               'checkout', 'player',
                               description=("As a shopper, I want to pay once, "
                                            "so that I can skip the queue\n\n"
                                            "NEVER:\n"
                                            "- never charge twice\n"
                                            "- do not delete the cart on failure"),
                               now_ms=_NOW_MS)
        self.assertEqual(issue['userStory'],
                         'As a shopper, I want to pay once, so that I can skip the queue')
        self.assertEqual(issue['never'],
                         '- never charge twice\n- do not delete the cart on failure')

    def test_gwt_plus_never_section(self):
        state = _state()
        issue = sim.file_issue(state, 'dev', 'bug', 'Fix double charge',
                               'checkout', 'player',
                               description=("Given a cart, When I pay, Then I am charged once\n\n"
                                            "NEVER:\n- never auto-retry a failed payment"),
                               now_ms=_NOW_MS)
        self.assertIsNone(issue['userStory'])
        self.assertIn('Given a cart, When I pay, Then I am charged once', issue['acceptanceCriteria'])
        self.assertEqual(issue['never'], '- never auto-retry a failed payment')

    def test_empty_or_marker_only_never_is_none(self):
        state = _state()
        issue = sim.file_issue(state, 'dev', 'story', 'Ship', 'checkout', 'player',
                               description={'userStory': 'As a shopper, I want to pay once, '
                                                         'so that I can skip the queue',
                                            'never': 'NEVER:'},
                               now_ms=_NOW_MS)
        self.assertIsNone(issue['never'])

    def test_normalize_never_block_accepts_both_shapes(self):
        self.assertIsNone(sim.normalize_never_block(None))
        self.assertIsNone(sim.normalize_never_block(''))
        self.assertEqual(sim.normalize_never_block(['never do X']), '- never do X')
        self.assertEqual(sim.normalize_never_block('NEVER:\n- never do X\n- no Y'),
                         '- never do X\n- no Y')


class IssueListing(unittest.TestCase):
    def test_list_issues_newest_first_and_team_filter(self):
        state = _state()
        state['teams'].append({'id': 'nora', 'name': "Nora's Team",
                               'directorId': 'nora', 'purpose': 'Y',
                               'members': [], 'createdAt': 1})
        state['agentRoster'].append({'id': 'nora', 'name': 'Nora',
                                     'isDirector': True, 'director': None})
        sim.file_issue(state, 'dev', 'story', 'old', 'checkout', 'player', now_ms=_NOW_MS)
        sim.file_issue(state, 'nora', 'spike', 'new', 'search', 'player', now_ms=_NOW_MS + 1)
        all_ = sim.list_issues(state)
        self.assertEqual([i['summary'] for i in all_], ['new', 'old'])
        dev_only = sim.list_issues(state, 'dev')
        self.assertEqual([i['summary'] for i in dev_only], ['old'])


if __name__ == '__main__':
    unittest.main()

class RefinementAssignedWorker(unittest.TestCase):
    def _state(self):
        return {
            'agentRoster': [
                {'id': 'nora', 'name': 'Nora', 'isDirector': True},
                {'id': 'leo', 'name': 'Leo'},
                {'id': 'ben', 'name': 'Ben', 'isDirector': True},
            ],
            'teams': [{'id': 'nora', 'directorId': 'nora'}],
        }

    def test_director_can_pin_a_worker(self):
        self.assertEqual(sim._refinement_assigned_worker(
            self._state(), {'teamId': 'nora', 'assignedTo': 'leo'},
            'nora', {'teamId': 'nora'}), 'leo')

    def test_director_cannot_pin_another_director(self):
        self.assertIsNone(sim._refinement_assigned_worker(
            self._state(), {'teamId': 'nora', 'assignedTo': 'ben'},
            'nora', {'teamId': 'nora'}))

    def test_worker_cannot_pin_a_worker(self):
        self.assertIsNone(sim._refinement_assigned_worker(
            self._state(), {'teamId': 'nora', 'assignedTo': 'leo'},
            'leo', {'teamId': 'nora'}))

    def test_player_pin_survives(self):
        self.assertEqual(sim._refinement_assigned_worker(
            self._state(), {'assignedTo': 'player'}, 'player', {}), 'player')

    def test_director_can_pin_a_director_for_a_spike(self):
        self.assertEqual(sim._refinement_assigned_worker(
            self._state(), {'teamId': 'nora', 'assignedTo': 'ben',
                            'issueType': 'spike'},
            'nora', {'teamId': 'nora'}), 'ben')

    def test_player_can_pin_a_director_for_a_spike(self):
        self.assertEqual(sim._refinement_assigned_worker(
            self._state(), {'teamId': 'nora', 'assignedTo': 'ben',
                            'issueType': 'spike'},
            'player', {'teamId': 'nora'}), 'ben')

    def test_player_cannot_pin_a_director_to_code(self):
        self.assertIsNone(sim._refinement_assigned_worker(
            self._state(), {'teamId': 'nora', 'assignedTo': 'ben',
                            'issueType': 'story'},
            'player', {'teamId': 'nora'}))
