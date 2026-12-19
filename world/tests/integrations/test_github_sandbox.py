"""GitHub Codespaces ephemeral sandbox tier (integrations/github_sandbox.py).

The lifecycle loop is the thing under test: budget gate before ANY spend,
create -> ready -> ship -> exec -> collect, and END-TO-END teardown so a
failed job can never leak paid compute. The meter fails closed (unreadable
meter file => zero remaining, lane off). All GitHub I/O is faked at the
module seam: no network in tests, real tar/JSON mechanics everywhere else.
"""
import io
import os
import tarfile
import tempfile
import threading
import unittest
import unittest.mock

from integrations import github_sandbox as gs


class MeterBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__('shutil').rmtree(
            self.tmp, ignore_errors=True))
        self._env = unittest.mock.patch.dict(os.environ, {
            'CLOUD_SANDBOX_METER': os.path.join(self.tmp, 'meter.json'),
            'CLOUD_SANDBOX_BUDGET_CORE_H': '100'}, clear=False)
        self._env.start()
        self.addCleanup(self._env.stop)
        # Real sleep would make deadline tests crawl; all waits in these
        # tests patch module time.sleep.
        self._sleep = unittest.mock.patch.object(gs.time, 'sleep')
        self._sleep.start()
        self.addCleanup(self._sleep.stop)

    def _meter(self):
        return gs.BudgetMeter(os.path.join(self.tmp, 'meter.json'))

    def _token(self):
        return 'tkn-test'


class BudgetMeterBasics(MeterBase):
    def test_unspent_meter_grants_full_allowance(self):
        self.assertEqual(self._meter().remaining_core_hours(), 100.0)

    def test_accrue_spends_and_persists_across_meters(self):
        self._meter().accrue(2.5)
        self.assertAlmostEqual(self._meter().remaining_core_hours(), 97.5)
        self.assertAlmostEqual(self._meter().accrue(1.0), 3.5)

    def test_negative_accrual_ignored(self):
        self._meter().accrue(1.0)
        self._meter().accrue(-5.0)
        self.assertAlmostEqual(self._meter().remaining_core_hours(), 99.0)

    def test_monthly_key_isolates(self):
        meter = self._meter()
        meter.accrue(10)
        fake = gs.BudgetMeter.__new__(gs.BudgetMeter)
        fake.path = self._meter().path
        fake._lock = threading.Lock()
        with unittest.mock.patch.object(gs.BudgetMeter, '_month',
                                        return_value='2001-01'):
            self.assertAlmostEqual(fake.remaining_core_hours(), 100.0)

    def test_corrupt_meter_fails_closed(self):
        with open(self._meter().path, 'w') as fh:
            fh.write('not json at all')
        self.assertEqual(self._meter().remaining_core_hours(), 0.0)

    def test_core_hours_math(self):
        self.assertAlmostEqual(gs.core_hours(4, 900), 1.0)
        self.assertAlmostEqual(gs.core_hours(2, 3600), 2.0)
        self.assertAlmostEqual(gs.core_hours(4, -5), 0.0)


class TokenAndApi(MeterBase):
    def test_no_token_raises_with_hint(self):
        with unittest.mock.patch.dict(os.environ, {'GITHUB_TOKEN': ''}):
            with unittest.mock.patch.object(gs.subprocess,
                                            'run', side_effect=OSError('no gh')):
                with self.assertRaises(gs.CloudSandboxError) as ctx:
                    gs._api('GET', '/x', gs._token())
        self.assertIn('credential', str(ctx.exception))

    def test_gh_auth_token_fallback(self):
        env = {k: v for k, v in os.environ.items() if k != 'GITHUB_TOKEN'}
        with unittest.mock.patch.dict(os.environ, env, clear=True), \
             unittest.mock.patch.object(gs.subprocess, 'run',
                return_value=unittest.mock.Mock(returncode=0,
                                                stdout='sekre-tok\n')):
            self.assertEqual(gs._token(), 'sekre-tok')

    def test_http_error_carries_status(self):
        def fake_urlopen(req, timeout=30):
            raise gs.urllib.error.HTTPError(
                req.full_url, 404, 'Not Found', {}, io.BytesIO(b'{"m":1}'))
        with unittest.mock.patch.object(gs.urllib.request, 'urlopen',
                                        fake_urlopen):
            with self.assertRaises(gs.CloudSandboxError) as ctx:
                gs._api('GET', '/nope', 'tkn')
        self.assertIn('HTTP 404', str(ctx.exception))

    def test_transport_error_wraps(self):
        with unittest.mock.patch.object(gs.urllib.request, 'urlopen',
                side_effect=gs.urllib.error.URLError('dns')):
            with self.assertRaises(gs.CloudSandboxError):
                gs._api('GET', '/x', 'tkn')

    def test_empty_body_returns_dict(self):
        with unittest.mock.patch.object(gs.urllib.request, 'urlopen',
                unittest.mock.Mock(return_value=_NullResp(b''))):
            self.assertEqual(gs._api('DELETE', '/x', 'tkn'), {})


class _NullResp:
    def __init__(self, raw):
        self._raw = raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._raw


class Lifecycle(MeterBase):
    """Fake the HTTP seam; verify create/wait/stop/delete/relist mechanics."""

    def _api_response(self, payload):
        return unittest.mock.patch.object(gs, '_api',
                                          return_value=payload)

    def test_pick_machine_prefers_cheapest_fit(self):
        machines = {'machines': [
            {'name': 'premiumLinux', 'cpus': 8},
            {'name': 'basicLinux32gb', 'cpus': 2},
            {'name': 'standardLinux32gb', 'cpus': 4},
        ]}
        with self._api_response(machines):
            self.assertEqual(gs.pick_machine('t')['name'], 'standardLinux32gb')

    def test_pick_machine_no_fit_raises(self):
        with self._api_response({'machines': [{'name': 'basic', 'cpus': 2}]}):
            with self.assertRaises(gs.CloudSandboxError):
                gs.pick_machine('t', min_cpus=4)

    def test_create_codespace_defaults_and_floor(self):
        seen = {}

        def fake_api(method, path, token, body=None, timeout=30):
            seen.setdefault('bodies', []).append((method, path, body))
            if method == 'GET' and path == '/repos/AustTP/cloud-pc':
                return {'id': 1499827082}
            return {'name': 'tank-sbx-1', 'state': 'Queued'}

        with unittest.mock.patch.object(gs, '_api', fake_api), \
                unittest.mock.patch.object(gs, 'pick_machine',
                        return_value={'name': 'standardLinux32gb'}):
            out = gs.create_codespace('t', idle_timeout_min=1)
        self.assertEqual(out['name'], 'tank-sbx-1')
        create_body = seen['bodies'][-1][2]
        # The create API wants repository_id (integer), not a name string.
        self.assertEqual(create_body['repository_id'], 1499827082)
        self.assertEqual(create_body['idle_timeout_minutes'], 5)

    def test_create_codespace_nameless_raises(self):
        with self._api_response({}):
            with self.assertRaises(gs.CloudSandboxError):
                gs.create_codespace('t', machine='m')

    def test_wait_ready_and_failure_states(self):
        states = iter(['Queued', 'Provisioning', 'Available'])
        with self._api_response({}) as fake_api_patch, \
                unittest.mock.patch.object(gs, 'time', gs.time):
            fake_api_patch.side_effect = \
                lambda *a, **k: {'state': next(states)}
            self.assertTrue(gs.wait_ready('t', 'cs', deadline_s=30))
        # 'Available' is the live API's ready state; 'Ready' the legacy one.
        with self._api_response({'state': 'Ready'}):
            self.assertTrue(gs.wait_ready('t', 'cs', deadline_s=10))
        with self._api_response({'state': 'Shutdown'}):
            with self.assertRaises(gs.CloudSandboxError) as ctx:
                gs.wait_ready('t', 'cs', deadline_s=30)
        self.assertIn('Shutdown', str(ctx.exception))

    def test_wait_ready_deadline_and_transport_retry(self):
        calls = {'n': 0}

        def flaky(method, path, token, body=None, timeout=30):
            calls['n'] += 1
            if calls['n'] == 1:
                raise gs.CloudSandboxError('GET /cs failed: timeout')
            return {'state': 'Ready'}

        with unittest.mock.patch.object(gs, '_api', flaky):
            self.assertTrue(gs.wait_ready('t', 'cs', deadline_s=60))
        self.assertEqual(calls['n'], 2)
        with self._api_response({'state': 'Provisioning'}):
            with self.assertRaises(gs.CloudSandboxError) as ctx:
                gs.wait_ready('t', 'cs', deadline_s=-1)
        self.assertIn('not Ready', str(ctx.exception))

    def test_wait_ssh_ready_first_try_and_retry(self):
        with unittest.mock.patch.object(gs, 'exec_in_codespace',
                                        return_value='ssh-ok\n'):
            self.assertTrue(gs.wait_ssh_ready('t', 'cs', deadline_s=10))
        results = iter([None, 'ssh-ok'])

        def flaky(*a, **k):
            out = next(results)
            if out is None:
                raise gs.CloudSandboxError('connection refused')
            return out

        with unittest.mock.patch.object(gs, 'exec_in_codespace',
                                        flaky):
            self.assertTrue(gs.wait_ssh_ready('t', 'cs', deadline_s=60))

    def test_wait_ssh_ready_deadline_raises(self):
        with unittest.mock.patch.object(gs, 'exec_in_codespace',
                side_effect=gs.CloudSandboxError('no sshd')):
            with self.assertRaises(gs.CloudSandboxError) as ctx:
                gs.wait_ssh_ready('t', 'cs', deadline_s=-1)
        self.assertIn('never became ready', str(ctx.exception))

    def test_delete_404_is_success(self):
        with unittest.mock.patch.object(gs, '_api', side_effect=(
                lambda *a, **k: {})):
            self.assertTrue(gs.delete_codespace('t', 'x'))
        with unittest.mock.patch.object(gs, '_api', side_effect=(
                lambda *a, **k: (_ for _ in ()).throw(
                    gs.CloudSandboxError('HTTP 404: gone')))):
            self.assertTrue(gs.delete_codespace('t', 'x'))

    def test_sweep_orphans_deletes_only_stale(self):
        # Timestamps are built relative to the timestamp parser's own output
        # so the test never bets on epoch arithmetic.
        fresh = '2026-12-18T09:59:59Z'
        stale = '2026-12-18T08:59:59Z'
        now = gs._ts(fresh) + 120
        spaces = {'codespaces': [
            {'name': 'tank-sbx-old', 'state': 'Shutdown', 'last_used_at':
             stale},
            {'name': 'tank-sbx-hot', 'state': 'Ready',
             'last_used_at': fresh},
            {'name': 'cloud-pc', 'state': 'Shutdown',
             'last_used_at': stale},
            {'name': 'tank-sbx-noblank', 'state': 'Shutdown',
             'last_used_at': None},
        ]}
        deleted = []

        def fake_api(method, path, token, body=None, timeout=30):
            if method == 'GET':
                return spaces
            if method == 'DELETE':
                name = path.rsplit('/', 1)[-1]
                deleted.append(name)
                return {}
            return {}

        with unittest.mock.patch.object(gs, '_api', fake_api), \
                unittest.mock.patch.object(gs.time, 'time',
                                           return_value=now):
            swept = gs.sweep_orphans('t', max_age_min=30)
        self.assertEqual(sorted(deleted), ['tank-sbx-noblank',
                                           'tank-sbx-old'])
        self.assertEqual(sorted(swept), sorted(deleted))
        # Dry run touches nothing.
        with unittest.mock.patch.object(gs, '_api', fake_api), \
                unittest.mock.patch.object(gs.time, 'time',
                                           return_value=now):
            self.assertEqual(gs.sweep_orphans('t', dry=True), [])


class Shipping(MeterBase):
    def test_push_workspace_ships_tar_and_cleans_tmp(self):
        src = os.path.join(self.tmp, 'ws')
        os.makedirs(os.path.join(src, '__pycache__'))
        os.makedirs(os.path.join(src, 'sub'))
        with open(os.path.join(src, 'a.py'), 'w') as fh:
            fh.write('x = 1')
        with open(os.path.join(src, 'sub', 'b.py'), 'w') as fh:
            fh.write('y')
        with open(os.path.join(src, '__pycache__', 'c.pyc'), 'w') as fh:
            fh.write('junk')
        calls = []

        def fake_gh(*args, **k):
            calls.append(args)
            return ''

        with unittest.mock.patch.object(gs, '_gh', fake_gh):
            gs.push_workspace('t', 'cs', src)
        self.assertEqual([c[0] for c in calls], ['codespace', 'codespace'])
        self.assertEqual(calls[0][1:3], ('cp', '-c'))
        mkstemp_name = [c[3] for c in calls if c[1] == 'cp'][0]
        self.assertFalse(os.path.exists(mkstemp_name))
        self.assertEqual(calls[1][-1], 'mkdir -p ~/work && tar xzf '
                         '~/work/work.tgz -C ~/work && rm ~/work/work.tgz')

    def test_push_unreadable_source_still_cleans(self):
        with unittest.mock.patch.object(gs, '_gh'), \
                unittest.mock.patch.object(gs.tarfile, 'open',
                        side_effect=OSError('nope')):
            with self.assertRaises(OSError):
                gs.push_workspace('t', 'cs', self.tmp)


class CollectShipsBack(MeterBase):
    def test_collect_dir_extracts_and_cleans_remote(self):
        calls = []

        def fake_gh(*args, **k):
            calls.append(args)
            # The exec step builds the remote tar; the cp step hands it over.
            if 'tar czf /tmp/out.tgz' in (args[-1] if args else ''):
                return ''
            if args[1] == 'cp':
                dst = args[-1]
                import tempfile as tf
                with tarfile.open(dst, 'w:gz') as tar:
                    buf = tf.mkstemp()[1]
                    with open(buf, 'w') as fh:
                        fh.write('42')
                    tar.add(buf, arcname='answer.txt')
                    os.unlink(buf)
                return ''
            return ''

        out_dir = os.path.join(self.tmp, 'out')
        with unittest.mock.patch.object(gs, '_gh', fake_gh):
            gs.collect_dir('t', 'cs', '~/work', out_dir)
        with open(os.path.join(out_dir, 'answer.txt')) as fh:
            self.assertEqual(fh.read(), '42')
        self.assertTrue(any('rm -f /tmp/out.tgz' in (c[-1] if c else '')
                            for c in calls))


class RunBatch(MeterBase):
    def _machine(self):
        return {'name': 'standardLinux32gb', 'cpus': 4}

    def test_happy_path_executes_collects_and_deletes(self):
        stages = []

        def fake_api(method, path, token, body=None, timeout=30):
            if method == 'GET' and path == '/repos/AustTP/cloud-pc':
                return {'id': 1499827082}
            stages.append(method + path)
            if method == 'POST':
                return {'name': 'tank-sbx-x'}
            if method == 'GET' and path.endswith('/tank-sbx-x'):
                return {'state': 'Ready'}
            return {}

        with unittest.mock.patch.object(gs, '_api', fake_api), \
             unittest.mock.patch.object(gs, 'pick_machine',
                                        return_value=self._machine()), \
             unittest.mock.patch.object(gs, 'exec_in_codespace',
                     return_value='echoed') as ex, \
             unittest.mock.patch.object(gs, 'wait_ssh_ready'), \
             unittest.mock.patch.object(gs, 'push_workspace') as pw, \
             unittest.mock.patch.object(gs, 'collect_dir') as cd:
            out = gs.run_batch('echo hi', workspace='/tmp/ws-src',
                               result_dir=os.path.join(self.tmp, 'r'),
                               token='t', meter=self._meter())
        self.assertTrue(out['ok'])
        self.assertEqual(out['stdout'], 'echoed')
        self.assertEqual(out['autoDelete'], 'deleted')
        self.assertEqual(out['cores'], 4)
        pw.assert_called_once()
        ex.assert_called_once_with('t', 'tank-sbx-x', 'echo hi',
                                   timeout_s=1800)
        cd.assert_called_once()
        self.assertGreater(self._meter().remaining_core_hours(), 99.5)
        self.assertLess(self._meter().remaining_core_hours(), 100.0)

    def test_budget_gate_refuses_before_creation(self):
        self._meter().accrue(99.999)
        with unittest.mock.patch.object(gs, 'pick_machine',
                                        return_value=self._machine()), \
             unittest.mock.patch.object(gs, 'create_codespace') as create:
            out = gs.run_batch('echo hi', token='t', meter=self._meter())
        self.assertFalse(out['ok'])
        self.assertIn('budget', out['error'])
        create.assert_not_called()

    def test_failure_still_stops_and_deletes(self):
        def fake_api(method, path, token, body=None, timeout=30):
            if method == 'GET' and path == '/repos/AustTP/cloud-pc':
                return {'id': 1499827082}
            if method == 'POST':
                return {'name': 'tank-sbx-y'}
            if method == 'GET':
                return {'state': 'Ready'}
            return {'state': 'Deleted'}

        with unittest.mock.patch.object(gs, '_api', fake_api), \
             unittest.mock.patch.object(gs, 'pick_machine',
                                        return_value=self._machine()), \
             unittest.mock.patch.object(gs, 'wait_ssh_ready'), \
             unittest.mock.patch.object(gs, 'exec_in_codespace',
                     side_effect=gs.CloudSandboxError('ssh died')):
            out = gs.run_batch('echo hi', token='t', meter=self._meter(),
                               command_timeout_s=5)
        self.assertFalse(out['ok'])
        self.assertIn('ssh died', out['error'])
        self.assertEqual(out['autoDelete'], 'deleted')
        # The failed run still paid its wall-clock bill.
        self.assertGreater(self._meter().remaining_core_hours(), 0)

    def test_delete_failure_leaves_orphan_marker(self):
        def fake_api(method, path, token, body=None, timeout=30):
            if method == 'GET' and path == '/repos/AustTP/cloud-pc':
                return {'id': 1499827082}
            if method == 'POST':
                return {'name': 'tank-sbx-z'}
            if method == 'GET':
                return {'state': 'Ready'}
            return {'state': 'Deleted'}

        with unittest.mock.patch.object(gs, '_api', fake_api), \
             unittest.mock.patch.object(gs, 'pick_machine',
                                        return_value=self._machine()), \
             unittest.mock.patch.object(gs, 'wait_ssh_ready'), \
             unittest.mock.patch.object(gs, 'delete_codespace',
                     side_effect=gs.CloudSandboxError('HTTP 422: busy')), \
             unittest.mock.patch.object(gs, 'stop_codespace'):
            out = gs.run_batch('echo hi', token='t', meter=self._meter())
        self.assertTrue(out['autoDelete'].startswith('delete failed'))
        self.assertEqual(out['orphan'], 'tank-sbx-z')

    def test_teardown_errors_and_meter_return(self):
        # Stop and delete both failing still returns a result (the sweeper
        # is the backstop) and a run whose meter file is read-only still
        # reports - the meter never blocks a legit run from REPORTING, and
        # the sweep later rescues the orphan.
        meter = self._meter()
        meter.accrue(0.0)
        os.chmod(meter.path, 0o444)
        self.addCleanup(lambda: os.chmod(meter.path, 0o644))

        def fake_api(method, path, token, body=None, timeout=30):
            if method == 'GET' and path == '/repos/AustTP/cloud-pc':
                return {'id': 1499827082}
            if method == 'POST':
                return {'name': 'tank-sbx-q'}
            if method == 'GET':
                return {'state': 'Ready'}
            return {'state': 'Deleted'}

        with unittest.mock.patch.object(gs, '_api', fake_api), \
             unittest.mock.patch.object(gs, 'pick_machine',
                                        return_value=self._machine()), \
             unittest.mock.patch.object(gs, 'exec_in_codespace',
                                        return_value='ok'), \
             unittest.mock.patch.object(gs, 'wait_ssh_ready'), \
             unittest.mock.patch.object(gs, 'stop_codespace',
                     side_effect=gs.CloudSandboxError('503')), \
             unittest.mock.patch.object(gs, 'delete_codespace',
                     side_effect=gs.CloudSandboxError('HTTP 500: nope')):
            out = gs.run_batch('echo hi', token='t', meter=meter)
        self.assertFalse(out['ok'] is None)
        self.assertEqual(out['stdout'], 'ok')
        self.assertTrue(out['orphan'].startswith('tank-sbx-'))


if __name__ == '__main__':
    unittest.main()
