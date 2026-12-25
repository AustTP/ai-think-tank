"""Client-engagement clearances (operator, 2026-12-16, Southwest-style).

Agents may be RENTED to external clients. Client material lives under
library/clients/<client>/ (confidential) and clients/<client>/restricted/
(named allowlist). Clearances are roster fields (clientClearances /
clientRestricted) granted only through the operator endpoint; internal
tree paths stay readable by everyone, exactly as before. Deny-by-default
for client namespaces; player/admin cross everything.

Hermetic: DB + library redirected to a throwaway temp dir (the pattern
every other sim test uses).
"""
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402
import content  # noqa: E402
import sim  # noqa: E402
from integrations import bank  # noqa: E402


def _roster_state(*agents):
    return {'agentRoster': list(agents)}


class PathClassification(unittest.TestCase):
    def test_client_namespace_classifies(self):
        self.assertEqual(serve._library_path_client('clients/acme/report.md'),
                         ('acme', False))

    def test_restricted_subtree_classifies(self):
        self.assertEqual(
            serve._library_path_client('clients/acme/restricted/keys.md'),
            ('acme', True))

    def test_internal_tree_has_no_client(self):
        self.assertIsNone(serve._library_path_client('findings/x.md'))
        self.assertIsNone(serve._library_path_client('archive/y.md'))

    def test_traversal_guarded_shapes(self):
        self.assertIsNone(serve._library_path_client('clients/'))
        self.assertIsNone(serve._library_path_client('clients'))


class AccessChecks(unittest.TestCase):
    def test_internal_paths_stay_open_to_everyone(self):
        state = _roster_state({'id': 'a'})
        self.assertTrue(serve._may_access_client_path(state, 'a', 'findings/x.md'))
        self.assertTrue(serve._may_access_client_path(state, None, 'findings/x.md'))

    def test_client_path_denied_without_clearance(self):
        state = _roster_state({'id': 'a'})
        self.assertFalse(
            serve._may_access_client_path(state, 'a', 'clients/acme/r.md'))

    def test_client_path_allowed_with_clearance(self):
        state = _roster_state({'id': 'a', 'clientClearances': ['acme']})
        self.assertTrue(
            serve._may_access_client_path(state, 'a', 'clients/acme/r.md'))

    def test_restricted_needs_the_allowlist(self):
        state = _roster_state({'id': 'a', 'clientClearances': ['acme']})
        self.assertFalse(serve._may_access_client_path(
            state, 'a', 'clients/acme/restricted/keys.md'))
        state = _roster_state({'id': 'a', 'clientClearances': ['acme'],
                               'clientRestricted': ['acme']})
        self.assertTrue(serve._may_access_client_path(
            state, 'a', 'clients/acme/restricted/keys.md'))

    def test_player_and_admin_cross_everything(self):
        state = _roster_state({'id': 'boss', 'isAdmin': True})
        self.assertTrue(serve._may_access_client_path(
            state, 'player', 'clients/acme/restricted/keys.md'))
        self.assertTrue(serve._may_access_client_path(
            state, 'boss', 'clients/globex/restricted/keys.md'))

    def test_unknown_state_fails_closed_for_client_paths(self):
        self.assertFalse(serve._may_access_client_path(None, 'a', 'clients/acme/r.md'))
        self.assertTrue(serve._may_access_client_path(None, 'a', 'findings/x.md'))


class ClearanceEndpoint(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='think-tank-clr-test-')
        self._cm = unittest.mock.patch.multiple(
            serve,
            DB_PATH=os.path.join(self.tmp, 'test.db'),
            THINK_TANK_DIR=self.tmp,
            AGENTS_DIR=os.path.join(self.tmp, 'agents'),
            LIBRARY_DIR=os.path.join(self.tmp, 'library'),
            PASSPORT_PATH=os.path.join(self.tmp, 'library', '.passport.json'),
        )
        self._cm.start()
        serve.init_db()
        self._state = _roster_state(
            {'id': 'a', 'name': 'Ana', 'role': 'Engineer'},
            {'id': 'boss', 'name': 'Eli', 'isAdmin': True})

    def tearDown(self):
        self._cm.stop()

        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _patch_state(self):
        return unittest.mock.patch.object(
            serve, 'get_state_from_db', return_value=dict(self._state))

    def test_grant_and_revoke_round_trip(self):
        with self._patch_state() as ps, \
                unittest.mock.patch.object(serve, 'save_state_to_db'), \
                unittest.mock.patch.object(serve, '_operator_gate',
                                           return_value=(True, 'player')), \
                unittest.mock.patch.object(serve, 'log_action'):
            body = {'agentId': 'a', 'client': 'Acme', 'level': 'client'}
            ok, status, payload = _post(body)
            self.assertTrue(ok)
            self.assertEqual(payload['clientClearances'], ['acme'])
            self.assertEqual(payload['clientRestricted'], [])
            body = {'agentId': 'a', 'client': 'acme', 'level': 'restricted'}
            ok, status, payload = _post(body)
            self.assertEqual(payload['clientRestricted'], ['acme'])
            body = {'agentId': 'a', 'client': 'acme', 'level': 'none'}
            ok, status, payload = _post(body)
            self.assertEqual(payload['clientClearances'], [])
            self.assertEqual(payload['clientRestricted'], [])

    def test_requires_operator_gate_and_known_agent(self):
        with unittest.mock.patch.object(serve, '_operator_gate',
                                        return_value=(False, None)):
            ok, status, payload = _post({'agentId': 'a', 'client': 'acme',
                                         'level': 'client'})
            self.assertEqual(status, 401)
        with self._patch_state(), \
                unittest.mock.patch.object(serve, '_operator_gate',
                                           return_value=(True, 'player')), \
                unittest.mock.patch.object(serve, 'save_state_to_db'), \
                unittest.mock.patch.object(serve, 'log_action'):
            ok, status, payload = _post({'agentId': 'ghost', 'client': 'acme',
                                         'level': 'client'})
            self.assertEqual(status, 404)


def _post(body):
    """Drive the clearance endpoint's handler directly with a fake request.
    An explicit loop: a shared-thread event loop from another test must not
    decide whether this endpoint can run (order-dependent failures)."""
    import asyncio
    import json as _json

    class _Req:
        async def json(self):
            return body

    loop = asyncio.new_event_loop()
    try:
        resp = loop.run_until_complete(serve.clients_clearance_set(_Req()))
    finally:
        loop.close()
    return (resp.status_code == 200, resp.status_code,
            _json.loads(bytes(resp.body)))


class ToolGuards(unittest.TestCase):
    """The agent tool layer is the in-process path agents actually use; the
    clearance guard must live there, not only on the HTTP endpoints."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='think-tank-clr-tool-')
        self._cm = unittest.mock.patch.multiple(
            serve,
            DB_PATH=os.path.join(self.tmp, 'test.db'),
            THINK_TANK_DIR=self.tmp,
            AGENTS_DIR=os.path.join(self.tmp, 'agents'),
            LIBRARY_DIR=os.path.join(self.tmp, 'library'),
            PASSPORT_PATH=os.path.join(self.tmp, 'library', '.passport.json'),
        )
        self._cm.start()
        serve.init_db()
        self._state = _roster_state({'id': 'worker'})

    def tearDown(self):
        self._cm.stop()

        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_read_tool_refuses_uncleared_client_path(self):
        os.makedirs(os.path.join(serve.LIBRARY_DIR, 'clients', 'acme'),
                    exist_ok=True)
        with open(os.path.join(serve.LIBRARY_DIR, 'clients', 'acme', 'r.md'),
                  'w') as fh:
            fh.write('client secret')
        denials = []
        ex = content._make_library_tools_executor('worker')
        with unittest.mock.patch.object(
                serve, 'get_state_from_db', return_value=dict(self._state)), \
                unittest.mock.patch.object(
                    serve, 'log_action',
                    side_effect=lambda who, act, det, **kw:
                    denials.append((act, det))):
            out = ex('read_library_file', {'path': 'clients/acme/r.md'})
        self.assertIn('Not authorized', out)
        self.assertNotIn('client secret', out)
        self.assertEqual(denials[0][0], 'library_read_denied')

    def test_read_tool_allows_cleared_and_internal_paths(self):
        os.makedirs(os.path.join(serve.LIBRARY_DIR, 'clients', 'acme'),
                    exist_ok=True)
        with open(os.path.join(serve.LIBRARY_DIR, 'clients', 'acme', 'r.md'),
                  'w') as fh:
            fh.write('acme material')
        state = _roster_state({'id': 'worker', 'clientClearances': ['acme']})
        ex = content._make_library_tools_executor('worker')
        with unittest.mock.patch.object(
                serve, 'get_state_from_db', return_value=state), \
                unittest.mock.patch.object(serve, 'log_action'):
            out = ex('read_library_file', {'path': 'clients/acme/r.md'})
        self.assertIn('acme material', out)

    def test_search_filter_hides_foreign_clients(self):
        os.makedirs(os.path.join(serve.LIBRARY_DIR, 'clients', 'acme'),
                    exist_ok=True)
        os.makedirs(os.path.join(serve.LIBRARY_DIR, 'clients', 'globex'),
                    exist_ok=True)
        os.makedirs(os.path.join(serve.LIBRARY_DIR, 'findings'), exist_ok=True)
        for rel, text in (('clients/acme/a.md', 'orbit needle'),
                          ('clients/globex/g.md', 'orbit needle'),
                          ('findings/f.md', 'orbit needle')):
            with open(os.path.join(serve.LIBRARY_DIR, rel), 'w') as fh:
                fh.write(text)
        matches = serve._library_search_matches(
            'orbit needle', state=self._state,
            clearances=(set(), set()))
        paths = [m['path'] for m in matches]
        self.assertNotIn('clients/acme/a.md', paths)
        self.assertNotIn('clients/globex/g.md', paths)
        self.assertIn('findings/f.md', paths)
        matches = serve._library_search_matches(
            'orbit needle', state=_roster_state(
                {'id': 'w', 'clientClearances': ['acme']}),
            clearances=(('acme',), ()))
        self.assertEqual(sorted(m['path'] for m in matches),
                         ['clients/acme/a.md', 'findings/f.md'])
        everything = serve._library_search_matches(
            'orbit needle', state=self._state)
        self.assertEqual(len(everything), 3)


class ContaminationGate(unittest.TestCase):
    """A client deliverable citing ANOTHER client's material is a leak: the
    writer could only hold the other engagement's paths via its OTHER
    engagement. The provenance gate refuses it before any fetch check."""

    def test_foreign_citation_refused(self):
        gap = sim._research_client_citation_leak(
            'clients/acme/report.md',
            'sources: clients/globex/brief.md and clients/acme/own.md')
        self.assertIn('client-isolation', gap)
        self.assertIn('clients/globex/', gap)

    def test_own_and_internal_citations_pass(self):
        self.assertIsNone(sim._research_client_citation_leak(
            'clients/acme/report.md',
            'sources: clients/acme/own.md and findings/f.md'))
        self.assertIsNone(sim._research_client_citation_leak(
            'archive/report.md', 'sources: clients/anything/x.md'))


class TaskScope(unittest.TestCase):
    """_task_client_scope: a task's engagement derives from the
    client-namespace references in its OWN fields, so every surface that
    classifies client work (memory placement, meeting staffing, minutes
    location) stays consistent with the paths the task names."""

    def test_scope_from_source_paths(self):
        task = {'sourcePaths': ['clients/acme/brief.md', 'findings/x.md']}
        self.assertEqual(serve._task_client_scope(task), 'acme')

    def test_scope_from_instructions(self):
        task = {'instructions': 'Read clients/globex/spec.md and report.'}
        self.assertEqual(serve._task_client_scope(task), 'globex')

    def test_ambiguous_two_clients_is_none(self):
        task = {'sourcePaths': ['clients/acme/a.md', 'clients/globex/b.md']}
        self.assertIsNone(serve._task_client_scope(task))

    def test_internal_task_is_none(self):
        self.assertIsNone(serve._task_client_scope(
            {'instructions': 'read findings/x.md', 'sourcePaths': ['archive/y.md']}))
        self.assertIsNone(serve._task_client_scope(None))

    def test_owner_customer_card_hidden_from_other_renters(self):
        # Shared tenancy (2026-12-24): a renter-owned card is invisible to
        # other renters' workers even before any client-namespace scope
        # applies (existence itself is the leak).
        task = {'ownerCustomer': 'acme', 'title': 'Acme sweep'}
        with unittest.mock.patch.object(
                bank, '_pilot_customer_for_agent',
                side_effect=lambda aid: 'acme' if aid == 'a1'
                else ('beta' if aid == 'b1' else None)):
            self.assertTrue(serve._may_see_task({}, 'a1', task),
                            'the owner renter sees their own card')
            self.assertTrue(serve._may_see_task({}, 'staff', task),
                            'unbound tank staff see renter cards')
            self.assertFalse(serve._may_see_task({}, 'b1', task),
                             'another renter never sees the card exists')

    def test_unowned_card_stays_visible_to_everyone(self):
        # None = the tank's own/shared work: today's behavior unchanged.
        task = {'title': 'wiki upkeep'}
        self.assertTrue(serve._may_see_task({}, 'a1', task))

    def test_owner_customer_never_bypasses_client_scope(self):
        # The client-namespace clearance still applies ON TOP of the
        # owner stamp: a same-customer agent without the engagement
        # clearance stays blocked.
        task = {'ownerCustomer': 'acme',
                'instructions': 'read clients/globex/spec.md and report.'}
        with unittest.mock.patch.object(
                bank, '_pilot_customer_for_agent',
                return_value='acme'), \
             unittest.mock.patch.object(
                 serve, '_agent_client_clearances', create=True,
                 return_value=(set(), set())):
            self.assertFalse(serve._may_see_task({}, 'a1', task))

    def test_collab_card_visible_to_every_participant(self):
        # Slice 3 (2026-12-24): a cross-renter collab card names every
        # participating customer; their workers see it, other renters
        # still do not.
        task = {'ownerCustomer': 'acme', 'collabCustomers': ['beta'],
                'title': 'Joint sweep'}
        with unittest.mock.patch.object(
                bank, '_pilot_customer_for_agent',
                side_effect=lambda aid: {'a1': 'acme', 'b1': 'beta',
                                         'c1': 'gamma'}.get(aid)):
            self.assertTrue(serve._may_see_task({}, 'a1', task),
                            'the owner sees the collab card')
            self.assertTrue(serve._may_see_task({}, 'b1', task),
                            'the collab partner sees it')
            self.assertFalse(serve._may_see_task({}, 'c1', task),
                             'a non-participating renter never sees it')

    def test_collab_only_card_has_no_single_owner(self):
        # A card can be collab-only (no ownerCustomer): every named
        # customer's workers see it; the tank's unbound staff do too.
        task = {'collabCustomers': ['beta', 'gamma']}
        with unittest.mock.patch.object(
                bank, '_pilot_customer_for_agent',
                side_effect=lambda aid: {'a1': 'acme', 'b1': 'beta',
                                         'c1': 'gamma'}.get(aid)):
            self.assertTrue(serve._may_see_task({}, 'b1', task))
            self.assertTrue(serve._may_see_task({}, 'c1', task))
            self.assertFalse(serve._may_see_task({}, 'a1', task),
                             'an uninvolved renter never sees it')


class MeetingStaffing(unittest.TestCase):
    """A meeting over client material is staffed only by cleared agents
    (player/admin cross); the agenda names the scope so the meeting
    executor relocates the minutes; an engagement with no cleared staff
    does not convene (fail closed)."""

    def _state(self):
        return {'agentRoster': [
            {'id': 'acme-lead', 'name': 'Lead',
             'clientClearances': ['acme']},
            {'id': 'boss', 'name': 'Boss', 'isAdmin': True},
            {'id': 'intern', 'name': 'Intern'},
        ]}

    def _req(self, **over):
        req = {'id': 'iss-x', 'title': 'Engagement sync', 'filedBy': 'boss',
               'facilitatorId': 'intern',
               'attendees': ['acme-lead', 'boss', 'intern'],
               'teamId': None,
               'summary': 'work over clients/acme/brief.md',
               'reason': 'discuss the brief', 'userStory': '',
               'acceptanceCriteria': '', 'never': '', 'sourceFiles': [],
               'budgetUsd': None, 'budgetBand': None, 'lane': None}
        req.update(over)
        return req

    def _queue(self, state, req):
        captured = []

        def fake_queue(_state, items):
            captured.extend(items)

        with unittest.mock.patch.object(sim, 'queue_work', fake_queue):
            sim._queue_refined_meeting(state, req,
                                       {'scrumMasterId': 'boss'})
        return captured

    def test_uncleared_attendees_filtered_facilitator_swapped(self):
        captured = self._queue(self._state(), self._req())
        self.assertEqual(len(captured), 1)
        item = captured[0]
        self.assertNotIn('intern', item['attendees'])
        self.assertIn('acme-lead', item['attendees'])
        self.assertIn('boss', item['attendees'])
        # The uncleared facilitator loses the pin to a cleared attendee.
        self.assertEqual(item['facilitatorId'], 'acme-lead')
        self.assertIn('clients/acme/', item['instructions'])

    def test_unstaffed_engagement_does_not_convene(self):
        state = self._state()
        del state['agentRoster'][0]['clientClearances']
        state['agentRoster'][0]['id'] = 'unrelated'
        req = self._req(attendees=['unrelated'], facilitatorId='unrelated')
        captured = self._queue(state, req)
        self.assertEqual(captured, [])

    def test_admin_facilitator_keeps_the_pin(self):
        req = self._req(facilitatorId='boss',
                        attendees=['acme-lead', 'boss'])
        captured = self._queue(self._state(), req)
        self.assertEqual(captured[0]['facilitatorId'], 'boss')

    def test_internal_meetings_are_untouched(self):
        req = self._req(summary='tank retro',
                        attendees=['acme-lead', 'boss', 'intern'],
                        facilitatorId='intern')
        captured = self._queue(self._state(), req)
        self.assertEqual(len(captured), 1)
        self.assertIn('intern', captured[0]['attendees'])
        self.assertEqual(captured[0]['facilitatorId'], 'intern')


class MinutesRelocation(unittest.TestCase):
    def test_scoped_minutes_live_in_the_client_namespace(self):
        import agents.minutes_persist as mp
        path = mp.minutes_path('task-1', scope='acme')
        self.assertIn(os.path.join('clients', 'acme', 'minutes'), path)
        self.assertIn('task-1.json', path)

    def test_internal_minutes_unchanged(self):
        import agents.minutes_persist as mp
        self.assertIn(os.path.join('minutes', 'task-1.json'),
                      mp.minutes_path('task-1'))


class DigestIsolation(unittest.TestCase):
    """Both standing scan items name the rule: client material never
    reaches the digest or the Telegram channel (belt; the read/search
    guards are the suspenders)."""

    def test_digest_and_scan_items_name_the_isolation_rule(self):
        self.assertIn('library/clients/',
                      sim._SCHEDULED_SEED_ITEM['instructions'])
        self.assertIn('library/clients/',
                      sim._SCHEDULED_VILLAGE_SCAN_ITEM['instructions'])


class HybridMemoryInheritance(unittest.TestCase):
    """Client-scoped work memory relocates into the engagement's namespace
    (read guard protects it) and is never semantically embedded: the rag
    index is a tank-wide retrieval surface, and findability is the leak
    file relocation cannot fix."""

    def setUp(self):
        self._old_library = serve.LIBRARY_DIR
        serve.LIBRARY_DIR = tempfile.mkdtemp(prefix='think-tank-clr-hybrid-')

    def tearDown(self):
        import shutil
        shutil.rmtree(serve.LIBRARY_DIR, ignore_errors=True)
        serve.LIBRARY_DIR = self._old_library

    def test_scoped_task_memory_lands_in_the_client_tree(self):
        task = {'id': 'task-c1', 'title': 'Engagement work',
                'instructions': 'read clients/acme/brief.md'}
        path = content._hybrid_memory_path('ruth', task)
        self.assertIn(os.path.join('clients', 'acme'), path)
        self.assertTrue(content._hybrid_memory_append(
            'ruth', task, 'plan: read the brief first'))
        digest = content._hybrid_memory_digest('ruth', task)
        self.assertIn('plan: read the brief first', digest)

    def test_internal_task_memory_stays_flat(self):
        task = {'id': 'task-i1', 'title': 'Internal work',
                'instructions': 'read findings/x.md'}
        path = content._hybrid_memory_path('ruth', task)
        self.assertNotIn('clients', path.split(os.sep)[-3:-1])
        self.assertTrue(content._hybrid_memory_append('ruth', task, 'note'))
        self.assertIn('task-i1.md', path)

    def test_scoped_memory_is_never_embedded(self):
        task = {'id': 'task-c2', 'title': 'Engagement work',
                'instructions': 'read clients/globex/spec.md'}
        with unittest.mock.patch.object(serve, '_rag_ensure_table') as t, \
                unittest.mock.patch.object(serve, '_rag_embed') as e:
            content._hybrid_embed_memory('ruth', task, 'secret plan text')
            t.assert_not_called()
            e.assert_not_called()


class TaskSurfaceVisibility(unittest.TestCase):
    """Card-level confidentiality: client-scoped tasks are invisible or
    neutralized on the shared task surfaces (project_board, team_status)
    for viewers without the engagement's clearance; internal tasks are
    unchanged for everyone."""

    def _state(self, clearances=None, admin=False):
        entry = {'id': 'worker'}
        if clearances:
            entry['clientClearances'] = clearances
        return {'agentRoster': [dict(entry, isAdmin=admin) if admin else entry]}

    def _task(self, **over):
        task = {'id': 'task-e1', 'title': 'Acme integration sync',
                'taskType': 'report', 'status': 'open',
                'instructions': 'work over clients/acme/brief.md'}
        task.update(over)
        return task

    def test_helper_hides_scoped_tasks_from_uncleared_viewers(self):
        state = self._state()
        self.assertFalse(serve._may_see_task(state, 'worker', self._task()))
        self.assertTrue(serve._may_see_task(
            state, 'worker', self._task(instructions='internal work')))
        self.assertTrue(serve._may_see_task(
            self._state(clearances=['acme']), 'worker', self._task()))
        self.assertTrue(serve._may_see_task(
            self._state(admin=True), 'worker', self._task()))

    def test_project_board_hides_scoped_tasks_and_their_counts(self):
        state = {'agentRoster': [{'id': 'worker'}],
                 'tasks': {'task-e1': self._task(),
                           'task-i1': {'id': 'task-i1', 'title': 'internal',
                                       'status': 'open'}}}
        with unittest.mock.patch.object(serve, 'get_state_from_db',
                                        return_value=state):
            out = content.project_board({}, agent_id='worker')
            self.assertIn('task-i1', out)
            self.assertNotIn('task-e1', out)
            self.assertNotIn('Acme integration sync', out)
            cleared = content.project_board({}, agent_id='player')
            self.assertIn('task-e1', cleared)

    def test_team_status_neutralizes_scoped_titles(self):
        state = {
            'agentRoster': [{'id': 'worker'}],
            'agents': {'worker': {'task': 'task-e1'}},
            'tasks': {'task-e1': self._task(status='working')},
            'workQueue': [],
            'teams': [],
        }
        with unittest.mock.patch.object(serve, 'get_state_from_db',
                                        return_value=state), \
                unittest.mock.patch.object(serve, '_db',
                                           side_effect=OSError('no db')), \
                unittest.mock.patch.object(serve, '_load_escalations',
                                           return_value={}):
            hidden = serve._team_status_text(agent_id='worker')
            seen = serve._team_status_text(agent_id='player')
        self.assertNotIn('Acme integration sync', hidden)
        self.assertIn('not visible at your clearance', hidden)
        self.assertIn('Acme integration sync', seen)

    def test_team_status_queue_hides_scoped_items(self):
        state = {
            'agentRoster': [{'id': 'worker'}],
            'agents': {},
            'tasks': {},
            'workQueue': [{'taskType': 'meeting', 'title': 'Acme sync',
                           'instructions': 'clients/acme/…',
                           'room': 'clients-acme'}],
            'teams': [],
        }
        with unittest.mock.patch.object(serve, 'get_state_from_db',
                                        return_value=state), \
                unittest.mock.patch.object(serve, '_db',
                                           side_effect=OSError('no db')), \
                unittest.mock.patch.object(serve, '_load_escalations',
                                           return_value={}):
            hidden = serve._team_status_text(agent_id='worker')
            seen = serve._team_status_text(agent_id='player')
        self.assertNotIn('Acme sync', hidden)
        self.assertIn('QUEUE: empty', hidden)
        self.assertIn('Acme sync', seen)


class SharedBufferAndBridge(unittest.TestCase):
    """Two cross-surface rules: a client-scoped task's note never enters the
    shared findings buffer, and the /api/chat hybrid bridge finds relocated
    client memory only for a cleared caller."""

    def test_findings_buffer_skips_scoped_tasks(self):
        import agents.findings_buffer as fb
        task = {'id': 'task-e2', 'title': 'Engagement work',
                'instructions': 'work over clients/acme/brief.md'}
        with unittest.mock.patch.object(fb, 'append') as append, \
                unittest.mock.patch.object(serve, '_task_client_scope',
                                           return_value='acme'):
            sim._apply_content_result({}, task,
                                      {'note': 'client secret findings',
                                       'ok': True})
            append.assert_not_called()
        internal = {'id': 'task-i2', 'title': 'Internal',
                    'instructions': 'read findings/x.md'}
        with unittest.mock.patch.object(fb, 'append') as append, \
                unittest.mock.patch.object(serve, '_task_client_scope',
                                           return_value=None):
            sim._apply_content_result({}, internal,
                                      {'note': 'internal findings',
                                       'ok': True})
            append.assert_called_once()


if __name__ == '__main__':
    unittest.main()
