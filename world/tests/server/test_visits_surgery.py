"""Visit/return surgery tests for serve_parts/197_visits.py: token gate,
registry transport lookups, port plumbing, open-task guard, and the
full visit/return choreography with the village DB and process control
mocked out."""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-visits-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
        COLAB_STANDBY_ENABLED=False,
    )
    _PATCHER.start()
    serve.init_db()
    serve._ensure_registry_columns()
    serve._ensure_visits_table()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


def _register_village(village_id='v1', label='tank.v1', dsn='pg://v1/db',
                      api_base='http://100.64.0.9:8937'):
    with serve._db() as conn:
        conn.execute(
            'INSERT OR REPLACE INTO villages_registry (id, name, api_base,'
            ' created_at, last_heartbeat_at, last_status, launchd_label,'
            ' db_url) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            (village_id, village_id, api_base, time.time(), time.time(),
             'up', label, dsn))


def _seed_agent(agent_id='theo', roster_blob=None, live_blob=None):
    with serve._db() as conn:
        conn.execute(
            'INSERT OR REPLACE INTO roster_agent (id, seq, blob,'
            ' updated_at) VALUES (?, 1, ?, 1.0)',
            (agent_id, json.dumps(roster_blob or {'name': 'Theo'})))
        conn.execute(
            'INSERT OR REPLACE INTO live_agent (id, seq, blob,'
            ' updated_at) VALUES (?, 1, ?, 1.0)',
            (agent_id, json.dumps(live_blob or {'inRoom': 'hub',
                                                'mailbox': []})))
        conn.execute(
            'INSERT OR REPLACE INTO agent_keys (agent_id, secret_key,'
            ' created_at) VALUES (?, ?, 1.0)',
            (agent_id, 'secret-' + agent_id))


def _state_with_roster(agent_id='theo', tasks=None):
    return {
        'agentRoster': [{'id': agent_id, 'name': 'Theo'}],
        'agents': {agent_id: {'inRoom': 'hub', 'mailbox': []},
                   'theo': {'mailbox': []}},
        'tasks': tasks or {},
    }


class TokenGate(unittest.TestCase):
    def _req(self, header=None):
        req = unittest.mock.MagicMock()
        req.headers = {'X-Parent-Token': header} if header else {}
        return req

    def test_configured_token_matches(self):
        with unittest.mock.patch.dict(os.environ,
                                      {'THINK_TANK_PARENT_TOKEN':
                                       'tok'}), \
                unittest.mock.patch.object(
                    serve, '_load_env', return_value={}):
            self.assertTrue(serve._visit_token_ok(self._req('tok')))
            self.assertFalse(serve._visit_token_ok(self._req('no')))

    def test_env_missing_uses_env_file(self):
        env = {'THINK_TANK_PARENT_TOKEN': os.environ.pop(
            'THINK_TANK_PARENT_TOKEN', None)}
        try:
            os.environ['THINK_TANK_PARENT_TOKEN'] = ''
            with unittest.mock.patch.object(
                    serve, '_load_env',
                    return_value={'THINK_TANK_PARENT_TOKEN': 'file-tok'}):
                self.assertTrue(serve._visit_token_ok(self._req('file-tok')))
        finally:
            if env['THINK_TANK_PARENT_TOKEN'] is not None:
                os.environ['THINK_TANK_PARENT_TOKEN'] = \
                    env['THINK_TANK_PARENT_TOKEN']
            else:
                os.environ.pop('THINK_TANK_PARENT_TOKEN', None)

    def test_unconfigured_refuses(self):
        with unittest.mock.patch.dict(os.environ,
                                      {'THINK_TANK_PARENT_TOKEN': ''}), \
                unittest.mock.patch.object(serve, '_load_env',
                                           return_value={}):
            self.assertFalse(serve._visit_token_ok(self._req(None)))
            self.assertFalse(serve._visit_token_ok(self._req('')))


class RegistryHelpers(unittest.TestCase):
    def setUp(self):
        with serve._db() as conn:
            conn.execute('DELETE FROM villages_registry')
            conn.execute('DELETE FROM villages_visits')

    def test_transport_maps_label_dsn_host(self):
        _register_village(api_base='http://100.64.0.9:8937')
        out = serve._village_transport('v1')
        self.assertEqual(out, ('tank.v1', 'pg://v1/db', '100.64.0.9'))

    def test_transport_unknown_or_legacy_village(self):
        self.assertIsNone(serve._village_transport('ghost'))
        with serve._db() as conn:
            conn.execute(
                'INSERT INTO villages_registry (id, name, api_base,'
                ' created_at) VALUES (?, ?, ?, ?)',
                ('old', 'old', 'http://x:1', time.time()))
        self.assertIsNone(serve._village_transport('old'))

    def test_registry_columns_are_idempotent(self):
        serve._ensure_registry_columns()
        serve._ensure_registry_columns()
        with serve._db() as conn:
            cols = {r[1] for r in conn.execute(
                'PRAGMA table_info(villages_registry)').fetchall()}
        self.assertIn('launchd_label', cols)
        self.assertIn('db_url', cols)
        self.assertIn('db_url', cols)

    def test_visits_table_is_idempotent(self):
        serve._ensure_visits_table()
        serve._ensure_visits_table()
        with serve._db() as conn:
            cols = {r[1] for r in conn.execute(
                'PRAGMA table_info(villages_visits)').fetchall()}
        self.assertIn('returned_at', cols)


class PortPlumbing(unittest.TestCase):
    def test_linux_unit_execstart(self):
        unit_dir = tempfile.mkdtemp(prefix='tt-units-')
        self.addCleanup(shutil.rmtree, unit_dir, ignore_errors=True)
        with open(os.path.join(unit_dir, 'tank.v1.service'), 'w') as fh:
            fh.write('[Service]\n'
                     'ExecStart=/usr/bin/python3 /srv/serve.py 8937\n')
        with unittest.mock.patch.object(serve, '_VISITS_USER_UNIT_DIR',
                                        unit_dir), \
                unittest.mock.patch.object(serve, '_VISITS_IS_MAC', False):
            self.assertEqual(serve._village_port('tank.v1'), 8937)

    def test_missing_unit_is_none(self):
        unit_dir = tempfile.mkdtemp(prefix='tt-units-')
        self.addCleanup(shutil.rmtree, unit_dir, ignore_errors=True)
        with unittest.mock.patch.object(serve, '_VISITS_USER_UNIT_DIR',
                                        unit_dir), \
                unittest.mock.patch.object(serve, '_VISITS_IS_MAC', False):
            self.assertIsNone(serve._village_port('ghost'))

    def test_bootout_bootstrap_systemctl(self):
        calls = []
        real_run = subprocess.run

        def fake_run(args, **k):
            calls.append(args)
            return real_run(['true'], capture_output=True)
        with unittest.mock.patch.object(serve, '_VISITS_IS_MAC', False), \
                unittest.mock.patch.object(subprocess, 'run',
                                           side_effect=fake_run):
            serve._bootout('tank.v1')
            serve._bootstrap('tank.v1')
        self.assertIn('stop', calls[0])
        self.assertEqual(calls[0][-1], 'tank.v1.service')
        self.assertIn('start', calls[1])

    def test_wait_port_open_and_closed(self):
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        self.addCleanup(listener.close)
        host, port = listener.getsockname()
        self.assertTrue(serve._wait_port(host, port, True, 3))
        listener.close()
        # Closed port with want_open=False flips true immediately.
        self.assertTrue(serve._wait_port(host, port, False, 1))
        self.assertFalse(serve._wait_port(host, port, True, 1))


class OpenTaskGuard(unittest.TestCase):
    def test_open_task_blocks(self):
        state = _state_with_roster(tasks={'t1': {
            'id': 't1', 'assignedTo': 'theo', 'status': 'working'}})
        with serve._db() as conn:
            conn.execute('DELETE FROM task_archive WHERE id = ?', ('t1',))
        self.assertTrue(serve._has_open_task(state, 'theo'))

    def test_terminal_statuses_do_not_block(self):
        state = _state_with_roster(tasks={
            't1': {'id': 't1', 'assignedTo': 'theo', 'status': 'done'},
            't2': {'id': 't2', 'assignedTo': 'theo', 'status': 'failed'}})
        self.assertFalse(serve._has_open_task(state, 'theo'))

    def test_archived_task_does_not_block(self):
        with serve._db() as conn:
            conn.execute(
                'INSERT OR REPLACE INTO task_archive (id, blob, updated_at)'
                ' VALUES (?, ?, ?)',
                ('t1', json.dumps({'id': 't1'}), 1.0))
        state = _state_with_roster(tasks={'t1': {
            'id': 't1', 'assignedTo': 'theo', 'status': 'working'}})
        self.assertFalse(serve._has_open_task(state, 'theo'))

    def test_other_agents_tasks_ignored(self):
        state = _state_with_roster(tasks={'t1': {
            'id': 't1', 'assignedTo': 'ruth', 'status': 'working'}})
        self.assertFalse(serve._has_open_task(state, 'theo'))


class PerformVisit(unittest.TestCase):
    def setUp(self):
        with serve._db() as conn:
            conn.execute('DELETE FROM villages_registry')
            conn.execute('DELETE FROM villages_visits')
            conn.execute('DELETE FROM roster_agent')
            conn.execute('DELETE FROM live_agent')
            conn.execute('DELETE FROM agent_keys')
        _register_village()
        _seed_agent('theo')
        self.state = _state_with_roster('theo')

    def _visit(self, agent='theo', village='v1', **over):
        args = dict(state=self.state, agent_id=agent, village_id=village,
                    hours=2, reason='swap notes', actor='admin')
        args.update(over)
        with unittest.mock.patch.object(serve, '_village_port',
                                        return_value=None), \
                unittest.mock.patch.object(serve, '_bootout'), \
                unittest.mock.patch.object(serve, '_bootstrap'), \
                unittest.mock.patch.object(serve, '_village_insert_agent'), \
                unittest.mock.patch.object(serve, 'save_state_to_db'):
            return serve._perform_visit(**args)

    def test_happy_visit_moves_agent_out(self):
        out = self._visit()
        self.assertTrue(out.get('ok'), out)
        self.assertEqual(out['village'], 'v1')
        with serve._db() as conn:
            self.assertIsNone(conn.execute(
                'SELECT 1 FROM roster_agent WHERE id = ?',
                ('theo',)).fetchone())
            visit = conn.execute(
                'SELECT to_village, returned_at FROM villages_visits'
                ' WHERE agent_id = ?', ('theo',)).fetchone()
        self.assertEqual(visit[0], 'v1')
        self.assertIsNone(visit[1])
        self.assertNotIn('theo', self.state.get('agents') or {})

    def test_unknown_village_refused(self):
        res = self._visit(village='ghost')
        self.assertEqual(res.status_code, 409)

    def test_unknown_agent_refused(self):
        res = self._visit(agent='ghost')
        self.assertEqual(res.status_code, 404)

    def test_open_task_refused(self):
        self.state['tasks'] = {'t1': {'id': 't1',
                                      'assignedTo': 'theo',
                                      'status': 'working'}}
        res = self._visit()
        self.assertEqual(res.status_code, 409)

    def test_no_footprint_refused(self):
        with serve._db() as conn:
            conn.execute('DELETE FROM live_agent WHERE id = ?', ('theo',))
        res = self._visit()
        self.assertEqual(res.status_code, 409)

    def test_insert_failure_restores_village_and_reports(self):
        with unittest.mock.patch.object(serve, '_village_port',
                                        return_value=None), \
                unittest.mock.patch.object(serve, '_bootout'), \
                unittest.mock.patch.object(serve, '_bootstrap') as boot, \
                unittest.mock.patch.object(
                    serve, '_village_insert_agent',
                    side_effect=RuntimeError('dead dsn')):
            res = serve._perform_visit(state=self.state, agent_id='theo',
                                       village_id='v1', hours=2,
                                       reason='r', actor='admin')
        self.assertEqual(res.status_code, 502)
        self.assertIn('dead dsn', res.body.decode())
        self.assertEqual(boot.call_count, 1)


class PerformReturn(unittest.TestCase):
    def setUp(self):
        with serve._db() as conn:
            conn.execute('DELETE FROM villages_registry')
            conn.execute('DELETE FROM villages_visits')
            conn.execute('DELETE FROM roster_agent')
            conn.execute('DELETE FROM live_agent')
            conn.execute('DELETE FROM agent_keys')
        _register_village()
        now = time.time()
        with serve._db() as conn:
            conn.execute(
                'INSERT INTO villages_visits (agent_id, from_village,'
                ' to_village, started_at, return_at, returned_at, reason)'
                ' VALUES (?, ?, ?, ?, ?, NULL, ?)',
                ('theo', 'main', 'v1', now, now - 10, 'done the visit'))

    def test_return_brings_agent_home(self):
        rows = {'roster': (1, json.dumps({'name': 'Theo'}), 1.0),
                'live': (1, json.dumps({'inRoom': 'v-hub',
                                        'mailbox': []}), 2.0),
                'keys': [('secret-theo', 1.0)],
                'ltm': []}
        saved = []
        with unittest.mock.patch.object(serve, '_village_port',
                                        return_value=None), \
                unittest.mock.patch.object(serve, '_bootout'), \
                unittest.mock.patch.object(serve, '_bootstrap'), \
                unittest.mock.patch.object(serve, '_village_extract_agent',
                                           return_value=rows), \
                unittest.mock.patch.object(serve, '_village_remove_agent'), \
                unittest.mock.patch.object(
                    serve, '_state_begin',
                    return_value={'agents': {'theo': {},
                                             'theo2': {'mailbox': []}}}), \
                unittest.mock.patch.object(serve, '_state_abort'), \
                unittest.mock.patch.object(
                    serve, 'save_state_to_db',
                    side_effect=lambda s: saved.append(s)):
            out = serve._perform_return('theo', 'operator')
        self.assertTrue(out.get('ok'), out)
        self.assertEqual(out['home'], 'main')
        with serve._db() as conn:
            visit = conn.execute(
                'SELECT returned_at FROM villages_visits'
                ' WHERE agent_id = ?', ('theo',)).fetchone()
            self.assertIsNotNone(visit[0])
        self.assertEqual(len(saved), 1)

    def test_no_open_visit_refused(self):
        res = serve._perform_return('ghost', 'operator')
        self.assertEqual(res.status_code, 409)

    def test_not_due_refused_and_forced_passes(self):
        with serve._db() as conn:
            conn.execute('UPDATE villages_visits SET return_at = ?'
                         " WHERE agent_id = 'theo'",
                         (time.time() + 36000,))
        res = serve._perform_return('theo', 'operator')
        self.assertEqual(res.status_code, 409)
        rows = {'roster': (1, json.dumps({'name': 'Theo'}), 1.0),
                'live': (1, json.dumps({'mailbox': []}), 1.0),
                'keys': [], 'ltm': []}
        with unittest.mock.patch.object(serve, '_village_port',
                                        return_value=None), \
                unittest.mock.patch.object(serve, '_bootout'), \
                unittest.mock.patch.object(serve, '_bootstrap'), \
                unittest.mock.patch.object(serve, '_village_extract_agent',
                                           return_value=rows), \
                unittest.mock.patch.object(serve, '_village_remove_agent'), \
                unittest.mock.patch.object(
                    serve, '_state_begin',
                    return_value={'agents': {}}), \
                unittest.mock.patch.object(serve, '_state_abort'), \
                unittest.mock.patch.object(serve, 'save_state_to_db'):
            out = serve._perform_return('theo', 'operator', forced=True)
        self.assertTrue(out.get('ok'), out)

    def test_not_in_village_db_refused(self):
        with unittest.mock.patch.object(
                serve, '_village_extract_agent',
                return_value={'roster': None, 'live': None, 'keys': [],
                              'ltm': []}):
            res = serve._perform_return('theo', 'operator')
        self.assertEqual(res.status_code, 404)


class Endpoints(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(serve.app)

    def test_return_visitor_requires_token(self):
        res = self.client.post('/api/villages/v1/return-visitor',
                               json={'agentId': 'theo'})
        self.assertEqual(res.status_code, 401)
        with unittest.mock.patch.dict(os.environ,
                                      {'THINK_TANK_PARENT_TOKEN':
                                       'tok'}), \
                unittest.mock.patch.object(
                    serve, '_load_env', return_value={}):
            res = self.client.post(
                '/api/villages/v1/return-visitor',
                json={'agentId': 'theo'},
                headers={'X-Parent-Token': 'tok'})
            self.assertEqual(res.status_code, 409)   # no open visit

    def test_send_visitor_requires_auth(self):
        with unittest.mock.patch.object(serve, 'verify_session',
                                        return_value=False), \
                unittest.mock.patch.object(
                    serve, '_is_tank_admin', return_value=None), \
                unittest.mock.patch.object(serve, '_visit_token_ok',
                                           return_value=False):
            res = self.client.post('/api/admin/send-visitor',
                                   json={'agentId': 'theo',
                                         'villageId': 'v1'})
        self.assertEqual(res.status_code, 401)

    def test_send_visitor_validations(self):
        with unittest.mock.patch.object(serve, 'verify_session',
                                        return_value=True):
            res = self.client.post('/api/admin/send-visitor',
                                   json={})
            self.assertEqual(res.status_code, 400)
            state = _state_with_roster('theo')
            with unittest.mock.patch.object(
                    serve, '_state_begin', return_value=state), \
                    unittest.mock.patch.object(serve, '_state_abort'), \
                    unittest.mock.patch.object(
                        serve, '_perform_visit',
                        return_value={'ok': True}) as pv:
                res = self.client.post(
                    '/api/admin/send-visitor',
                    json={'agentId': 'theo', 'villageId': 'v1',
                          'hours': 999, 'reason': 'r'})
        self.assertTrue(res.json().get('ok'))
        # hours clamped to 14 days (passed positionally)
        self.assertEqual(pv.call_args[0][3], 24 * 14.0)

    def test_send_visitor_state_unavailable(self):
        with unittest.mock.patch.object(serve, 'verify_session',
                                        return_value=True), \
                unittest.mock.patch.object(serve, '_state_begin',
                                           return_value=None):
            res = self.client.post('/api/admin/send-visitor',
                                   json={'agentId': 'a',
                                         'villageId': 'v1'})
        self.assertEqual(res.status_code, 503)

    def test_village_self_return_me_is_parent_only(self):
        res = self.client.post('/api/villages-self/return-me')
        self.assertEqual(res.status_code, 404)

    def test_village_self_return_me_happy(self):
        _seed_agent('theo', live_blob={'_visitReturnAt': 1})
        with unittest.mock.patch.object(serve, 'VILLAGE_MODE', True), \
                unittest.mock.patch.object(serve, '_agent_id_for_key',
                                           return_value='theo'), \
                unittest.mock.patch('threading.Thread') as th:
            res = self.client.post('/api/villages-self/return-me',
                                   headers={'X-Agent-Key': 'k'})
        self.assertTrue(res.json().get('ok'))
        self.assertEqual(res.json()['agent'], 'theo')
        th.assert_called_once()
        self.assertEqual(th.call_args.kwargs.get('target').__name__,
                         '_fire')


class RelativeImports(unittest.TestCase):
    def test_transport_uses_urlparse_host_of_api_base(self):
        _register_village(api_base='http://10.0.0.5:9001/')
        out = serve._village_transport('v1')
        self.assertEqual(out[2], '10.0.0.5')
