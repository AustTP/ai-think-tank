"""Covers the move-in body handler (village side) and the full
admin_move_team_to_village surgery (parent side) with the village HTTP
surface mocked."""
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
import serve  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-moveep-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
        COLAB_STANDBY_ENABLED=False,
    )
    _PATCHER.start()
    serve.init_db()
    with serve._db() as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS villages_teams ('
                     ' village_id TEXT NOT NULL, team_id TEXT NOT NULL,'
                     ' director_id TEXT, updated_at REAL,'
                     ' PRIMARY KEY (village_id, team_id))')


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


def _seed_team_state():
    return {
        'teams': [{'id': 'team-x', 'name': 'X', 'directorId': 'theo',
                   'members': ['julian']}],
        'tasks': {
            't1': {'id': 't1', 'teamId': 'team-x', 'status': 'queued',
                   'assignedTo': 'julian'},
            't2': {'id': 't2', 'teamId': 'team-x', 'status': 'working',
                   'assignedTo': None},
        },
        'workQueue': [{'taskId': 't3', 'teamId': 'team-x'}],
        'agentRoster': [{'id': 'julian', 'name': 'Julian',
                         'role': 'worker'}],
        # team['members'] drives the payload; the roster drives the
        # director detection.
        'agents': {'theo': {'mailbox': []}},
    }


def _seed_db_rows():
    now = 1234.0
    with serve._db() as conn:
        conn.execute(
            'INSERT OR REPLACE INTO roster_agent (id, seq, blob,'
            ' updated_at) VALUES (?, 1, ?, ?)',
            ('julian', json.dumps({'name': 'Julian'}), now))
        conn.execute(
            'INSERT OR REPLACE INTO live_agent (id, seq, blob,'
            ' updated_at) VALUES (?, 1, ?, ?)',
            ('julian', json.dumps({'inRoom': 'hub'}), now))
        conn.execute(
            'INSERT OR REPLACE INTO agent_keys (agent_id, secret_key,'
            ' created_at) VALUES (?, ?, ?)',
            ('julian', 'k-julian', now))
        conn.execute(
            'INSERT OR REPLACE INTO completed_deliverable (id, seq, blob,'
            ' updated_at) VALUES (?, 1, ?, ?)',
            # deliverables ride the moving WORKER (agentId), not the team
            ('d1', json.dumps({'teamId': 'team-x', 'agentId': 'julian'}), now))
        conn.execute(
            'INSERT OR REPLACE INTO backlog_request (id, seq, blob,'
            ' updated_at) VALUES (?, 1, ?, ?)',
            ('b1', json.dumps({'teamId': 'team-x'}), now))
        conn.execute(
            'INSERT OR REPLACE INTO task_archive (id, blob, updated_at)'
            ' VALUES (?, ?, ?)',
            ('t1', json.dumps({'id': 't1', 'teamId': 'team-x'}), now))


class MoveInBody(unittest.TestCase):
    def _client(self, token='tok'):
        client = TestClient(serve.app)
        self._vm = unittest.mock.patch.object(serve, 'VILLAGE_MODE', True)
        self._vm.start()
        self.addCleanup(self._vm.stop)
        return client, {'X-Parent-Token': token}

    def setUp(self):
        unittest.mock.patch.dict(os.environ,
                                 {'THINK_TANK_PARENT_TOKEN': 'tok'}).start()

    def test_missing_team_row_400(self):
        client, hdrs = self._client()
        res = client.post('/api/villages-self/move-in',
                          headers=hdrs, json={'rosterRows': []})
        self.assertEqual(res.status_code, 400)

    def test_duplicate_team_409(self):
        client, hdrs = self._client()
        state = _seed_team_state()
        with unittest.mock.patch.object(serve, '_state_begin',
                                        return_value=state), \
                unittest.mock.patch.object(serve, '_state_abort'):
            res = client.post('/api/villages-self/move-in', headers=hdrs,
                              json={'team': {'id': 'team-x'}})
        self.assertEqual(res.status_code, 409)

    def test_happy_move_in_writes_rows_and_state(self):
        client, hdrs = self._client()
        state = _seed_team_state()
        state['teams'] = []          # no duplicate
        state['tasks'] = {}
        saved = []
        payload = {
            'team': {'id': 'team-y', 'name': 'Y', 'directorId': 'theo'},
            'members': ['julian'],
            'tasks': {'t9': {'id': 't9', 'status': 'queued'}},
            'queue': [{'taskId': 't10'}],
            'rosterRows': [{'id': 'julian', 'seq': 1, 'blob': '{}',
                            'updatedAt': 1.0}],
            'liveRows': [{'id': 'julian', 'seq': 1, 'blob': '{}',
                          'updatedAt': 1.0}],
            'keyRows': [{'agentId': 'julian', 'secretKey': 'k',
                         'createdAt': 1.0}],
            'deliverableRows': [['d9', 1, '{}', 1.0]],
            'backlogRows': [['b9', 1, '{}', 1.0]],
        }
        with unittest.mock.patch.object(serve, '_state_begin',
                                        return_value=state), \
                unittest.mock.patch.object(serve, '_state_abort'), \
                unittest.mock.patch.object(
                    serve, 'save_state_to_db',
                    side_effect=lambda s: saved.append(s)):
            res = client.post('/api/villages-self/move-in', headers=hdrs,
                              json=payload)
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body['team'], 'team-y')
        self.assertEqual(body['tasks'], 1)
        self.assertIn('t9', state['tasks'])
        self.assertEqual(len(saved), 1)
        with serve._db() as conn:
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM roster_agent WHERE id = 'julian'").fetchone())
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM completed_deliverable WHERE id = 'd9'"
            ).fetchone())
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM backlog_request WHERE id = 'b9'").fetchone())


class AdminMoveFull(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(serve.app)
        self.sess = unittest.mock.patch.object(serve, 'verify_session',
                                               return_value=True)
        self.sess.start()
        self.addCleanup(self.sess.stop)
        with serve._db() as conn:
            conn.execute(
                'CREATE TABLE IF NOT EXISTS villages_teams ('
                ' village_id TEXT NOT NULL, team_id TEXT NOT NULL,'
                ' director_id TEXT, updated_at REAL,'
                ' PRIMARY KEY (village_id, team_id))')
            conn.execute('DELETE FROM villages_registry')
            conn.execute('DELETE FROM villages_teams')
            for t in ('roster_agent', 'live_agent', 'agent_keys',
                      'completed_deliverable', 'backlog_request',
                      'task_archive'):
                conn.execute(f'DELETE FROM {t}')
        _seed_db_rows()
        unittest.mock.patch.dict(os.environ,
                                 {'THINK_TANK_PARENT_TOKEN': 'tok'}).start()
        self.addCleanup(unittest.mock.patch.stopall)

    def _state(self):
        return _seed_team_state()

    def test_unknown_village_404(self):
        res = self.client.post('/api/admin/move-team-to-village',
                               json={'teamId': 'team-x',
                                     'villageId': 'ghost'})
        self.assertEqual(res.status_code, 404)

    def test_payload_error_409(self):
        with serve._db() as conn:
            conn.execute(
                'INSERT INTO villages_registry (id, name, api_base,'
                ' created_at) VALUES (?, ?, ?, ?)',
                ('v1', 'v1', 'http://v1:9000', 1.0))
        # team with no members -> no workers -> refuse
        state = _seed_team_state()
        state['teams'][0]['members'] = []
        with unittest.mock.patch.object(serve, '_state_begin',
                                        return_value=state), \
                unittest.mock.patch.object(serve, '_state_abort'):
            res = self.client.post('/api/admin/move-team-to-village',
                                   json={'teamId': 'team-x',
                                         'villageId': 'v1'})
        self.assertEqual(res.status_code, 409)

    def test_village_refusal_aborts_before_local_changes(self):
        with serve._db() as conn:
            conn.execute(
                'INSERT INTO villages_registry (id, name, api_base,'
                ' created_at) VALUES (?, ?, ?, ?)',
                ('v1', 'v1', 'http://v1:9000', 1.0))
        state = _seed_team_state()

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({'error': 'team id already exists'}
                                  ).encode()
        with unittest.mock.patch.object(serve, '_state_begin',
                                        return_value=state), \
                unittest.mock.patch.object(serve, '_state_abort'), \
                unittest.mock.patch.object(
                    urllib.request, 'urlopen',
                    side_effect=RuntimeError('HTTP 409')):
            res = self.client.post('/api/admin/move-team-to-village',
                                   json={'teamId': 'team-x',
                                         'villageId': 'v1'})
        self.assertEqual(res.status_code, 502)
        # nothing removed locally
        with serve._db() as conn:
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM roster_agent WHERE id = 'julian'"
            ).fetchone())
        self.assertEqual(len(state['teams']), 1)

    def test_happy_move_removes_local_footprint(self):
        with serve._db() as conn:
            conn.execute(
                'INSERT OR REPLACE INTO villages_registry (id, name,'
                ' api_base, created_at) VALUES (?, ?, ?, ?)',
                ('v1', 'v1', 'http://v1:9000', 1.0))
        state = _seed_team_state()
        saved = []

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({'ok': True}).encode()

        import sim
        with unittest.mock.patch.object(serve, '_state_begin',
                                        return_value=state), \
                unittest.mock.patch.object(serve, '_state_abort'), \
                unittest.mock.patch.object(
                    serve, 'save_state_to_db',
                    side_effect=lambda s: saved.append(s)), \
                unittest.mock.patch.object(urllib.request, 'urlopen',
                                           return_value=Resp()), \
                unittest.mock.patch.object(
                    sim, '_log_governance'):
            res = self.client.post('/api/admin/move-team-to-village',
                                   json={'teamId': 'team-x',
                                         'villageId': 'v1'})
        body = res.json()
        self.assertTrue(body['ok'], res.text)
        self.assertEqual(body['tasksMoved'], 2)
        self.assertEqual(body['villageReport'], {'ok': True})
        with serve._db() as conn:
            for table, col in (('roster_agent', 'id'),
                               ('live_agent', 'id'),
                               ('agent_keys', 'agent_id')):
                self.assertIsNone(conn.execute(
                    f'SELECT 1 FROM {table} WHERE {col} = ?',
                    ('julian',)).fetchone())
            self.assertIsNone(conn.execute(
                "SELECT 1 FROM completed_deliverable WHERE id = 'd1'"
            ).fetchone())
            link = conn.execute(
                "SELECT director_id FROM villages_teams WHERE"
                " village_id = 'v1' AND team_id = 'team-x'").fetchone()
        self.assertEqual(link[0], 'theo')
        self.assertEqual(state['teams'], [])
        self.assertNotIn('t1', state['tasks'])
        self.assertNotIn('t2', state['tasks'])
        self.assertEqual(state['workQueue'], [])
        self.assertGreaterEqual(len(saved), 2)
        director = state['agents']['theo']
        self.assertTrue(any(m['kind'] == 'team_moved'
                            for m in director['mailbox']))


class ReleaseCards(unittest.TestCase):
    def test_release_requires_village_process(self):
        client = TestClient(serve.app)
        res = client.post('/api/villages-self/release-cards', json={})
        self.assertEqual(res.status_code, 404)
