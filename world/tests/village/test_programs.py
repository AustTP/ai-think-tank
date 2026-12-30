"""Programs: the multi-team roll-up entity (2026-11-07 operator direction).

A program binds the pieces of one large ask across teams; the engine rolls
piece status up every pass, mints the owner's planning card once, and mints
the change-request card only when every piece is done/validated. Directors
own team/sprint creation -- the engine never mints piece cards itself."""
import unittest
from unittest import mock

import serve
import sim


def _program(**over):
    p = {
        'id': 'prog-1', 'title': 'Integrate the dankornas recommendations',
        'ownerAgentId': 'theo',
        'pieces': [
            {'title': 'Piece A: orchestration lane', 'teamId': 'ben',
             'taskType': 'code', 'deliverable': 'code', 'dependsOn': []},
            {'title': 'Piece B: memory service', 'teamId': 'ada',
             'taskType': 'code', 'deliverable': 'code',
             'dependsOn': ['Piece A: orchestration lane']},
        ],
        'status': 'planning', 'planningCardMinted': False,
        'crRequested': False,
    }
    p.update(over)
    return p


def _state(programs=None):
    return {
        'agentRoster': [
            {'id': 'theo', 'isAdmin': True},
            {'id': 'nora', 'villageChief': True, 'chiefOfVillage': 'main'},
        ],
        'teams': [{'id': 'ben', 'directorId': 'ben'},
                  {'id': 'ada', 'directorId': 'ada'}],
        'tasks': {}, 'workQueue': [],
        'programs': programs if programs is not None else [],
    }


class PieceStateTests(unittest.TestCase):
    def _run(self, program, tasks=None, queue=None):
        st = _state()
        st['tasks'] = tasks or {}
        st['workQueue'] = queue or []
        return sim._program_piece_states(program, st)

    def test_unminted_queued_open_done_cancelled(self):
        p = _program()
        states, all_done = self._run(p)
        self.assertEqual(states[p['pieces'][0]['title']], ('unminted', None))
        self.assertFalse(all_done)
        states, _ = self._run(p, queue=[{'title': p['pieces'][0]['title']}])
        self.assertEqual(states[p['pieces'][0]['title']], ('queued', None))
        states, _ = self._run(p, tasks={
            'task-1': {'id': 'task-1', 'title': p['pieces'][0]['title'], 'status': 'working'}})
        self.assertEqual(states[p['pieces'][0]['title']], ('working', 'task-1'))
        states, _ = self._run(p, tasks={
            'task-1': {'title': p['pieces'][0]['title'], 'status': 'done', 'reportPath': 'library/reports/x.md', 'reportPath': 'library/reports/x.md'},
            'task-2': {'title': p['pieces'][1]['title'], 'status': 'done', 'reportPath': 'library/reports/x.md', 'reportPath': 'library/reports/x.md'}})
        self.assertTrue(all(s == 'done' for s, _ in states.values()))
        states, all_done = self._run(p, tasks={
            'task-1': {'id': 'task-1', 'title': p['pieces'][0]['title'], 'status': 'cancelled'}})
        self.assertEqual(states[p['pieces'][0]['title']], ('cancelled', 'task-1'))
        self.assertFalse(all_done)


class PieceDepStampTests(unittest.TestCase):
    """Piece-level dependsOn reaches the dep gate as resolved TASK ids
    (live prog-4, 2026-12-30: raw piece titles on minted cards read absent
    forever, so the dependent ran while its prerequisite had died)."""

    def test_dep_titles_stamped_as_task_ids_once(self):
        p = _program()
        st = _state([p])
        title_a = p['pieces'][0]['title']
        title_b = p['pieces'][1]['title']
        states = {title_a: ('working', 'task-a'),
                  title_b: ('queued', 'task-b')}
        st['tasks'] = {'task-b': {'id': 'task-b', 'title': title_b,
                                  'status': 'queued'}}
        st['workQueue'] = [{'title': title_b, 'dependsOn': None}]
        sim._program_stamp_piece_deps(p, st, states)
        self.assertEqual(st['workQueue'][0]['dependsOn'], ['task-a'])
        self.assertEqual(st['tasks']['task-b']['dependsOn'], ['task-a'])
        # Idempotent: a second pass never rewrites an existing edge.
        sim._program_stamp_piece_deps(p, st, states)
        self.assertEqual(st['workQueue'][0]['dependsOn'], ['task-a'])

    def test_landed_or_unknown_dep_contributes_no_edge(self):
        p = _program()
        st = _state([p])
        title_b = p['pieces'][1]['title']
        states = {p['pieces'][0]['title']: ('done', 'task-a'),
                  title_b: ('queued', 'task-b')}
        st['workQueue'] = [{'title': title_b, 'dependsOn': None}]
        sim._program_stamp_piece_deps(p, st, states)
        self.assertIsNone(st['workQueue'][0]['dependsOn'])
        # A dep naming a piece this program does not hold: fail-open, no
        # edge, the dependent runs.
        p2 = _program()
        p2['pieces'][1]['dependsOn'] = ['Piece Z: not in this program']
        st2 = _state([p2])
        st2['workQueue'] = [{'title': p2['pieces'][1]['title'],
                             'dependsOn': None}]
        sim._program_stamp_piece_deps(p2, st2,
                                      {p2['pieces'][1]['title']:
                                       ('queued', 'task-b')})
        self.assertIsNone(st2['workQueue'][0]['dependsOn'])

    def test_unminted_dep_waits_and_a_cycle_stamps_nothing(self):
        p = _program()
        st = _state([p])
        # Dep not minted yet (no task id): stamp nothing this pass.
        states = {p['pieces'][0]['title']: ('unminted', None),
                  p['pieces'][1]['title']: ('queued', 'task-b')}
        st['workQueue'] = [{'title': p['pieces'][1]['title'],
                            'dependsOn': None}]
        sim._program_stamp_piece_deps(p, st, states)
        self.assertIsNone(st['workQueue'][0]['dependsOn'])
        # A dependsOn cycle in the spec stamps nothing (the DAG guard).
        p['pieces'][0]['dependsOn'] = [p['pieces'][1]['title']]
        st['tasks'] = {'task-a': {'id': 'task-a',
                                  'title': p['pieces'][0]['title'],
                                  'status': 'working'},
                       'task-b': {'id': 'task-b',
                                  'title': p['pieces'][1]['title'],
                                  'status': 'working'}}
        sim._program_stamp_piece_deps(
            p, st,
            {p['pieces'][0]['title']: ('working', 'task-a'),
             p['pieces'][1]['title']: ('queued', 'task-b')})
        self.assertIsNone(st['workQueue'][0]['dependsOn'])


class EnginePassTests(unittest.TestCase):
    def test_planning_card_minted_once_directed_to_owner(self):
        # pass 1: PLAN card; pass 2: the follow-through EXECUTE card (new
        # contract); pass 3: nothing. The PLAN card itself mints once.
        st = _state([_program()])
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw:
            sim._programs_pass(st, now_ms=10_000)
        self.assertEqual(qw.call_count, 1, 'the planning card mints once')
        item = qw.call_args[0][1][0]
        self.assertIn('[PLAN]', item['title'])
        # pass 2 with all pieces unminted mints the follow-through card;
        # both PLAN and EXECUTE are directed to the owner.
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw2:
            sim._programs_pass(st, now_ms=20_000)
        self.assertEqual(qw2.call_count, 1)
        self.assertEqual(qw2.call_args[0][1][0]['assignedTo'], 'theo')
        item = qw.call_args[0][1][0]
        self.assertEqual(item['assignedTo'], 'theo')
        self.assertTrue(item['directedTo'])
        self.assertEqual(item['priority'], 'high')
        self.assertIn('[PLAN]', item['title'])
        self.assertIn('CHIEF OF STAFF', item['instructions'])
        self.assertIn('convene and delegate', item['instructions'])
        self.assertIn('MEETING card', item['instructions'])
        self.assertIn('CI is green', item['instructions'])
        self.assertIn('sprints', item['instructions'])
        self.assertIn('write_report', item['instructions'],
                      'the plan must be filed as a Library report, not state surgery')
        self.assertIn('NEVER overwrite a report you already wrote', item['instructions'])
        self.assertNotIn('self_edit is', item['instructions'])
        self.assertEqual(st['programs'][0]['planningCardMinted'], True)
        self.assertEqual(st['programs'][0]['pieceStatus']
                         ['Piece A: orchestration lane'], 'unminted')

    def test_cr_card_only_when_every_piece_is_done(self):
        st = _state([_program(status='planning-card-minted',
                              planningCardMinted=True,
                              meetingCardMinted=True, piecesMinted=True)])
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw:
            sim._programs_pass(st, now_ms=10_000)
        self.assertFalse(qw.called, 'one piece still open: no CR yet')
        st['tasks'] = {
            'task-1': {'id': 'task-1', 'title': 'Piece A: orchestration lane',
                       'status': 'done', 'reportPath': 'library/reports/x.md', 'reportPath': 'library/reports/x.md'},
            'task-2': {'id': 'task-2', 'title': 'Piece B: memory service',
                       'status': 'done', 'reportPath': 'library/reports/x.md', 'reportPath': 'library/reports/x.md'}}
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw:
            sim._programs_pass(st, now_ms=20_000)
        self.assertTrue(qw.called)
        item = qw.call_args[0][1][0]
        self.assertIn('[CHANGE-REQUEST]', item['title'])
        self.assertEqual(item['assignedTo'], 'theo')
        self.assertIn('selfedit push window', item['instructions'])
        self.assertEqual(st['programs'][0]['status'], 'ready-for-cr')
        self.assertTrue(st['programs'][0]['crRequested'])

    def test_plan_lands_into_a_kickoff_meeting_the_engine_convenes(self):
        # The owner cannot file cards (commit-tier refusal, verified in
        # prog-2's EXECUTE report) -- so when the plan lands with nothing
        # moving, the ENGINE convenes the senior-director kickoff meeting,
        # once.
        st = _state([_program(status='planning-card-minted',
                              planningCardMinted=True)])
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw:
            sim._programs_pass(st, now_ms=10_000)
            sim._programs_pass(st, now_ms=20_000)
        self.assertEqual(qw.call_count, 1)
        item = qw.call_args[0][1][0]
        self.assertEqual(item['taskType'], 'meeting')
        self.assertEqual(item['facilitatorId'], 'theo')
        self.assertEqual(item['assignedTo'], 'theo')
        self.assertIn('theo', item['attendees'])
        self.assertIn('nora', item['attendees'])  # village chief invited
        self.assertIn('RATIFY', item['instructions'])
        self.assertTrue(st['programs'][0]['meetingCardMinted'])
        # exactly once
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw:
            sim._programs_pass(st, now_ms=30_000)
        self.assertEqual(qw.call_count, 0)

    def test_piece_cards_mint_only_after_the_meeting_completes(self):
        # The engine never mints piece cards while the meeting is live;
        # once it is done, every piece is minted verbatim and directed to
        # its owning team's director (unclaimed -> shared backlog).
        prog = _program(status='planning-card-minted',
                        planningCardMinted=True, meetingCardMinted=True)
        st = _state([prog])
        st['tasks'] = {'task-m': {'id': 'task-m', 'status': 'working',
                                  'title': '[MEETING] prog-1 kickoff: '
                                           'ownership and sequencing'}}
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw:
            sim._programs_pass(st, now_ms=10_000)
        self.assertEqual(qw.call_count, 0, 'meeting still live: no pieces')
        # a CANCELLED meeting ratifies nothing: the meeting is re-convened
        st['tasks']['task-m']['status'] = 'cancelled'
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw:
            sim._programs_pass(st, now_ms=15_000)
        self.assertEqual(qw.call_count, 0)
        self.assertFalse(prog['meetingCardMinted'],
                         'a dead meeting must be convened again')
        prog['meetingCardMinted'] = True
        st['tasks']['task-m']['status'] = 'done'
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw:
            sim._programs_pass(st, now_ms=20_000)
        self.assertTrue(qw.called)
        items = qw.call_args[0][1]
        self.assertEqual(len(items), 2)
        by_title = {i['title']: i for i in items}
        self.assertIn('Piece A: orchestration lane', by_title)
        self.assertEqual(by_title['Piece A: orchestration lane']['assignedTo'],
                         'ben', 'piece directed to the owning director')
        self.assertEqual(by_title['Piece B: memory service']['assignedTo'],
                         'ada')
        self.assertTrue(prog['piecesMinted'])


    def test_piece_cards_reissue_after_a_terminal_death_with_cooldown(self):
        # Infrastructure deaths (restart churn, provider timeouts) must not
        # strand the program: a blocked piece card is re-minted once per
        # cooldown window, directed to the owning director.
        prog = _program(status='planning-card-minted',
                        planningCardMinted=True, meetingCardMinted=True,
                        piecesMinted=True)
        st = _state([prog])
        st['tasks'] = {
            'task-a': {'id': 'task-a', 'status': 'blocked', 'blockedAt': 5,
                       'createdAt': 5,
                       'title': 'Piece A: orchestration lane'},
            'task-b': {'id': 'task-b', 'status': 'done', 'reportPath': 'library/reports/x.md', 'createdAt': 6,
                       'title': 'Piece B: memory service'}}
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw:
            sim._programs_pass(st, now_ms=10_000)
        self.assertTrue(qw.called)
        items = qw.call_args[0][1]
        self.assertEqual([i['title'] for i in items],
                         ['Piece A: orchestration lane'])
        self.assertEqual(items[0]['assignedTo'], 'ben')
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw:
            sim._programs_pass(st, now_ms=20_000)
        self.assertEqual(qw.call_count, 0, 'cooldown holds')
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw:
            sim._programs_pass(st, now_ms=10_000 + 31 * 60 * 1000)
        self.assertEqual(qw.call_count, 1, 'a new window re-arms')


    def test_reissue_hands_over_previous_attempt_artifacts(self):
        # Operator, 2026-12-29 (prog-3): a re-issued piece card that says
        # only "pick the work up" re-failed identically on every cooldown
        # because the next worker had no pointer to the dead attempt's
        # workspace or files. The re-issue must carry the previous card's
        # recorded artifacts (machine identifiers, not free text), and a
        # bare death must say so explicitly.
        prog = _program(status='planning-card-minted',
                        planningCardMinted=True, meetingCardMinted=True,
                        piecesMinted=True)
        st = _state([prog])
        st['tasks'] = {
            'task-a': {'id': 'task-a', 'status': 'blocked', 'blockedAt': 5,
                       'createdAt': 5,
                       'title': 'Piece A: orchestration lane',
                       'stagedWorkspace': 'stage-abc123',
                       'writtenPy': ['world/realrail.py'],
                       'sandboxId': 'sb-9'},
            'task-b': {'id': 'task-b', 'status': 'done', 'reportPath': 'library/reports/x.md', 'createdAt': 6,
                       'title': 'Piece B: memory service'}}
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw:
            sim._programs_pass(st, now_ms=10_000)
        items = qw.call_args[0][1]
        ins = items[0]['instructions']
        self.assertIn('task-a', ins)
        self.assertIn('stagedWorkspace=stage-abc123', ins)
        self.assertIn('sandboxId=sb-9', ins)
        self.assertIn('world/realrail.py', ins)
        self.assertIn('RESUME', ins)
        self.assertIn('reportPath', ins)
        # The re-issue carries reissueOf: the twin-dedup must never count the
        # dead card as an open twin and swallow the re-mint (prog-3, live
        # 2026-12-29: blocked card starved the piece until the grace window).
        self.assertEqual(items[0].get('reissueOf'), 'task-a')
        # A death with no artifacts names that fact instead.
        st['tasks']['task-a'].pop('stagedWorkspace')
        st['tasks']['task-a'].pop('writtenPy')
        st['tasks']['task-a'].pop('sandboxId')
        st['tasks']['task-a']['blockedAt'] = 10_000 + 31 * 60 * 1000 - 1
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw2:
            sim._programs_pass(st, now_ms=10_000 + 31 * 60 * 1000)
        items2 = qw2.call_args[0][1]
        ins2 = items2[0]['instructions']
        self.assertIn('left no recorded artifacts', ins2)
        self.assertNotIn('RESUME', ins2)


    def test_hollow_done_card_never_stamps_a_piece_done(self):
        # prog-2, 2026-11-08: cards closed with an empty reportPath and no
        # artifact; the roll-up read them as landed and the CR premise was
        # false. A done card must carry delivery evidence to stamp done, and
        # a program of hollow cards must never reach the CR branch.
        prog = _program(status='planning-card-minted',
                        planningCardMinted=True, meetingCardMinted=True,
                        piecesMinted=True, crRequested=False)
        st = _state([prog])
        st['tasks'] = {
            'task-a': {'id': 'task-a', 'status': 'done', 'createdAt': 5,
                       'title': 'Piece A: orchestration lane'},
            'task-b': {'id': 'task-b', 'status': 'done', 'createdAt': 6,
                       'title': 'Piece B: memory service'}}
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw:
            sim._programs_pass(st, now_ms=10_000)
        self.assertEqual(qw.call_count, 0, 'no CR on hollow pieces')
        piece_status = prog['pieceStatus']
        self.assertEqual(piece_status['Piece A: orchestration lane'],
                         'unverified')
        self.assertEqual(piece_status['Piece B: memory service'],
                         'unverified')

    def test_dead_cr_card_is_reminted_despite_ready_for_cr(self):
        # The CR card can die (cancel/failed) after ready-for-cr was set; the
        # one-shot status guard must not strand the program forever. The
        # engine re-mints the CR card on the same cooldown the pieces use.
        prog = _program(status='ready-for-cr', planningCardMinted=True,
                        meetingCardMinted=True, piecesMinted=True,
                        crRequested=True)
        st = _state([prog])
        st['tasks'] = {
            'task-a': {'id': 'task-a', 'status': 'done', 'reportPath': 'library/reports/x.md', 'createdAt': 5,
                       'title': 'Piece A: orchestration lane'},
            'task-b': {'id': 'task-b', 'status': 'done', 'reportPath': 'library/reports/x.md', 'createdAt': 6,
                       'title': 'Piece B: memory service'},
            'task-cr': {'id': 'task-cr', 'status': 'cancelled',
                        'createdAt': 7,
                        'title': '[CHANGE-REQUEST] Program prog-1: '
                                 'Integrate the dankornas recommendations'}}
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw:
            sim._programs_pass(st, now_ms=10_000)
        self.assertTrue(qw.called, 'a dead CR card is re-minted')
        item = qw.call_args[0][1][0]
        self.assertEqual(item['title'],
                         '[CHANGE-REQUEST] Program prog-1: '
                         'Integrate the dankornas recommendations')
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw:
            sim._programs_pass(st, now_ms=20_000)
        self.assertEqual(qw.call_count, 0, 'cooldown holds')
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw:
            sim._programs_pass(st, now_ms=10_000 + 31 * 60 * 1000)
        self.assertEqual(qw.call_count, 1, 'a new window re-arms')

    def test_live_cr_card_is_not_reminted(self):
        prog = _program(status='ready-for-cr', planningCardMinted=True,
                        meetingCardMinted=True, piecesMinted=True,
                        crRequested=True)
        st = _state([prog])
        st['tasks'] = {
            'task-a': {'id': 'task-a', 'status': 'done', 'reportPath': 'library/reports/x.md', 'createdAt': 5,
                       'title': 'Piece A: orchestration lane'},
            'task-b': {'id': 'task-b', 'status': 'done', 'reportPath': 'library/reports/x.md', 'createdAt': 6,
                       'title': 'Piece B: memory service'},
            'task-cr': {'id': 'task-cr', 'status': 'working',
                        'createdAt': 7,
                        'title': '[CHANGE-REQUEST] Program prog-1: '
                                 'Integrate the dankornas recommendations'}}
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw:
            sim._programs_pass(st, now_ms=10_000)
        self.assertEqual(qw.call_count, 0)


class ProgramApiTests(unittest.TestCase):
    def _client(self):
        from fastapi.testclient import TestClient
        return TestClient(serve.app)

    def test_create_validates_and_lists(self):
        st = _state()
        c = self._client()
        with mock.patch.object(serve, 'verify_session', return_value=True), \
                mock.patch.object(serve, 'get_state_from_db',
                                  return_value=st), \
                mock.patch.object(serve, 'save_state_to_db',
                                  return_value=True):
            r = c.post('/api/intent/programs', json={'title': 'x'})
            self.assertEqual(r.status_code, 400)
            r = c.post('/api/intent/programs', json={
                'title': 'Program', 'ownerAgentId': 'theo',
                'pieces': [{'title': 'Piece A'}]})
            self.assertEqual(r.status_code, 200, r.text)
            pid = r.json()['program']['id']
            r = c.get('/api/programs')
            self.assertEqual(r.json()['programs'][0]['id'], pid)
            self.assertEqual(r.json()['programs'][0]['rollup'][0]['state'],
                             'unminted')

    def test_delete(self):
        st = _state([_program()])
        c = self._client()
        with mock.patch.object(serve, 'verify_session', return_value=True), \
                mock.patch.object(serve, 'get_state_from_db',
                                  return_value=st), \
                mock.patch.object(serve, 'save_state_to_db',
                                  return_value=True):
            r = c.delete('/api/programs/prog-1')
            self.assertEqual(r.status_code, 200)
            self.assertEqual(st['programs'], [])


class CadenceWindowTests(unittest.TestCase):
    def test_fine_cadences_accepted_by_validation(self):
        for cadence in ('30min', 'hourly'):
            item, err = serve._validate_scheduled_item({
                'title': 'x', 'ownerRole': 'regional-vp', 'cadence': cadence})
            self.assertIsNone(err, cadence)
            self.assertEqual(item['cadence'], cadence)

    def test_scheduled_items_accept_an_explicit_priority(self):
        item, err = serve._validate_scheduled_item({
            'title': 'x', 'ownerRole': 'regional-vp', 'cadence': 'hourly',
            'priority': 'high'})
        self.assertIsNone(err)
        self.assertEqual(item['priority'], 'high')
        _, err = serve._validate_scheduled_item({
            'title': 'x', 'ownerRole': 'regional-vp', 'cadence': 'hourly',
            'priority': 'whenever'})
        self.assertIsNotNone(err)

    def test_engine_knows_the_fine_cadences(self):
        self.assertIn('30min', sim.SCHEDULED_CADENCE_MS)
        self.assertEqual(sim.SCHEDULED_CADENCE_MS['30min'], 30 * 60 * 1000)

    def test_digest_window_reflects_since(self):
        import datetime
        import json
        now = datetime.datetime(2026, 11, 7, 21, 30,
                                tzinfo=datetime.timezone.utc).timestamp()
        rows = [(now - 600, json.dumps({'preview':
                    '[AI Think Tank] Failure: A content run was abandoned\n\nAgent: z'}))]
        written = {}

        class FakeFile:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def write(self, text):
                written['text'] = text

        with mock.patch.object(serve, '_db') as db, \
                mock.patch.object(serve, '_safe_library_path',
                                  return_value='/tmp/digest.md'), \
                mock.patch.object(serve, 'log_action'), \
                mock.patch('builtins.open', return_value=FakeFile()), \
                mock.patch.object(serve.os.path, 'dirname',
                                  return_value='/tmp'):
            conn = mock.MagicMock()
            conn.execute.return_value.fetchall.return_value = rows
            db.return_value.__enter__.return_value = conn
            serve.write_telegram_alert_digest(
                now=now, since_ts=now - 600)
        self.assertIn('last 0.25h', written['text'],
                      'a 10-minute window rounds up to the quarter-hour floor')


if __name__ == '__main__':
    unittest.main()


class PieceTitleRootTests(unittest.TestCase):
    def test_piece_done_via_its_fix_chain_rolls_up(self):
        # Repair chains prefix 'Fix: '/'Review: ' onto the root card's
        # title; a piece whose fix card completed must roll up as done
        # (PROG-1D sat 'failed' while its fix card was done).
        prog = _program(status='planning-card-minted',
                        planningCardMinted=True, meetingCardMinted=True,
                        piecesMinted=True)
        st = _state([prog])
        st['tasks'] = {
            't1': {'id': 't1', 'status': 'failed', 'createdAt': 1,
                   'title': 'Piece A: orchestration lane'},
            't2': {'id': 't2', 'status': 'done', 'reportPath': 'library/reports/x.md', 'createdAt': 2,
                   'title': 'Fix: Piece A: orchestration lane'},
            't3': {'id': 't3', 'status': 'done', 'reportPath': 'library/reports/x.md', 'createdAt': 3,
                   'title': 'Piece B: memory service'}}
        states, all_done = sim._program_piece_states(prog, st)
        self.assertEqual(states['Piece A: orchestration lane'][0], 'done')
        self.assertTrue(all_done)
