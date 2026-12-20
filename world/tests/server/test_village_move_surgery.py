"""Village-move surgery tests (serve_parts/196_village_move.py).

Covers the pure collection helpers and the parent-side endpoints
(dry-run, plan, commit, return-cards) without any real village process:
the village HTTP calls are mocked at urllib level, state comes from a
patched get_state_from_db, and the DB is a throwaway temp file."""
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock
import urllib.request

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-villagemove-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
        LIBRARY_DIR=os.path.join(_TMP, 'library'),
        COLAB_STANDBY_ENABLED=False,
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


def _roster_row(aid):
    return (aid, 1, json.dumps({'id': aid, 'name': aid}), 123.0)


def _state(team_members=('win', 'zed'), tasks=None, sprint=False):
    roster = [{'id': 'bos', 'name': 'Bos', 'isDirector': True},
              {'id': 'win', 'name': 'Win'},
              {'id': 'zed', 'name': 'Zed'}]
    state = {
        'teams': [{'id': 'teamA', 'name': 'Team A',
                   'directorId': 'bos', 'members': list(team_members)}],
        'agentRoster': roster,
        'agents': {r['id']: {} for r in roster},
        'tasks': dict(tasks or {}),
        'workQueue': [],
        'sprints': {},
    }
    if sprint:
        state['sprints'] = {'sp1': {'id': 'sp1', 'status': 'active',
                                    'teamIds': ['teamA']}}
    return state


def _seed_db(members=('win', 'zed'), deliverable_blob=None,
             backlog_blob=None, did='d1', bid='b1'):
    ph = ','.join('?' * len(members))
    with serve._db() as conn:
        conn.execute(
            'INSERT OR REPLACE INTO villages_registry (id, name, api_base,'
            ' created_at, last_heartbeat_at, last_status)'
            ' VALUES ("v1", "V1", "http://127.0.0.1:1", 1.0, 1.0, "up")')
        conn.execute('DELETE FROM completed_deliverable')
        conn.execute('DELETE FROM backlog_request')
        for t in ('roster_agent', 'live_agent'):
            for m in members:
                conn.execute(
                    f'INSERT OR REPLACE INTO {t} (id, seq, blob, updated_at)'
                    ' VALUES (?, 1, ?, 123.0)', (m, json.dumps({'id': m})))
        for m in members:
            conn.execute(
                'INSERT OR REPLACE INTO agent_keys (agent_id, secret_key,'
                ' created_at) VALUES (?, ?, ?)', (m, 'sk-' + m, 1.0))
        conn.execute(
            'INSERT OR REPLACE INTO completed_deliverable (id, seq, blob,'
            ' updated_at) VALUES (?, 1, ?, 5.0)',
            (did, deliverable_blob or json.dumps(
                {'agentId': 'win', 'kind': 'x'})))
        conn.execute(
            'INSERT OR REPLACE INTO backlog_request (id, seq, blob,'
            ' updated_at) VALUES (?, 1, ?, 5.0)',
            (bid, backlog_blob or json.dumps({'teamId': 'teamA'})))


class PureHelpers(unittest.TestCase):
    def test_active_sprint_for_team(self):
        self.assertEqual(
            serve._active_sprint_for_team(
                {'sprints': {'sp1': {'id': 'sp1', 'status': 'active',
                                     'teamIds': ['teamA']}}}, 'teamA'),
            'sp1')
        self.assertIsNone(
            serve._active_sprint_for_team(
                {'sprints': {'sp1': {'id': 'sp1', 'status': 'active',
                                     'teamIds': ['other']}}}, 'teamA'))
        self.assertIsNone(serve._active_sprint_for_team({'sprints': {}}, 'x'))
        self.assertIsNone(
            serve._active_sprint_for_team(
                {'sprints': {'sp1': 'not a dict'}}, 'teamA'))

    def test_is_director_row(self):
        rows = {'bos': {'isDirector': True}, 'win': {}}
        self.assertTrue(serve._is_director_row(rows, 'bos'))
        self.assertFalse(serve._is_director_row(rows, 'win'))
        self.assertFalse(serve._is_director_row(rows, 'ghost'))

    def test_move_token_ok(self):
        request = unittest.mock.MagicMock()
        request.headers = {}
        with unittest.mock.patch.dict(os.environ,
                                      {'THINK_TANK_PARENT_TOKEN': 'sekrit'}):
            self.assertFalse(serve._move_token_ok(request))
            request.headers = {'X-Parent-Token': 'wrong'}
            self.assertFalse(serve._move_token_ok(request))
            request.headers = {'X-Parent-Token': 'sekrit'}
            self.assertTrue(serve._move_token_ok(request))
        request.headers = {'X-Parent-Token': 'sekrit'}
        self.assertFalse(serve._move_token_ok(request))


class CollectMovePayload(unittest.TestCase):
    def test_happy_payload_shape(self):
        _seed_db()
        payload, err = serve._collect_move_payload(
            _state(tasks={'tA': {'status': 'queued', 'teamId': 'teamA'},
                          'tB': {'status': 'queued', 'teamId': None,
                                 'assignedTo': 'win'},
                          'tC': {'status': 'queued', 'teamId': 'teamZ',
                                 'assignedTo': 'win'},
                          'tD': {'status': 'done', 'teamId': 'teamA'}}),
            'teamA')
        self.assertIsNone(err)
        self.assertEqual(payload['team']['id'], 'teamA')
        self.assertEqual(payload['members'], ['win', 'zed'])
        self.assertEqual(sorted(payload['tasks']), ['tA', 'tB'])
        self.assertEqual(payload['reassignedElsewhere'], ['tC'])
        self.assertEqual([r['id'] for r in payload['rosterRows']],
                         ['win', 'zed'])
        self.assertEqual([r['agentId'] for r in payload['keyRows']],
                         ['win', 'zed'])
        self.assertEqual(len(payload['ltmRows']), 0)
        self.assertEqual([r[0] for r in payload['deliverableRows']], ['d1'])
        self.assertEqual([r[0] for r in payload['backlogRows']], ['b1'])

    def test_unknown_team(self):
        _seed_db()
        payload, err = serve._collect_move_payload(_state(), 'ghost')
        self.assertIsNone(payload)
        self.assertEqual(err, 'unknown team')

    def test_active_sprint_blocks(self):
        _seed_db()
        payload, err = serve._collect_move_payload(_state(sprint=True),
                                                   'teamA')
        self.assertIsNone(payload)
        self.assertIn('active sprint', err)

    def test_no_workers_blocks(self):
        payload, err = serve._collect_move_payload(
            _state(team_members=('bos',)), 'teamA')
        self.assertIsNone(payload)
        self.assertEqual(err, 'no workers to move')

    def test_deliverable_and_backlog_filters(self):
        # zed is a moving worker -> her deliverable IS collected.
        _seed_db(deliverable_blob=json.dumps({'agentId': 'zed'}),
                 backlog_blob=json.dumps({'teamId': 'other'}), did='d2',
                 bid='b2')
        payload, err = serve._collect_move_payload(_state(), 'teamA')
        self.assertIsNone(err)
        self.assertEqual(payload['deliverableRows'],
                         [('d2', 1, '{"agentId": "zed"}', 5.0)])
        self.assertEqual(payload['backlogRows'], [])
        # A deliverable for a NON-member stays; a backlog row for another
        # team stays.
        _seed_db(deliverable_blob=json.dumps({'agentId': 'cora'}),
                 backlog_blob=json.dumps({'teamId': 'teamZ'}), did='d3',
                 bid='b3')
        payload, err = serve._collect_move_payload(_state(), 'teamA')
        self.assertIsNone(err)
        self.assertEqual(payload['deliverableRows'], [])
        self.assertEqual(payload['backlogRows'], [])
        # An unparsable deliverable blob is skipped, not fatal.
        _seed_db(deliverable_blob='not json', did='d4', bid='b4')
        payload, err = serve._collect_move_payload(_state(), 'teamA')
        self.assertIsNone(err)
        self.assertEqual(payload['deliverableRows'], [])
        self.assertEqual(payload['backlogRows'],
                         [('b4', 1, '{"teamId": "teamA"}', 5.0)])


class ParentEndpoints(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(serve.app)
        self._patchers = [
            unittest.mock.patch.object(serve, 'verify_session',
                                       return_value=True),
        ]
        for p in self._patchers:
            p.start()
            self.addCleanup(p.stop)

    def _use_state(self, state):
        patcher = unittest.mock.patch.object(
            serve, 'get_state_from_db', return_value=state)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_dry_run_happy(self):
        _seed_db()
        self._use_state(_state())
        res = self.client.post(
            '/api/admin/move-team-to-village?dryRun=1',
            json={'teamId': 'teamA', 'villageId': 'v1'})
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertTrue(body['dryRun'])
        self.assertEqual(body['members'], ['win', 'zed'])
        self.assertEqual(body['taskCount'], 0)
        self.assertEqual(body['deliverableCount'], 1)
        self.assertEqual(body['backlogCount'], 1)

    def test_dry_run_errors(self):
        _seed_db()
        self._use_state(_state())
        res = self.client.post(
            '/api/admin/move-team-to-village?dryRun=1',
            json={'teamId': 'ghost', 'villageId': 'v1'})
        self.assertEqual(res.status_code, 409)
        res = self.client.post(
            '/api/admin/move-team-to-village?dryRun=1', json={})
        self.assertEqual(res.status_code, 400)

    def test_move_plan_happy(self):
        _seed_db()
        self._use_state(_state(tasks={'tA': {'status': 'queued',
                                             'teamId': 'teamA'}}))
        res = self.client.post('/api/admin/move-team-plan',
                               json={'teamId': 'teamA'})
        self.assertEqual(res.status_code, 200)
        plan = res.json()['plan']
        self.assertEqual(plan['members'], ['win', 'zed'])
        self.assertEqual(sorted(plan['tasks']), ['tA'])

    def test_move_commit_full_path(self):
        _seed_db()
        state = _state(tasks={'tA': {'status': 'queued', 'teamId': 'teamA',
                                     'assignedTo': 'win'},
                              'tC': {'status': 'queued', 'teamId': 'teamZ',
                                     'assignedTo': 'win'}})
        self._use_state(state)
        saved = []
        with unittest.mock.patch.object(serve, 'save_state_to_db',
                                        side_effect=lambda s:
                                        saved.append(s)):
            res = self.client.post(
                '/api/admin/move-team-commit',
                json={'villageId': 'v1', 'plan': {
                    'team': {'id': 'teamA', 'directorId': 'bos',
                             'name': 'Team A'},
                    'members': ['win', 'zed'],
                    'tasks': {'tA': state['tasks']['tA']},
                    'queue': [],
                    'reassignedElsewhere': ['tC'],
                    'deliverableRows': [('d1', 1, '{}', 5.0)],
                    'backlogRows': [('b1', 1, '{}', 5.0)],
                    'rosterRows': [], 'liveRows': [], 'keyRows': [],
                    'ltmRows': []}})
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body['ok'])
        self.assertEqual(body['tasksMoved'], 1)
        self.assertTrue(saved)
        self.assertEqual(state['teams'], [])
        self.assertNotIn('tA', state['tasks'])
        self.assertIsNone(state['tasks']['tC']['assignedTo'])
        with serve._db() as conn:
            self.assertIsNone(conn.execute(
                'SELECT id FROM completed_deliverable WHERE id = "d1"'
            ).fetchone())
            self.assertIsNone(conn.execute(
                'SELECT id FROM backlog_request WHERE id = "b1"'
            ).fetchone())
            self.assertEqual(conn.execute(
                'SELECT team_id FROM villages_teams WHERE village_id = "v1"'
            ).fetchone()[0], 'teamA')

    def test_move_commit_validation(self):
        res = self.client.post('/api/admin/move-team-commit', json={})
        self.assertEqual(res.status_code, 400)
        res = self.client.post(
            '/api/admin/move-team-commit', json={'villageId': 'v1'})
        self.assertEqual(res.status_code, 400)

    def test_return_village_cards(self):
        _seed_db()
        self._use_state(_state())
        released = {'tV': {'id': 'tV', 'status': 'queued', 'teamId': 'teamA',
                           'assignedTo': 'win'}}
        ok = unittest.mock.MagicMock()
        ok.__enter__ = lambda s: ok
        ok.__exit__ = lambda s, *a: False
        ok.read = lambda: json.dumps({'released': released}).encode()
        with unittest.mock.patch.object(
                urllib.request, 'urlopen', return_value=ok):
            res = self.client.post(
                '/api/admin/return-village-cards',
                json={'villageId': 'v1', 'taskIds': ['tV']})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()['restored'], ['tV'])

    def test_return_village_cards_unknown_village(self):
        self._use_state(_state())
        res = self.client.post(
            '/api/admin/return-village-cards',
            json={'villageId': 'ghost', 'taskIds': ['tV']})
        self.assertEqual(res.status_code, 404)

    def test_return_village_cards_village_refuses(self):
        _seed_db()
        self._use_state(_state())
        with unittest.mock.patch.object(
                urllib.request, 'urlopen',
                side_effect=OSError('down')):
            res = self.client.post(
                '/api/admin/return-village-cards',
                json={'villageId': 'v1', 'taskIds': ['tV']})
        self.assertEqual(res.status_code, 502)


class VillageSideGuards(unittest.TestCase):
    def test_move_in_requires_village_process(self):
        client = TestClient(serve.app)
        res = client.post('/api/villages-self/move-in', json={})
        self.assertEqual(res.status_code, 404)
        res = client.post('/api/villages-self/release-cards', json={})
        self.assertEqual(res.status_code, 404)

    def test_move_in_bad_token(self):
        client = TestClient(serve.app)
        with unittest.mock.patch.dict(os.environ,
                                      {'THINK_TANK_PARENT_TOKEN': 'sekrit'}), \
                unittest.mock.patch.object(serve, 'VILLAGE_MODE', True):
            res = client.post('/api/villages-self/move-in', json={},
                              headers={'X-Parent-Token': 'wrong'})
            self.assertEqual(res.status_code, 401)
            res = client.post('/api/villages-self/release-cards', json={},
                              headers={'X-Parent-Token': 'wrong'})
            self.assertEqual(res.status_code, 401)
