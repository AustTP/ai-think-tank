"""MEETING cards: file -> groom -> queue -> assign -> minutes.

A meeting card is a deliberate conversation: filed like any JIRA issue
(issueType 'meeting' with an attendee spec + facilitator), groomed by
the owning team's scrum master into a taskType 'meeting' queue item
(the facilitator pin wakes her off-duty, same as an incident wakes the
on-call), and executed by ONE non-tool completion whose minutes ARE the
card's note (taskType 'meeting' is a non-gated lane, so no peer gate
opens; the minutes are the completion evidence). Deterministic -- no
Jev: direct _resolve_refinement / _assign_due_item calls with an
injectable decider. NOT actually DB-free: grooming and assignment log
governance via serve.log_action, a real DB write, so serve's paths are
redirected to a tempdir below (same pattern as test_refinement.py).
"""
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock as mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve  # noqa: E402  (import first: serve lazily re-imports content at
import content  # noqa: E402  # its bottom, so content must not be mid-import
import sim  # noqa: E402  # when serve loads)

_MINUTES = ('# Minutes\n\n**Topic**: Sprint retro\n\n'
            '**Attendees**: Ada, Dev, Ben\n\n'
            '**Discussion**: what shipped, what slowed us down.\n\n'
            '**Decisions**: None yet\n\n**Action items**: None')

_TMP_DIR = None
_PATCHER = None


def setUpModule():
    global _TMP_DIR, _PATCHER
    _TMP_DIR = tempfile.mkdtemp(prefix='think tank-meeting-test-')
    _PATCHER = mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP_DIR, 'test.db'),
        THINK_TANK_DIR=_TMP_DIR,
        AGENTS_DIR=os.path.join(_TMP_DIR, 'agents'),
        LIBRARY_DIR=os.path.join(_TMP_DIR, 'library'),
        PASSPORT_PATH=os.path.join(_TMP_DIR, 'library', '.passport.json'),
        # Standby off in hermetic modules: single-slug chain keeps the
        # decision breaker unarmed in the shared test process.
        COLAB_STANDBY_ENABLED=False,
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP_DIR, ignore_errors=True)


def _stub_decider(choice='accept'):
    """Deterministic stand-in for the Jev-backed _refinement_decider."""
    def decider(instructions, criteria):
        return choice
    return decider


def _completion(text):
    return {'choices': [{'message': {'content': text}}],
            'usage': {'cost': 0.0}}


def _seed():
    """faye: Admin (never an assignment candidate); dev: Director;
    ben + ada: dev's direct reports; ada is also team 'dev's scrum
    master, so the team scope resolves to [dev, ada, ben]."""
    return {
        'sim': {'owner': 'server', 'rr': {'task': 0}},
        'agentRoster': [
            {'id': 'faye', 'name': 'Faye', 'role': 'Admin', 'isAdmin': True},
            {'id': 'dev', 'name': 'Dev', 'role': 'Director',
             'isDirector': True},
            {'id': 'ben', 'name': 'Ben', 'role': 'Engineer',
             'director': 'dev'},
            {'id': 'ada', 'name': 'Ada', 'role': 'Researcher',
             'director': 'dev'},
        ],
        'teams': [
            {'id': 'dev', 'name': "Dev's Crew", 'directorId': 'dev',
             'scrumMasterId': 'ada'},
        ],
        'agents': {
            'faye': {'id': 'faye', 'x': 70, 'y': 10, 'dir': 'south',
                     'visible': True, 'busy': False, 'task': None,
                     'inRoom': None, 'offDuty': False, 'name': 'Faye',
                     'role': 'Admin', 'weekApprovals': 1},
            'dev': {'id': 'dev', 'x': 10, 'y': 40, 'dir': 'south',
                    'visible': True, 'busy': False, 'task': None,
                    'inRoom': None, 'offDuty': False, 'name': 'Dev',
                    'role': 'Director', 'weekApprovals': 1},
            'ben': {'id': 'ben', 'x': 40, 'y': 10, 'dir': 'south',
                    'visible': True, 'busy': False, 'task': None,
                    'inRoom': None, 'offDuty': False, 'name': 'Ben',
                    'role': 'Engineer', 'weekApprovals': 1},
            'ada': {'id': 'ada', 'x': 10, 'y': 10, 'dir': 'south',
                    'visible': True, 'busy': False, 'task': None,
                    'inRoom': None, 'offDuty': False, 'name': 'Ada',
                    'role': 'Researcher', 'weekApprovals': 1},
        },
        'workQueue': [],
        'tasks': {},
        'backlogRequests': [],
        'issues': {},
        'issueCounters': {},
    }


class MeetingIssueFiling(unittest.TestCase):
    def test_file_issue_meeting_preserves_attendees_and_facilitator(self):
        state = _seed()
        issue = sim.file_issue(state, 'dev', 'meeting', 'Sprint retro',
                               'DEV', 'ben', attendees=['ben', 'ada'],
                               facilitator_id='ada', now_ms=1000)
        self.assertIsNotNone(issue)
        self.assertEqual(issue['key'], 'DEV-1')
        self.assertEqual(issue['type'], 'meeting')
        self.assertEqual(issue['attendees'], ['ben', 'ada'])
        self.assertEqual(issue['facilitatorId'], 'ada')
        req = state['backlogRequests'][0]
        self.assertEqual(req['id'], 'iss-DEV-1')
        self.assertEqual(req['issueType'], 'meeting')
        self.assertEqual(req['attendees'], ['ben', 'ada'])
        self.assertEqual(req['facilitatorId'], 'ada')

    def test_file_issue_meeting_defaults_to_no_attendees(self):
        state = _seed()
        issue = sim.file_issue(state, 'dev', 'meeting', 'Retro', 'DEV',
                               'ben', now_ms=1000)
        self.assertIsNone(issue['attendees'])
        self.assertIsNone(issue['facilitatorId'])
        req = state['backlogRequests'][0]
        self.assertIsNone(req['attendees'])
        self.assertIsNone(req['facilitatorId'])

    def test_file_issue_normalizes_source_files(self):
        # Document access for meeting scribes (DEV-109 follow-on, task-2876):
        # the filing's sourceFiles are deduplicated in order, capped at 5,
        # non-strings dropped, and ride BOTH the issue record and the backlog
        # request (the groomer emits them as READ: agenda lines).
        state = _seed()
        issue = sim.file_issue(
            state, 'dev', 'meeting', 'Sprint retro', 'DEV', 'ben',
            now_ms=1000,
            source_files=['BUSINESS-PROCESSES.md', 'BUSINESS-PROCESSES.md',
                          '  docs/notes.md  ', 7, '', 'a.md', 'b.md',
                          'c.md', 'd.md', 'e.md', 'f.md'])
        self.assertEqual(issue['sourceFiles'],
                         ['BUSINESS-PROCESSES.md', 'docs/notes.md',
                          'a.md', 'b.md', 'c.md'])
        req = state['backlogRequests'][0]
        self.assertEqual(req['sourceFiles'], issue['sourceFiles'])
        # Absent filings carry None, not an empty list.
        issue2 = sim.file_issue(state, 'dev', 'meeting', 'Retro two',
                                'DEV', 'ben', now_ms=2000)
        self.assertIsNone(issue2['sourceFiles'])
        self.assertIsNone(state['backlogRequests'][1]['sourceFiles'])

    def test_file_issue_rejects_unknown_issue_type(self):
        state = _seed()
        self.assertIsNone(
            sim.file_issue(state, 'dev', 'dance', 'T', 'DEV', 'ben'))

    def test_queue_work_whitelists_attendees_and_facilitator(self):
        state = {'workQueue': []}
        sim.queue_work(state, [{'title': 'Retro', 'room': 'pressoffice',
                                'attendees': ['ben'],
                                'facilitatorId': 'ada'}])
        item = state['workQueue'][0]
        self.assertEqual(item['attendees'], ['ben'])
        self.assertEqual(item['facilitatorId'], 'ada')

    def test_queue_meeting_round_trip(self):
        state = {'workQueue': []}
        sim.queue_meeting(state, 'Sprint retro', 'pressoffice', 'ada',
                          attendees=['dev', 'ben'], now_ms=1000,
                          budget_usd=0.25)
        item = state['workQueue'][0]
        self.assertEqual(item['taskType'], 'meeting')
        self.assertEqual(item['room'], 'pressoffice')
        self.assertEqual(item['facilitatorId'], 'ada')
        self.assertEqual(item['attendees'], ['dev', 'ben'])
        self.assertEqual(item['priority'], sim.WORK_PRIORITY['low'])
        self.assertEqual(item['budgetMs'], 900_000)
        self.assertEqual(item['budgetUsd'], 0.25)
        self.assertIn('minutes', (item['instructions'] or '').lower())

    def test_meeting_budget_tier(self):
        self.assertEqual(sim.budget_usd_for_task('meeting'), 0.10)
        self.assertEqual(
            sim.budget_usd_for_task('meeting', budget_band='generous'), 0.20)
        self.assertEqual(sim.budget_usd_for_task('meeting', budget_usd=0.5),
                         0.5)


class MeetingAttendeeResolution(unittest.TestCase):
    def test_normalize_attendees(self):
        self.assertEqual(
            sim._normalize_attendees(['a', 1, 'b', ' ']), ['a', 'b'])
        self.assertEqual(sim._normalize_attendees('  All '), 'all')
        self.assertIsNone(sim._normalize_attendees(None))
        self.assertIsNone(sim._normalize_attendees(''))

    def test_meeting_team_members(self):
        self.assertEqual(sim._meeting_team_members(_seed(), 'dev'),
                         ['dev', 'ada', 'ben'])
        self.assertEqual(sim._meeting_team_members(_seed(), 'nope'), [])

    def test_resolve_attendees_team_scope(self):
        self.assertEqual(sim._resolve_meeting_attendees(_seed(), None,
                                                        'dev'),
                         ['dev', 'ada', 'ben'])

    def test_resolve_attendees_all_scope(self):
        self.assertEqual(sim._resolve_meeting_attendees(_seed(), 'all',
                                                        'dev'),
                         ['ada', 'ben', 'dev', 'faye'])

    def test_resolve_attendees_pair_scope(self):
        self.assertEqual(
            sim._resolve_meeting_attendees(_seed(), 'pair', 'dev', 'ada'),
            ['ada', 'dev'])

    def test_resolve_attendees_explicit_list_drops_unknown(self):
        self.assertEqual(
            sim._resolve_meeting_attendees(_seed(), ['ben', 'ghost', 'ada'],
                                           'dev'),
            ['ben', 'ada'])

    def test_resolve_attendees_unknown_scope_defaults_to_team(self):
        self.assertEqual(
            sim._resolve_meeting_attendees(_seed(), 'bogus', 'dev'),
            ['dev', 'ada', 'ben'])


class MeetingGrooming(unittest.TestCase):
    def _groom(self, decider='accept', **file_kwargs):
        state = _seed()
        issue = sim.file_issue(state, 'dev', 'meeting', 'Sprint retro',
                               'DEV', 'ben', now_ms=1000, **file_kwargs)
        self.assertIsNotNone(issue)
        pending = {'reqIds': ['iss-DEV-1'], 'scrumMasterId': 'ada',
                   'people': {}}
        sim._resolve_refinement(state, pending, 2000,
                                decider=_stub_decider(decider))
        return state

    def test_accept_grooms_meeting_issue_into_meeting_task(self):
        state = self._groom(attendees='team', facilitator_id='ada')
        self.assertEqual(len(state['workQueue']), 1)
        item = state['workQueue'][0]
        self.assertEqual(item['taskType'], 'meeting')
        self.assertEqual(item['facilitatorId'], 'ada')
        self.assertEqual(item['attendees'], ['dev', 'ada', 'ben'])
        self.assertEqual(item['priority'], sim.WORK_PRIORITY['low'])
        self.assertEqual(item['budgetUsd'], 0.10)
        self.assertEqual(item['budgetBand'], 'standard')
        self.assertEqual(item['issueKey'], 'DEV-1')
        self.assertEqual(item['teamId'], 'dev')
        self.assertTrue((item['instructions'] or '').startswith(
            'Filed by ben during backlog refinement.'))
        self.assertEqual(state['backlogRequests'][0]['status'], 'accepted')

    def test_meeting_agenda_carries_the_story_context(self):
        # The filing's user story AND acceptance criteria both ride the
        # meeting AGENDA: the minutes stay grounded in them. The criteria
        # were once considered a coded deliverable's contract, but the live
        # failure (NORA-168: a review meeting groomed with a one-line agenda
        # produced hollow "discussion happened" minutes) showed that on a
        # meeting card the filer's criteria ARE the agenda items the scribe
        # must walk -- without them the scribe has nothing to deliberate.
        state = self._groom(description={
            'userStory':
                'As a team, I want to hold a retro, so that we improve.',
            'acceptanceCriteria':
                'Given the retro, When we vote, Then actions exist.'})
        item = state['workQueue'][0]
        self.assertIn('User story', item['instructions'] or '')
        self.assertIn('Acceptance criteria', item['instructions'] or '')
        self.assertIn('Given the retro', item['instructions'] or '')

    def test_meeting_agenda_carries_never_prohibitions(self):
        state = self._groom(description={'never': ['No spending decisions.']})
        self.assertIn('NEVER', state['workQueue'][0]['instructions'] or '')

    def test_meeting_agenda_carries_read_directives(self):
        # Document access: each filed source file becomes a READ: line the
        # meeting executor expands to inline source material, so the scribe
        # audits the real document instead of improvising its contents
        # (task-2876 invented tables, endpoints, and retry policies).
        state = self._groom(source_files=['BUSINESS-PROCESSES.md',
                                          'docs/notes.md'])
        agenda = state['workQueue'][0]['instructions'] or ''
        self.assertIn('READ: BUSINESS-PROCESSES.md', agenda)
        self.assertIn('READ: docs/notes.md', agenda)

    def test_meeting_grooming_prices_the_meeting_tier(self):
        state = self._groom()
        self.assertEqual(state['workQueue'][0]['budgetUsd'], 0.10)

    def test_meeting_grooming_generous_band_doubles_the_ceiling(self):
        state = self._groom(decider='accept_generous')
        self.assertEqual(state['workQueue'][0]['budgetBand'], 'generous')
        self.assertEqual(state['workQueue'][0]['budgetUsd'], 0.20)

    def test_meeting_grooming_prefers_the_named_facilitator(self):
        state = self._groom(facilitator_id='dev')
        self.assertEqual(state['workQueue'][0]['facilitatorId'], 'dev')

    def test_meeting_grooming_falls_back_to_the_filer(self):
        state = self._groom(facilitator_id='ghost')
        self.assertEqual(state['workQueue'][0]['facilitatorId'], 'ben')

    def test_meeting_grooming_falls_back_to_the_scrum_master(self):
        # An unknown facilitator AND an unknown filer land on the team's
        # scrum master -- the one agent whose job is convening.
        state = _seed()
        sim.file_issue(state, 'dev', 'meeting', 'Retro', 'DEV', 'ghost',
                       now_ms=1000)
        pending = {'reqIds': ['iss-DEV-1'], 'scrumMasterId': 'ada',
                   'people': {}}
        sim._resolve_refinement(state, pending, 2000,
                                decider=_stub_decider('accept'))
        self.assertEqual(state['workQueue'][0]['facilitatorId'], 'ada')

    def test_rejected_meeting_issue_queues_nothing(self):
        state = self._groom(decider='reject')
        self.assertEqual(state['workQueue'], [])
        self.assertEqual(state['backlogRequests'][0]['status'], 'rejected')


class DeliverableAssignment(unittest.TestCase):
    def test_assign_task_stamps_deliverable(self):
        state = {'agents': {'ada': {'id': 'ada', 'x': 0, 'y': 0,
                                    'busy': False, 'task': None,
                                    'offDuty': False}},
                 'tasks': {}}
        extra = {'taskType': 'spike', 'deliverable': 'report',
                 'budgetUsd': 0.10, 'budgetBand': 'standard'}
        with mock.patch.object(sim, 'find_path',
                               return_value=[{'x': 0, 'y': 0},
                                             {'x': 40, 'y': 40}]):
            task = sim.assign_task(state, 'ada', 'Save the report',
                                   'pressoffice', 'Write it.',
                                   None, extra, {},
                                   {'pressoffice': {'x': 0, 'y': 0,
                                                    'w': 40, 'h': 40}},
                                   now_ms=1000, task_id_holder=[0])
        self.assertIsNotNone(task)
        self.assertEqual(task['deliverable'], 'report')


class MeetingAssignment(unittest.TestCase):
    def test_assign_task_carries_meeting_fields(self):
        state = {'agents': {'ada': {'id': 'ada', 'x': 0, 'y': 0,
                                    'busy': False, 'task': None,
                                    'offDuty': False}},
                 'tasks': {}}
        extra = {'taskType': 'meeting', 'attendees': ['dev', 'ben'],
                 'facilitatorId': 'ada', 'budgetUsd': 0.10,
                 'budgetBand': 'standard'}
        with mock.patch.object(sim, 'find_path',
                               return_value=[{'x': 0, 'y': 0},
                                             {'x': 40, 'y': 40}]):
            task = sim.assign_task(state, 'ada', 'Meeting: retro',
                                   'pressoffice', 'Convene the retro.',
                                   None, extra, {},
                                   {'pressoffice': {'x': 0, 'y': 0,
                                                    'w': 40, 'h': 40}},
                                   now_ms=1000, task_id_holder=[0])
        self.assertIsNotNone(task)
        self.assertEqual(task['taskType'], 'meeting')
        self.assertEqual(task['attendees'], ['dev', 'ben'])
        self.assertEqual(task['facilitatorId'], 'ada')
        self.assertEqual(task['assignedTo'], 'ada')
        self.assertEqual(task['budgetUsd'], 0.10)

    def test_assign_due_item_pins_and_wakes_the_off_duty_facilitator(self):
        state = _seed()
        state['agents']['ada']['offDuty'] = True
        pick = {'title': 'Meeting: Sprint retro', 'room': 'pressoffice',
                'taskType': 'meeting', 'facilitatorId': 'ada',
                'attendees': ['dev', 'ben'],
                'instructions': 'Convene the retro and write the minutes.',
                'teamId': 'dev', 'notBefore': None}
        grid, doors = sim._load_outdoor_geometry()
        task = sim._assign_due_item(state, pick, True, grid, doors, 1000,
                                    task_id_holder=[0])
        self.assertIsNotNone(task)
        self.assertEqual(task['assignedTo'], 'ada')
        self.assertEqual(task['facilitatorId'], 'ada')
        self.assertEqual(task['attendees'], ['dev', 'ben'])
        self.assertFalse(state['agents']['ada']['offDuty'])

    def test_assign_due_item_skips_agents_who_failed_the_walk(self):
        # DEV-109: a card re-queued after a stuck-walk cancel carries
        # _unreachableBy. A pin to one of those agents is dropped to the
        # round-robin; the round-robin itself never re-picks them.
        state = _seed()
        state['agents']['ada']['offDuty'] = True
        pick = {'title': 'Meeting: Sprint retro', 'room': 'pressoffice',
                'taskType': 'meeting', 'facilitatorId': 'ada',
                'attendees': ['dev', 'ben'],
                'instructions': 'Convene the retro and write the minutes.',
                'teamId': 'dev', 'notBefore': None,
                '_unreachableBy': ['ada']}
        grid, doors = sim._load_outdoor_geometry()
        with mock.patch.object(sim, 'find_path',
                               return_value=[{'x': 0, 'y': 0}]):
            task = sim._assign_due_item(state, pick, True, grid, doors, 1000,
                                        task_id_holder=[0])
        self.assertIsNotNone(task)
        # The pin to ada (unreachable) was dropped: ben is assignable instead
        # -- ada stays off-duty because she was never woken for it.
        self.assertEqual(task['assignedTo'], 'ben')
        self.assertTrue(state['agents']['ada']['offDuty'])

    def test_assign_due_item_waits_when_every_candidate_failed_the_walk(self):
        state = _seed()
        pick = {'title': 'Meeting: Sprint retro', 'room': 'pressoffice',
                'taskType': 'meeting', 'facilitatorId': 'ada',
                'attendees': ['dev', 'ben'],
                'instructions': 'Convene the retro and write the minutes.',
                'teamId': 'dev', 'notBefore': None,
                '_unreachableBy': ['ben', 'ada', 'dev']}
        grid, doors = sim._load_outdoor_geometry()
        result = sim._assign_due_item(state, pick, True, grid, doors, 1000,
                                      task_id_holder=[0])
        # A non-issueKey pick yields None (the caller keeps it queued and
        # retries); no task is created and nobody is woken into the wall.
        self.assertIsNone(result)
        self.assertEqual(state['tasks'], {})

    def test_meeting_completion_files_no_followup(self):
        # A meeting's minutes ARE the deliverable: completing one must
        # not propose the next story (the recursion the skip list
        # guards against).
        state = _seed()
        sim._maybe_file_followup(
            state, 'ben', {'room': 'pressoffice', 'taskType': 'meeting',
                           'title': 'Meeting: retro'}, 1000)
        self.assertEqual(state['backlogRequests'], [])
        self.assertEqual(state['workQueue'], [])

    def test_code_completion_in_a_thin_room_still_files(self):
        # Control for the skip above: a REAL deliverable completion in a
        # thin room still earns its free spike and files the follow-up.
        state = _seed()
        sim._maybe_file_followup(
            state, 'ben', {'room': 'pressoffice', 'taskType': 'code',
                           'title': 'Build the dashboard'}, 1000)
        self.assertEqual(len(state['backlogRequests']), 1)
        self.assertTrue(any(it.get('moonshot')
                            for it in state['workQueue']))


class MeetingExecutor(unittest.TestCase):
    def _repo_root(self):
        # Derive the anchor the PRODUCTION code derives: the repository root
        # from serve's own location -- never from the pytest CWD, which
        # differs between local runs (world/) and CI (the checkout root).
        return os.path.dirname(os.path.dirname(os.path.abspath(serve.__file__)))

    def _task(self):
        return {'id': 'task-1', 'title': 'Meeting: Sprint retro',
                'room': 'pressoffice', 'taskType': 'meeting',
                'instructions': 'Agenda: what shipped, what slowed us down.',
                'facilitatorId': 'ada', 'attendees': ['dev', 'ben']}

    def _run(self, agent_id='ada', exhausted=False, tier='test-tier',
             completion=None):
        state = _seed()
        task = self._task()
        stored = []
        with mock.patch.object(content._serve, '_task_budget_exhausted',
                               return_value=exhausted), \
             mock.patch.object(content._serve, '_task_budget_spent',
                               return_value=(0.10, 5)), \
             mock.patch.object(content._serve, '_resolve_model_tier',
                               return_value=tier), \
             mock.patch.object(content._serve, '_load_env',
                               return_value={'MEETING_PROTOCOL': 'panel'}), \
             mock.patch.object(content._serve, '_call_openrouter_sync',
                               return_value=(completion
                                             if completion is not None
                                             else _completion(_MINUTES))), \
             mock.patch.object(
                 sim, '_store_content_result',
                 side_effect=lambda tid, result: stored.append((tid, result))):
            content._run_meeting_content(state, agent_id, task)
        return stored

    def test_minutes_land_in_the_card_note(self):
        stored = self._run()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0][0], 'task-1')
        # ELI-38/39: the note keeps the full minutes AND points at the
        # persisted Library copy agents can re-read verbatim.
        note = stored[0][1]['note']
        self.assertTrue(note.startswith(_MINUTES))
        self.assertIn('\n\nFull minutes saved to: ', note)
        self.assertIn('/minutes/task-1.json', note)
        self.assertTrue(stored[0][1]['ok'])

    def test_one_completion_names_the_facilitator_and_attendees(self):
        state = _seed()
        task = self._task()
        calls = []

        def fake_call(model, messages, max_tokens):
            calls.append((model, messages, max_tokens))
            return _completion(_MINUTES)

        with mock.patch.object(content._serve, '_task_budget_exhausted',
                               return_value=False), \
             mock.patch.object(content._serve, '_resolve_model_tier',
                               return_value='test-tier'), \
             mock.patch.object(content._serve, '_load_env',
                               return_value={'MEETING_PROTOCOL': 'panel'}), \
             mock.patch.object(content._serve, '_call_openrouter_sync',
                               side_effect=fake_call), \
             mock.patch.object(sim, '_store_content_result'):
            content._run_meeting_content(state, 'ada', task)
        self.assertEqual(len(calls), 1)
        model, messages, max_tokens = calls[0]
        self.assertEqual(model, 'test-tier')
        self.assertEqual(max_tokens, 1200)
        self.assertEqual([m['role'] for m in messages], ['system', 'user'])
        system = messages[0]['content']
        self.assertIn('Follow this playbook', system)
        self.assertIn('**Action items**', system)
        user = messages[1]['content']
        for token in ('Meeting: Sprint retro', 'Ada', 'Dev', 'Ben',
                      'what shipped, what slowed us down.'):
            self.assertIn(token, user)

    def test_meeting_request_description_reaches_the_prompt(self):
        # Slice 3.5: the task's description (why/context) shows up in the
        # prompt distinct from the agenda; no description -> no Description
        # line (cards from before the field existed keep their shape).
        state = _seed()
        task = self._task()
        task['description'] = 'Why: sprint 4 kickoff needs alignment.'
        calls = []

        def fake_call(model, messages, max_tokens):
            calls.append((model, messages, max_tokens))
            return _completion(_MINUTES)

        with mock.patch.object(content._serve, '_task_budget_exhausted',
                               return_value=False), \
             mock.patch.object(content._serve, '_resolve_model_tier',
                               return_value='test-tier'), \
             mock.patch.object(content._serve, '_call_openrouter_sync',
                               side_effect=fake_call), \
             mock.patch.object(sim, '_store_content_result'):
            content._run_meeting_content(state, 'ada', task)
        user = calls[0][1][1]['content']
        self.assertIn('Description: Why: sprint 4 kickoff needs alignment.',
                      user)
        self.assertIn('Agenda: what shipped, what slowed us down.', user)

    def test_shared_screen_shows_in_the_prompt_and_grounded_source(self):
        # Slice 3.6: the screen shows as the meeting's visual focus and is
        # read into SOURCE MATERIAL like an agenda READ directive, so the
        # discussion happens over what is on screen, not improvisation.
        state = _seed()
        task = self._task()
        task['screen'] = 'library/skills/collaboration-layer.md'
        calls = []

        def fake_call(model, messages, max_tokens):
            calls.append((model, messages, max_tokens))
            return _completion(_MINUTES)

        with mock.patch.object(content._serve, '_task_budget_exhausted',
                               return_value=False), \
             mock.patch.object(content._serve, '_resolve_model_tier',
                               return_value='test-tier'), \
             mock.patch.object(content._serve, '_call_openrouter_sync',
                               side_effect=fake_call), \
             mock.patch.object(sim, '_store_content_result'):
            content._run_meeting_content(state, 'ada', task)
        user = calls[0][1][1]['content']
        self.assertIn('Shared screen: library/skills/collaboration-layer.md',
                      user)
        self.assertIn('SOURCE MATERIAL', user)
        self.assertIn('SHARED SCREEN', user)   # from the doc's own body text

    def test_shared_screen_dedupes_against_agenda_read(self):
        state = _seed()
        task = self._task()
        path = 'library/skills/collaboration-layer.md'
        task['screen'] = path
        task['instructions'] = 'READ: %s' % path
        calls = []

        def fake_call(model, messages, max_tokens):
            calls.append((model, messages, max_tokens))
            return _completion(_MINUTES)

        with mock.patch.object(content._serve, '_task_budget_exhausted',
                               return_value=False), \
             mock.patch.object(content._serve, '_resolve_model_tier',
                               return_value='test-tier'), \
             mock.patch.object(content._serve, '_call_openrouter_sync',
                               side_effect=fake_call), \
             mock.patch.object(sim, '_store_content_result'):
            content._run_meeting_content(state, 'ada', task)
        user = calls[0][1][1]['content']
        self.assertEqual(user.count('SOURCE MATERIAL'), 1)

    def test_task_without_description_has_no_description_line(self):
        state = _seed()
        task = self._task()
        calls = []

        def fake_call(model, messages, max_tokens):
            calls.append((model, messages, max_tokens))
            return _completion(_MINUTES)

        with mock.patch.object(content._serve, '_task_budget_exhausted',
                               return_value=False), \
             mock.patch.object(content._serve, '_resolve_model_tier',
                               return_value='test-tier'), \
             mock.patch.object(content._serve, '_call_openrouter_sync',
                               side_effect=fake_call), \
             mock.patch.object(sim, '_store_content_result'):
            content._run_meeting_content(state, 'ada', task)
        self.assertNotIn('Description:', calls[0][1][1]['content'])

    def test_optional_attendees_labeled_in_the_prompt(self):
        # Slice 3.7: optional attendees get their own line so the scribe
        # records who was required vs optional; absent field -> no line.
        state = _seed()
        task = self._task()
        task['optionalAttendees'] = ['faye']
        calls = []

        def fake_call(model, messages, max_tokens):
            calls.append((model, messages, max_tokens))
            return _completion(_MINUTES)

        with mock.patch.object(content._serve, '_task_budget_exhausted',
                               return_value=False), \
             mock.patch.object(content._serve, '_resolve_model_tier',
                               return_value='test-tier'), \
             mock.patch.object(content._serve, '_call_openrouter_sync',
                               side_effect=fake_call), \
             mock.patch.object(sim, '_store_content_result'):
            content._run_meeting_content(state, 'ada', task)
        user = calls[0][1][1]['content']
        self.assertIn('Optional attendees: Faye', user)
        state2 = _seed()
        task2 = self._task()   # no optionalAttendees field at all
        calls.clear()
        with mock.patch.object(content._serve, '_task_budget_exhausted',
                               return_value=False), \
             mock.patch.object(content._serve, '_resolve_model_tier',
                               return_value='test-tier'), \
             mock.patch.object(content._serve, '_call_openrouter_sync',
                               side_effect=fake_call), \
             mock.patch.object(sim, '_store_content_result'):
            content._run_meeting_content(state2, 'ada', task2)
        self.assertNotIn('Optional attendees:',
                         calls[0][1][1]['content'])

    def test_full_transcript_mode_writes_the_conversation_not_minutes(self):
        state = _seed()
        task = self._task()
        task['instructions'] = ('[FULL TRANSCRIPT] Agenda: what shipped, what slowed us down.')
        calls = []

        def fake_call(model, messages, max_tokens):
            calls.append((model, messages, max_tokens))
            return _completion('Theo: We should ship it.\nNora: Agreed.')

        with mock.patch.object(content._serve, '_task_budget_exhausted',
                               return_value=False), \
             mock.patch.object(content._serve, '_resolve_model_tier',
                               return_value='test-tier'), \
             mock.patch.object(content._serve, '_load_env',
                               return_value={'MEETING_PROTOCOL': 'panel'}), \
             mock.patch.object(content._serve, '_call_openrouter_sync',
                               side_effect=fake_call), \
             mock.patch.object(sim, '_store_content_result') as stored:
            content._run_meeting_content(state, 'ada', task)
        model, messages, max_tokens = calls[0]
        self.assertEqual(max_tokens, 7000)
        self.assertIn('full transcript', messages[0]['content'])
        self.assertNotIn('Follow this playbook', messages[0]['content'])
        self.assertNotIn('[FULL TRANSCRIPT]', messages[1]['content'])
        note = stored.call_args[0][1]['note']
        self.assertTrue(note.startswith('Theo: We should ship it.\nNora: Agreed.'))
        self.assertIn('\n\nFull minutes saved to: ', note)
        self.assertIn('/minutes/task-1.json', note)

    def test_budget_exhausted_meeting_fails_closed_before_any_call(self):
        state = _seed()
        task = self._task()
        stored = []
        with mock.patch.object(content._serve, '_task_budget_exhausted',
                               return_value=True), \
             mock.patch.object(content._serve, '_task_budget_spent',
                               return_value=(0.10, 5)), \
             mock.patch.object(content._serve, '_call_openrouter_sync') as call, \
             mock.patch.object(
                 sim, '_store_content_result',
                 side_effect=lambda tid, result: stored.append((tid, result))):
            content._run_meeting_content(state, 'ada', task)
        call.assert_not_called()
        self.assertEqual(len(stored), 1)
        self.assertFalse(stored[0][1]['ok'])
        self.assertTrue(stored[0][1]['budgetExhausted'])
        self.assertEqual(stored[0][1]['taskSpendUsd'], 0.10)
        self.assertEqual(stored[0][1]['taskSpendAttempts'], 5)

    def test_missing_model_tier_fails_closed(self):
        stored = self._run(tier='')
        self.assertEqual(len(stored), 1)
        self.assertFalse(stored[0][1]['ok'])
        self.assertIn('no model tier', stored[0][1]['note'])

    def test_empty_completion_fails_closed_with_an_explicit_note(self):
        # Completion evidence is mandatory: a meeting that cannot write
        # minutes still lands an explicit note, never a silent empty card.
        stored = self._run(completion=_completion('   '))
        self.assertEqual(len(stored), 1)
        self.assertFalse(stored[0][1]['ok'])
        self.assertIn('could not be written', stored[0][1]['note'])

    def test_dispatcher_routes_a_meeting_before_its_room(self):
        # taskType 'meeting' is checked before room: a meeting queued
        # into ANY room writes minutes, never the room's craft note.
        state = _seed()
        meeting_run = mock.MagicMock()
        workroom_run = mock.MagicMock()
        with mock.patch.object(content, '_run_meeting_content', meeting_run), \
             mock.patch.object(content, '_run_workroom_content',
                               workroom_run):
            content._server_content_dispatcher(
                state, 'ada', {'taskType': 'meeting', 'room': 'pressoffice'})
        meeting_run.assert_called_once()
        workroom_run.assert_not_called()


    def _run_capturing_user(self, task, source_dir=None):
        """Run the meeting executor and return the user prompt's content,
        with the process CWD temporarily moved into `source_dir` so READ:
        paths resolve inside the (real) repository-root containment check."""
        calls = []

        def fake_call(model, messages, max_tokens):
            calls.append((model, messages, max_tokens))
            return _completion(_MINUTES)

        previous_cwd = os.getcwd()
        if source_dir is not None:
            os.chdir(source_dir)
        try:
            with mock.patch.object(content._serve, '_task_budget_exhausted',
                                   return_value=False), \
                 mock.patch.object(content._serve, '_resolve_model_tier',
                                   return_value='test-tier'), \
                 mock.patch.object(content._serve, '_load_env',
                                   return_value={'MEETING_PROTOCOL': 'panel'}), \
                 mock.patch.object(content._serve, '_call_openrouter_sync',
                                   side_effect=fake_call), \
                 mock.patch.object(sim, '_store_content_result'):
                content._run_meeting_content(_seed(), 'ada', task)
        finally:
            os.chdir(previous_cwd)
        self.assertEqual(len(calls), 1)
        return calls[0][1][1]['content']

    def test_read_directive_expands_to_inline_source(self):
        # The meeting's document access: a READ: line in the agenda makes the
        # scribe prompt carry the REAL file text, so the panel audits the
        # document instead of inventing it (task-2876's fabricated findings).
        # The file is placed under the REPOSITORY ROOT (not the process CWD,
        # which launchd sets to world/) and addressed repo-root-relative --
        # the exact shape a BUSINESS-PROCESSES.md read takes in production.
        repo_root = self._repo_root()
        source_dir = tempfile.mkdtemp(prefix='think tank-read-test-',
                                      dir=repo_root)
        rel = os.path.basename(source_dir) + '/BP.md'
        try:
            doc = os.path.join(source_dir, 'BP.md')
            with open(doc, 'w', encoding='utf-8') as handle:
                handle.write('## BP-73 webhooks\nOne bounded POST, no retries.')
            task = self._task()
            task['instructions'] = f'Agenda: audit the doc.\nREAD: {rel}'
            user = self._run_capturing_user(task, source_dir=source_dir)
            self.assertIn('SOURCE MATERIAL', user)
            self.assertIn(f'--- {rel} ---', user)
            self.assertIn('One bounded POST, no retries.', user)
        finally:
            shutil.rmtree(source_dir, ignore_errors=True)

    def test_read_directive_refuses_escape_and_marks_unreadable(self):
        # Containment: a path resolving outside the repository root is
        # refused inline (never a crash); a missing file is marked unreadable.
        source_dir = tempfile.mkdtemp(prefix='think tank-read-test-',
                                      dir=self._repo_root())
        try:
            task = self._task()
            task['instructions'] = ('Agenda: audit.\nREAD: ../../../outside.txt\n'
                                    'READ: missing.md')
            user = self._run_capturing_user(task, source_dir=source_dir)
            self.assertIn('SOURCE MATERIAL', user)
            self.assertIn('refused (outside the repository)', user)
            self.assertIn('unreadable', user)
            self.assertNotIn('--- ../../../outside.txt ---', user)
        finally:
            shutil.rmtree(source_dir, ignore_errors=True)

    def test_no_read_directives_leaves_the_prompt_alone(self):
        user = self._run_capturing_user(self._task())
        self.assertNotIn('SOURCE MATERIAL', user)

    def test_oversized_read_shows_head_tail_and_full_outline(self):
        # A large file cannot be shown whole: the scribe gets head + tail
        # plus an OUTLINE of every heading in the FULL file, so a section
        # past the cut is never claimed missing (NORA-172 'found' that
        # BP-07 and BP-70 did not exist -- both sat beyond a 24KB cut).
        repo_root = self._repo_root()
        source_dir = tempfile.mkdtemp(prefix='think tank-read-test-',
                                      dir=repo_root)
        rel = os.path.basename(source_dir) + '/big.md'
        try:
            filler = 'x' * 200 + '\n'
            chunks = ['## Intro\nintro text\n']
            # Push the BP-99 heading well past the 48KB head cut.
            while sum(len(c) for c in chunks) < 60 * 1024:
                chunks.append(filler)
            chunks.append('## BP-99 late section\nthe late body\n')
            while sum(len(c) for c in chunks) < 80 * 1024:
                chunks.append(filler)
            with open(os.path.join(source_dir, 'big.md'), 'w',
                      encoding='utf-8') as handle:
                handle.write(''.join(chunks))
            task = self._task()
            task['instructions'] = f'Agenda: audit the doc.\nREAD: {rel}'
            user = self._run_capturing_user(task, source_dir=source_dir)
            self.assertIn('MIDDLE ELIDED', user)
            self.assertIn('OUTLINE', user)
            self.assertIn('BP-99 late section', user)
            self.assertNotIn('never claim it is missing] ...', user[:1000])
        finally:
            shutil.rmtree(source_dir, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
