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
import sqlite3
import sys
import tempfile
import time
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402
import content  # noqa: E402
import sim  # noqa: E402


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


if __name__ == '__main__':
    unittest.main()
