"""Village provisioning control plane (80k redesign S1, serve part 202).

One authenticated call takes a village from nothing to alive-in-registry:
DB (role + database + schema), env file (0600 -- the container boots with
--env-file; a seedless env file was the 2026-12-24 pilotdemo drill's bug),
container launch via the parent's docker socket, registry row, optional
pilot customer, liveness wait. Refusals are 409 on every pre-existing
artifact; the confirmation gate (428) covers the whole provision when
REQUIRE_CONFIRMATION_FOR_EXECUTION holds.
"""
import asyncio
import json
import os
import stat
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402

_REGISTRY_COLS = ('id TEXT PRIMARY KEY, name TEXT, api_base TEXT,'
                  ' created_at REAL, last_heartbeat_at REAL,'
                  ' last_status TEXT, launchd_label TEXT, db_url TEXT,'
                  ' disabled TEXT')

_STATE = {'agentRoster': [], 'agents': {}}


def _state(*args, **kwargs):
    return json.loads(json.dumps(_STATE))


class _FakeRequest:
    def __init__(self, body=None, host='100.88.51.79:8936'):
        self._body = body or {}
        self.cookies = {}
        self.headers = {'host': host} if host else {}

    async def json(self):
        return self._body


class _ProvisionHarness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env_dir = tempfile.mkdtemp(dir=self.tmp.name)
        db_file = os.path.join(self.tmp.name, 'provision.db')
        conn = sqlite3.connect(db_file)
        conn.execute(f'CREATE TABLE IF NOT EXISTS villages_registry'
                     f' ({_REGISTRY_COLS})')
        conn.commit()
        self.conn = conn
        self.addCleanup(conn.close)
        self.launched_argv = []

        def fake_launch(vid, port, env_path, image, bind_host,
                        docker_endpoint=None, repo_root=None):
            name = f'ai-village-{vid}'
            self.launched_argv.append([
                'docker', 'run', '-d', '--name', name,
                '--network', 'host', '--restart', 'unless-stopped',
                '--user', '1001:1001', '--init', '--memory', '6g',
                '--env-file', env_path,
                '-v', mock.ANY, '-v', mock.ANY,
                image, 'python3', 'serve.py', str(port),
                mock.ANY, '--max-idle-minutes=0'])
            return name, self.launched_argv[-1]

        self.saved_env = {k: os.environ.get(k) for k in
                          ('THINK_TANK_DB_URL', 'THINK_TANK_PARENT_URL',
                           'THINK_TANK_PARENT_TOKEN')}
        os.environ['THINK_TANK_DB_URL'] = (
            'postgresql://avnadmin:pw@127.0.0.1:5433/think_tank')
        os.environ['THINK_TANK_PARENT_URL'] = 'http://100.88.51.79:8936'
        os.environ['THINK_TANK_PARENT_TOKEN'] = 'tok-123'
        for patch in [
                mock.patch.object(serve, 'DB_PATH', db_file),
                mock.patch.object(serve, 'verify_session', create=True,
                                  return_value=True),
                mock.patch.object(serve, 'log_action', create=True),
                mock.patch.object(serve, '_load_env', create=True,
                                  return_value={}),
                mock.patch.object(serve, '_state_begin',
                                  return_value=_state()),
                mock.patch.object(serve, 'save_state_to_db', create=True),
                mock.patch.object(serve, 'pilot_customer_cache_invalidate',
                                  create=True),
                mock.patch.object(serve, '_ENV_DIR', self.env_dir),
                mock.patch.object(serve, '_create_village_database',
                                  create=True,
                                  return_value=(
                                      'postgresql://vtest:pw@127.0.0.1:5433/'
                                      'think_tank_vtest', None)),
                mock.patch.object(serve, '_init_village_schema',
                                  create=True),
                mock.patch.object(serve, '_launch_village_container',
                                  create=True,
                                  side_effect=fake_launch),
                mock.patch.object(serve, '_container_exists',
                                  create=True, return_value=False),
                mock.patch.object(serve, '_port_free', create=True,
                                  return_value=True),
                mock.patch.object(serve, '_wait_for_first_heartbeat',
                                  create=True, return_value=True),
                mock.patch.object(serve, '_trigger_roster_seed',
                                  create=True, return_value=None),
        ]:
            patch.start()
            self.addCleanup(patch.stop)
        serve._ensure_village_registry_table()

    def tearDown(self):
        for key, val in self.saved_env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val

    def _provision(self, body, host='100.88.51.79:8936'):
        return asyncio.run(
            serve.ops_village_provision(_FakeRequest(body, host)))


    def _registry_rows(self):
        self.conn.commit()
        return {r[0]: r for r in self.conn.execute(
            'SELECT id, api_base FROM villages_registry').fetchall()}

class ProvisionTests(_ProvisionHarness):
    def test_requires_session(self):
        with mock.patch.object(serve, 'verify_session', create=True,
                               return_value=False):
            resp = self._provision({'id': 'vtest'})
        self.assertEqual(resp.status_code, 401)

    def test_rejects_bad_id(self):
        for bad in ('Bad_ID', '', '9x', 'a' * 40):
            resp = self._provision({'id': bad})
            self.assertEqual(resp.status_code, 400, bad)

    def test_refuses_existing_registry_row(self):
        self.conn.execute(
            'INSERT INTO villages_registry (id, name, api_base, created_at)'
            " VALUES ('vtest', 'vtest', 'http://x', 1)")
        self.conn.commit()
        resp = self._provision({'id': 'vtest'})
        self.assertEqual(resp.status_code, 409)

    def test_refuses_existing_env_file(self):
        open(os.path.join(self.env_dir, '.env.village-vtest'), 'w').close()
        resp = self._provision({'id': 'vtest'})
        self.assertEqual(resp.status_code, 409)

    def test_refuses_existing_container(self):
        with mock.patch.object(serve, '_container_exists', create=True,
                               return_value=True):
            resp = self._provision({'id': 'vtest'})
        self.assertEqual(resp.status_code, 409)

    def test_happy_path_provisions_every_step(self):
        resp = self._provision({'id': 'vtest', 'name': 'V Test',
                                'seedRoster': 'pd1|Pia|#7c4dff|Director',
                                'customerName': 'Test LLP',
                                'budgetMonthUsd': 25,
                                'waitSeconds': 0})
        self.assertEqual(resp.status_code, 200, resp.body)
        body = json.loads(resp.body)
        self.assertTrue(body['ok'])
        self.assertEqual(body['port'], 8938)
        steps = body['steps']
        self.assertIn('schema initialized', steps['db'])
        env_path = steps['env']
        self.assertTrue(env_path.startswith(self.env_dir))
        mode = stat.S_IMODE(os.stat(env_path).st_mode)
        self.assertEqual(mode, 0o600)
        contents = open(env_path).read()
        self.assertIn('THINK_TANK_DB_URL=postgresql://vtest:pw@'
                      '127.0.0.1:5433/think_tank_vtest', contents)
        self.assertIn('THINK_TANK_VILLAGE=vtest', contents)
        self.assertIn('THINK_TANK_PARENT_URL=http://100.88.51.79:8936',
                      contents)
        self.assertIn('THINK_TANK_PARENT_TOKEN=tok-123', contents)
        self.assertIn('THINK_TANK_PG_POOL_MAX=10', contents)
        self.assertIn('THINK_TANK_SEED_ROSTER=pd1|Pia|#7c4dff|Director',
                      contents)
        self.assertEqual(steps['container'], 'ai-village-vtest')
        argv = self.launched_argv[0]
        self.assertIn('--env-file', argv)
        self.assertEqual(argv[argv.index('--env-file') + 1], env_path)
        self.assertIn('1001:1001', argv)
        self.assertEqual(steps['registry'],
                         'http://100.88.51.79:8938')
        self.assertIn('registered', steps['customer'])
        self.assertEqual(steps['liveness'], 'not waited')
        self.assertIsNone(steps['seed'])  # waitSeconds=0 skips the seed
        rows = self._registry_rows()
        self.assertEqual(rows['vtest'][1], 'http://100.88.51.79:8938')
        state = serve._state_begin()
        rec = (state['pilotCustomers'] or {}).get('vtest')
        self.assertEqual(rec['budgetMonthUsd'], 25.0)
        self.assertEqual(rec['villageId'], 'vtest')

    def test_env_file_always_written_even_seedless(self):
        resp = self._provision({'id': 'vtest', 'waitSeconds': 0})
        self.assertEqual(resp.status_code, 200)
        contents = open(os.path.join(self.env_dir,
                                     '.env.village-vtest')).read()
        for key in ('THINK_TANK_DB_URL', 'THINK_TANK_VILLAGE',
                    'THINK_TANK_PARENT_URL', 'THINK_TANK_PARENT_TOKEN'):
            self.assertIn(key, contents)
        self.assertNotIn('SEED_ROSTER', contents)

    def test_container_removed_when_registry_write_fails(self):
        removed = []
        with mock.patch.object(serve, '_docker', create=True,
                               side_effect=lambda *a: removed.append(a)):
            with mock.patch.object(serve, '_register_village_row',
                                   create=True,
                                   side_effect=RuntimeError('db down')):
                resp = self._provision({'id': 'vtest', 'waitSeconds': 0})
        self.assertEqual(resp.status_code, 500)
        body = json.loads(resp.body)
        self.assertIn('removed', body['steps']['container'])
        self.assertIn('cleanup', body)
        self.assertIn(('rm', '-f', 'ai-village-vtest'), removed)

    def test_confirmation_gate_covers_the_provision(self):
        with mock.patch.object(serve, '_load_env', create=True,
                               return_value={
                                   'REQUIRE_CONFIRMATION_FOR_EXECUTION':
                                       '1'}):
            resp = self._provision({'id': 'vtest'})
        self.assertEqual(resp.status_code, 428)
        body = json.loads(resp.body)
        self.assertIn('confirmationId', body)
        # Nothing provisioned behind the gate.
        self.assertEqual(self._registry_rows(), {})
        self.assertEqual(self.launched_argv, [])

    def test_port_scan_skips_registry_taken_ports(self):
        self.conn.execute(
            "INSERT INTO villages_registry (id, name, api_base, created_at)"
            " VALUES ('other', 'other', 'http://h:8938', 1)")
        self.conn.commit()
        with mock.patch.object(serve, '_port_free', create=True,
                               side_effect=lambda p: p != 8939):
            resp = self._provision({'id': 'vtest', 'waitSeconds': 0})
        self.assertEqual(json.loads(resp.body)['port'], 8940)

    def test_customer_budget_clamped(self):
        resp = self._provision({'id': 'vtest', 'waitSeconds': 0,
                                'customerName': 'Test LLP',
                                'budgetMonthUsd': 99999})
        self.assertEqual(resp.status_code, 200)
        state = serve._state_begin()
        rec = (state['pilotCustomers'] or {}).get('vtest')
        self.assertEqual(rec['budgetMonthUsd'], 10000.0)

    def test_liveness_waited_when_requested(self):
        resp = self._provision({'id': 'vtest', 'waitSeconds': 5})
        body = json.loads(resp.body)
        self.assertEqual(body['steps']['liveness'], 'alive')
        self.assertEqual(body['steps']['seed'], 'roster seeded')

    def test_seed_failure_is_reported_not_fatal(self):
        with mock.patch.object(serve, '_trigger_roster_seed', create=True,
                               return_value='state fetch failed after 5 tries'):
            resp = self._provision({'id': 'vtest', 'waitSeconds': 5})
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.body)
        self.assertIn('failed', body['steps']['seed'])
        self.assertEqual(body['steps']['liveness'], 'alive')

    def test_no_host_header_falls_back_to_self_base_url(self):
        os.environ.pop('SELF_BASE_URL', None)
        saved = os.environ.get('SELF_BASE_URL')
        try:
            os.environ['SELF_BASE_URL'] = 'http://10.9.9.9:8936'
            resp = self._provision({'id': 'vtest', 'waitSeconds': 0},
                                   host=None)
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(json.loads(resp.body)['steps']['registry'],
                             'http://10.9.9.9:8938')
        finally:
            if saved is None:
                os.environ.pop('SELF_BASE_URL', None)
            else:
                os.environ['SELF_BASE_URL'] = saved

    def test_village_dsn_reuses_the_parent_server(self):
        with mock.patch.dict(os.environ, {
                'THINK_TANK_DB_URL':
                    'postgresql://avnadmin:pw@10.0.0.9:5433/think_tank'}):
            dsn = serve._village_dsn('acme', 'secret')
        self.assertEqual(
            dsn, 'postgresql://acme:secret@10.0.0.9:5433/think_tank_acme')



class DeprovisionTests(_ProvisionHarness):
    """Retire path: container gone, registry disabled (row retained),
    database kept unless dropDatabase is explicit."""

    def _insert_village(self):
        self.conn.execute(
            'INSERT INTO villages_registry (id, name, api_base, created_at)'
            " VALUES ('vtest', 'vtest', 'http://h:8938', 1)")
        self.conn.commit()

    def _deprovision(self, vid='vtest', body=None):
        payload = dict(body or {})
        return asyncio.run(
            serve.ops_village_deprovision(vid, _FakeRequest(payload)))

    def test_unknown_village_404(self):
        resp = self._deprovision('ghost')
        self.assertEqual(resp.status_code, 404)

    def test_container_removed_and_registry_disabled(self):
        self._insert_village()
        removed = []
        with mock.patch.object(serve, '_container_exists', create=True,
                               return_value=True), \
                mock.patch.object(serve, '_docker', create=True,
                                  side_effect=lambda *a:
                                  removed.append(a)
                                  or type('R', (), {'returncode': 0,
                                                    'stderr': ''})()):
            resp = self._deprovision()
        self.assertEqual(resp.status_code, 200, json.loads(resp.body))
        body = json.loads(resp.body)
        self.assertEqual(body['steps']['container'],
                         'ai-village-vtest removed')
        self.assertIn(('rm', '-f', 'ai-village-vtest'), removed)
        self.conn.commit()
        row = self.conn.execute(
            "SELECT disabled FROM villages_registry WHERE id = 'vtest'"
        ).fetchone()
        self.assertEqual(row[0], '1')

    def test_database_retained_by_default(self):
        self._insert_village()
        with mock.patch.object(serve, '_container_exists', create=True,
                               return_value=False), \
                mock.patch.object(serve, '_drop_village_database',
                                  create=True) as drop:
            resp = self._deprovision()
        self.assertEqual(resp.status_code, 200)
        drop.assert_not_called()
        body = json.loads(resp.body)
        self.assertIn('retained', body['steps']['database'])

    def test_database_dropped_only_when_explicit(self):
        self._insert_village()
        with mock.patch.object(serve, '_container_exists', create=True,
                               return_value=False), \
                mock.patch.object(serve, '_drop_village_database',
                                  create=True,
                                  return_value=None) as drop:
            resp = self._deprovision(body={'dropDatabase': True})
        self.assertEqual(resp.status_code, 200)
        drop.assert_called_once_with('vtest')
        body = json.loads(resp.body)
        self.assertIn('dropped', body['steps']['database'])

    def test_container_removal_failure_is_a_500(self):
        self._insert_village()
        with mock.patch.object(serve, '_container_exists', create=True,
                               return_value=True), \
                mock.patch.object(serve, '_docker', create=True,
                                  return_value=type('R', (), {
                                      'returncode': 1,
                                      'stderr': 'device busy'})()):
            resp = self._deprovision()
        self.assertEqual(resp.status_code, 500)

    def test_confirmation_gate_covers_deprovision(self):
        self._insert_village()
        with mock.patch.object(serve, '_load_env', create=True,
                               return_value={
                                   'REQUIRE_CONFIRMATION_FOR_EXECUTION':
                                       '1'}):
            resp = self._deprovision(body={'dropDatabase': True})
        self.assertEqual(resp.status_code, 428)


if __name__ == '__main__':
    unittest.main()


class FleetViewTests(_ProvisionHarness):
    """S3 slice 1: one read-only view of every tenant village."""

    def _insert(self, vid, hb, disabled=None, db_url='postgres://x'):
        self.conn.execute(
            'INSERT INTO villages_registry (id, name, api_base,'
            ' created_at, last_heartbeat_at, last_status, disabled, db_url)'
            ' VALUES (?, ?, ?, 1, ?, ?, ?, ?)',
            (vid, vid, f'http://h/{vid}', hb, '{"openTasks": 1}',
             disabled, db_url))
        self.conn.commit()

    def _fleet(self):
        import asyncio
        return json.loads(asyncio.run(
            serve.ops_fleet_view(_FakeRequest())).body)

    def test_requires_session(self):
        with mock.patch.object(serve, 'verify_session', create=True,
                               return_value=False):
            import asyncio
            resp = asyncio.run(serve.ops_fleet_view(_FakeRequest()))
        self.assertEqual(resp.status_code, 401)

    def test_rows_carry_liveness_customer_and_health(self):
        self._insert('alive1', serve._time.time() - 30)
        self._insert('stale1', serve._time.time() - 9999)
        with mock.patch.object(serve, '_pilot_customers_view', create=True,
                               return_value=[
                                   {'id': 'c1', 'name': 'C One',
                                    'villageId': 'alive1', 'status': 'active',
                                    'budgetMonthUsd': 25.0,
                                    'monthUsed': 1.5}]), \
                mock.patch.object(serve, '_container_exists', create=True,
                                  return_value=True), \
                mock.patch.object(serve, '_village_env_dir',
                                  create=True,
                                  return_value=self.env_dir):
            fleet = self._fleet()
        rows = {v['id']: v for v in fleet['villages']}
        self.assertEqual(rows['alive1']['liveness'], 'alive')
        self.assertEqual(rows['alive1']['health'], 'ok')
        self.assertEqual(rows['alive1']['source'], 'provisioned')
        self.assertTrue(rows['alive1']['containerPresent'])
        self.assertEqual(rows['alive1']['customer']['budgetMonthUsd'], 25.0)
        self.assertEqual(rows['stale1']['health'], 'stale-heartbeat')
        self.assertIsNone(rows['stale1']['customer'])

    def test_disabled_beats_stale_in_health(self):
        self._insert('dead1', serve._time.time() - 9999, disabled='1')
        with mock.patch.object(serve, '_pilot_customers_view', create=True,
                               return_value=[]), \
                mock.patch.object(serve, '_container_exists', create=True,
                                  return_value=False):
            rows = {v['id']: v for v in self._fleet()['villages']}
        self.assertEqual(rows['dead1']['health'], 'disabled')

    def test_over_budget_flagged(self):
        self._insert('spender', serve._time.time() - 10)
        with mock.patch.object(serve, '_pilot_customers_view', create=True,
                               return_value=[
                                   {'id': 'cs', 'name': 'Spender',
                                    'villageId': 'spender',
                                    'status': 'active',
                                    'budgetMonthUsd': 1.0,
                                    'monthUsed': 1.0}]), \
                mock.patch.object(serve, '_container_exists', create=True,
                                  return_value=True):
            rows = {v['id']: v for v in self._fleet()['villages']}
        self.assertEqual(rows['spender']['health'], 'over-budget')

    def test_registry_only_row_without_container_is_ok(self):
        # north-style legacy sim village: no db_url, no env file, no
        # container; the fleet must not cry wolf about a container that
        # never existed (and must not even probe docker for it).
        self._insert('north', serve._time.time() - 10, db_url=None)
        probe = mock.Mock(side_effect=AssertionError('probed'))
        with mock.patch.object(serve, '_pilot_customers_view', create=True,
                               return_value=[]), \
                mock.patch.object(serve, '_container_exists', create=True,
                                  side_effect=probe), \
                mock.patch.object(serve, '_fleet_env_file_present',
                                  create=True, return_value=False):
            rows = {v['id']: v for v in self._fleet()['villages']}
        self.assertEqual(rows['north']['source'], 'registry-only')
        self.assertEqual(rows['north']['health'], 'ok')
        self.assertIsNone(rows['north']['containerPresent'])
        probe.assert_not_called()

    def test_env_file_managed_village_is_probed(self):
        # The pilotdemo shape: registered by the old tool flow (no
        # db_url) but container-managed via its env file.
        self._insert('pdx', serve._time.time() - 10, db_url=None)
        with mock.patch.object(serve, '_pilot_customers_view', create=True,
                               return_value=[]), \
                mock.patch.object(serve, '_container_exists', create=True,
                                  return_value=True), \
                mock.patch.object(serve, '_fleet_env_file_present',
                                  create=True, return_value=True):
            rows = {v['id']: v for v in self._fleet()['villages']}
        self.assertEqual(rows['pdx']['source'], 'container-managed')
        self.assertTrue(rows['pdx']['containerPresent'])
        self.assertEqual(rows['pdx']['health'], 'ok')

    def test_provisioned_without_container_is_flagged(self):
        self._insert('gone', serve._time.time() - 10)
        with mock.patch.object(serve, '_pilot_customers_view', create=True,
                               return_value=[]), \
                mock.patch.object(serve, '_container_exists', create=True,
                                  return_value=False), \
                mock.patch.object(serve, '_fleet_env_file_present',
                                  create=True, return_value=True):
            rows = {v['id']: v for v in self._fleet()['villages']}
        self.assertEqual(rows['gone']['source'], 'provisioned')
        self.assertEqual(rows['gone']['health'], 'no-container')


if __name__ == '__main__':
    unittest.main()

class PlacementTests(_ProvisionHarness):
    """S4 slice 1: the placement registry. 'local' reproduces today's
    behavior; a FLEET_HOSTS entry selects the docker endpoint, that
    host's repo path, and the DB address a remote village dials."""

    def _hosts(self, raw):
        with mock.patch.object(serve, '_config', create=True,
                               return_value=raw):
            return serve._fleet_hosts()

    def test_local_always_exists_and_is_default(self):
        hosts = self._hosts(None)
        self.assertEqual(hosts['local']['docker'], 'local')
        placement = serve._host_placement('local', '10.1.1.1')
        self.assertIsNone(placement['docker'])
        self.assertEqual(placement['publicHost'], '10.1.1.1')

    def test_malformed_json_falls_back_to_local(self):
        hosts = self._hosts('{not json')
        self.assertEqual(list(hosts), ['local'])

    def test_remote_entry_resolves(self):
        raw = json.dumps({'edge': {
            'docker': 'ssh://edge.fleet',
            'repoRoot': '/srv/think-tank',
            'dbHost': '10.1.1.1',
            'dbPort': 5433,
            'publicHost': 'edge.fleet'}})
        with mock.patch.object(serve, '_config', create=True,
                               return_value=raw):
            placement = serve._host_placement('edge', '10.9.9.9')
        self.assertEqual(placement['docker'], 'ssh://edge.fleet')
        self.assertEqual(placement['repoRoot'], '/srv/think-tank')
        self.assertEqual(placement['dbHost'], '10.1.1.1')
        self.assertEqual(placement['dbPort'], 5433)
        self.assertEqual(placement['publicHost'], 'edge.fleet')

    def test_unknown_host_is_400(self):
        resp = self._provision({'id': 'vtest', 'host': 'moon',
                                'waitSeconds': 0})
        self.assertEqual(resp.status_code, 400)

    def test_remote_launch_argv_carries_the_endpoint(self):
        raw = json.dumps({'edge': {
            'docker': 'ssh://edge.fleet',
            'repoRoot': '/srv/think-tank',
            'dbHost': '10.1.1.1',
            'publicHost': 'edge.fleet'}})
        captured = []
        with mock.patch.object(serve, '_config', create=True,
                               return_value=raw), \
                mock.patch.object(serve, '_launch_village_container',
                                  create=True,
                                  side_effect=lambda *a, **k:
                                  captured.append((a, k))
                                  or (f'ai-village-{a[0]}', [])):
            resp = self._provision({'id': 'vtest', 'host': 'edge',
                                    'waitSeconds': 0})
        self.assertEqual(resp.status_code, 200)
        args, kwargs = captured[0]
        self.assertEqual(kwargs['docker_endpoint'], 'ssh://edge.fleet')
        self.assertEqual(kwargs['repo_root'], '/srv/think-tank')
        self.assertEqual(args[4], 'edge.fleet')


if __name__ == '__main__':
    unittest.main()


class VillagePgPoolMax(unittest.TestCase):
    """The provisioning-time knob (operator, 2026-12-27): default 10,
    THINK_TANK_VILLAGE_PG_POOL_MAX override, junk falls back."""

    def test_default(self):
        with unittest.mock.patch.dict(serve.os.environ, {}, clear=False):
            serve.os.environ.pop('THINK_TANK_VILLAGE_PG_POOL_MAX', None)
            self.assertEqual(serve._village_pg_pool_max(), '10')

    def test_override(self):
        with unittest.mock.patch.dict(serve.os.environ,
                                      {'THINK_TANK_VILLAGE_PG_POOL_MAX': '20'}):
            self.assertEqual(serve._village_pg_pool_max(), '20')

    def test_junk_falls_back(self):
        with unittest.mock.patch.dict(serve.os.environ,
                                      {'THINK_TANK_VILLAGE_PG_POOL_MAX':
                                       'bogus'}):
            self.assertEqual(serve._village_pg_pool_max(), '10')
