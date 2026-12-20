"""Operator login escalation tests (serve_parts/395_operator_login_
request.py): slug/slug-helpers, docker plumbing with subprocess mocked,
port allocation, container start/reuse, and the request-login endpoint
(authorization, credential surfacing, spam guard, happy path)."""
import os
import shutil
import sys
import tempfile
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
    _TMP = tempfile.mkdtemp(prefix='tt-loginreq-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
        SESSION_VAULT_DIR=os.path.join(_TMP, 'vault'),
        COLAB_STANDBY_ENABLED=False,
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


class Helpers(unittest.TestCase):
    def test_svc_slug(self):
        self.assertEqual(serve._svc_slug('Google Mail'),
                         'Google_Mail')
        self.assertEqual(serve._svc_slug('  x/y z '), 'x_y_z')
        self.assertEqual(len(serve._svc_slug('a' * 100)), 64)
        self.assertEqual(serve._svc_slug(''), '')
        self.assertEqual(serve._svc_slug(None), '')

    def test_tailscale_ip_parses_and_caches(self):
        serve.__dict__.pop('_TS_IP_CACHE', None)
        out = unittest.mock.MagicMock()
        out.stdout = '100.64.0.7\n100.64.0.8\n'
        with unittest.mock.patch.object(serve, '_docker_run_cmd',
                                        return_value=out):
            self.assertEqual(serve._tailscale_ip_cached(), '100.64.0.7')
        serve.__dict__.pop('_TS_IP_CACHE', None)

    def test_tailscale_failure_falls_back(self):
        serve.__dict__.pop('_TS_IP_CACHE', None)
        with unittest.mock.patch.object(
                serve, '_docker_run_cmd',
                side_effect=OSError('no tailscale')):
            self.assertEqual(serve._tailscale_ip_cached(), '127.0.0.1')
        serve.__dict__.pop('_TS_IP_CACHE', None)

    def test_container_running(self):
        out = unittest.mock.MagicMock()
        out.returncode, out.stdout = 0, 'true\n'
        with unittest.mock.patch.object(serve, '_docker_run_cmd',
                                        return_value=out):
            self.assertTrue(serve._login_container_running('x'))
        out.returncode, out.stdout = 1, ''
        with unittest.mock.patch.object(serve, '_docker_run_cmd',
                                        return_value=out):
            self.assertFalse(serve._login_container_running('x'))

    def test_container_info_parses_password_and_port(self):
        out = unittest.mock.MagicMock()
        out.returncode = 0
        out.stdout = 'PATH=/usr\nVNC_PW=secretpw\nOTHER=1|6081 6082 '
        with unittest.mock.patch.object(serve, '_docker_run_cmd',
                                        return_value=out):
            self.assertEqual(serve._login_container_info('x'),
                             ('secretpw', 6081))

    def test_container_info_failures(self):
        bad = unittest.mock.MagicMock()
        bad.returncode = 1
        with unittest.mock.patch.object(serve, '_docker_run_cmd',
                                        return_value=bad):
            self.assertIsNone(serve._login_container_info('x'))
        noport = unittest.mock.MagicMock()
        noport.returncode = 0
        noport.stdout = 'VNC_PW=p|'
        with unittest.mock.patch.object(serve, '_docker_run_cmd',
                                        return_value=noport):
            self.assertIsNone(serve._login_container_info('x'))
        nopw = unittest.mock.MagicMock()
        nopw.returncode = 0
        nopw.stdout = 'X=1|6081 '
        with unittest.mock.patch.object(serve, '_docker_run_cmd',
                                        return_value=nopw):
            self.assertIsNone(serve._login_container_info('x'))

    def test_free_login_port(self):
        self.assertEqual(serve._free_login_port(set()), 6081)
        self.assertEqual(serve._free_login_port({6081, 6082}), 6083)
        full = set(range(6081, 6100))
        self.assertIsNone(serve._free_login_port(full))

    def test_used_login_ports(self):
        out = unittest.mock.MagicMock()
        out.stdout = '0.0.0.0:6081->6080/tcp, :::6082->6080/tcp\n:5900->5900'
        with unittest.mock.patch.object(serve, '_docker_run_cmd',
                                        return_value=out):
            self.assertEqual(serve._used_login_ports(), {6081, 6082, 5900})


class StartContainer(unittest.TestCase):
    def _docker(self, responses):
        calls = []
        default = {'rc': 0}

        def fake(cmd, timeout=60):
            calls.append((list(cmd), timeout))
            if responses:
                return responses.pop(0)
            out = unittest.mock.MagicMock()
            out.returncode = default['rc']
            out.stdout = ''
            return out
        fake.default = default
        return fake, calls

    def test_reuses_running_inspectable_container(self):
        running = unittest.mock.MagicMock()
        running.returncode, running.stdout = 0, 'true\n'
        info = unittest.mock.MagicMock()
        info.returncode = 0
        info.stdout = 'VNC_PW=pw9|6085 '
        fake, calls = self._docker([running, info])
        with unittest.mock.patch.object(serve, '_docker_run_cmd',
                                        side_effect=fake), \
                unittest.mock.patch.dict(serve.__dict__,
                                         {'_TS_IP_CACHE': None} if False
                                         else {}, clear=False), \
                unittest.mock.patch.object(
                    serve, '_tailscale_ip_cached',
                    return_value='100.64.0.1') as ts:
            url, pw, name = serve._start_operator_login_container(
                'svc one', 'https://svc.example')
        self.assertEqual(pw, 'pw9')
        self.assertIn(':6085/vnc.html?autoconnect=1', url)
        self.assertEqual(name, 'btank-login-svc_one')
        ts.assert_called()

    def test_running_but_uninspectable_refuses(self):
        running = unittest.mock.MagicMock()
        running.returncode, running.stdout = 0, 'true\n'
        info = unittest.mock.MagicMock()
        info.returncode = 1
        fake, calls = self._docker([running, info])
        with unittest.mock.patch.object(serve, '_docker_run_cmd',
                                        side_effect=fake):
            url, pw, reason = serve._start_operator_login_container(
                'svc', 'https://svc.example')
        self.assertIsNone(url)
        self.assertIn('could not be inspected', reason)

    def test_start_failure_reason(self):
        run = unittest.mock.MagicMock()
        run.returncode = 1
        run.stdout = ''
        run.stderr = 'docker daemon down'

        def docker_fail(cmd, timeout=60):
            if cmd[0:2] == ['docker', 'inspect']:
                out = unittest.mock.MagicMock()
                out.returncode = 1
                out.stdout = ''
                return out
            return run
        with unittest.mock.patch.object(serve, '_docker_run_cmd',
                                        side_effect=docker_fail), \
                unittest.mock.patch.object(
                    serve, '_tailscale_ip_cached',
                    return_value='100.64.0.9'):
            url, pw, reason = serve._start_operator_login_container(
                'svc', 'https://svc.example')
        self.assertIsNone(url)
        self.assertIn('docker daemon down', reason)

    def test_happy_start_composes_cmd(self):
        fake, calls = self._docker([])
        with unittest.mock.patch.object(serve, '_docker_run_cmd',
                                        side_effect=fake), \
                unittest.mock.patch.object(
                    serve, '_tailscale_ip_cached',
                    return_value='100.64.0.9'):
            url, pw, container = serve._start_operator_login_container(
                'svc', 'https://svc.example', max_minutes=10)
        self.assertEqual(container, 'btank-login-svc')
        self.assertTrue(pw)
        self.assertIn(':6081/vnc.html?autoconnect=1', url)
        run_cmd = max(calls, key=lambda c: len(c[0]))[0]
        joined = ' '.join(str(x) for x in run_cmd)
        self.assertIn('LOGIN_URL=https://svc.example', joined)
        self.assertIn('VNC_PW=' + pw, joined)
        self.assertIn('--shm-size 256m', joined)
        self.assertIn('timeout 600', joined)
        self.assertIn('100.64.0.9:6081:6080', joined)


class Endpoint(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(serve.app)
        self.sess = unittest.mock.patch.object(serve, 'verify_session',
                                               return_value=True)
        self.sess.start()
        self.addCleanup(self.sess.stop)
        with serve._db() as conn:
            conn.execute("DELETE FROM action_log WHERE action ="
                         " 'operator_login_requested'")

    def _cfg(self, services):
        def fake():
            return {'autoGrant': services}
        return fake

    def test_requires_service(self):
        res = self.client.post('/api/browser-auth/request-login',
                               json={'agentId': 'theo', 'service': ''})
        self.assertEqual(res.status_code, 400)

    def test_unknown_service_403(self):
        with unittest.mock.patch.object(serve, '_credential_access_cfg',
                                        side_effect=self._cfg({})):
            res = self.client.post('/api/browser-auth/request-login',
                                   json={'agentId': 'theo',
                                         'service': 'notaservice'})
        self.assertEqual(res.status_code, 403)

    def test_non_session_service_403(self):
        cfg = {'notaservice': {'description': 'api key only'}}
        with unittest.mock.patch.object(serve, '_credential_access_cfg',
                                        side_effect=self._cfg(cfg)):
            res = self.client.post('/api/browser-auth/request-login',
                                   json={'agentId': 'theo',
                                         'service': 'notaservice'})
        self.assertEqual(res.status_code, 403)
        cfg = {'notaservice': {'session': False}}
        with unittest.mock.patch.object(serve, '_credential_access_cfg',
                                        side_effect=self._cfg(cfg)):
            res = self.client.post('/api/browser-auth/request-login',
                                   json={'agentId': 'theo',
                                         'service': 'notaservice'})
        self.assertEqual(res.status_code, 403)

    def test_spam_guard(self):
        cfg = {'websvc': {'session': True, 'hosts': ['websvc.example']}}
        now = serve.time.time()
        with serve._db() as conn:
            for i in range(2):
                conn.execute(
                    'INSERT INTO action_log (agent_id, action, details,'
                    ' authorized, ts) VALUES (?, ?, ?, 1, ?)',
                    ('theo', 'operator_login_requested', '{}',
                     now - 60))
        with unittest.mock.patch.object(serve, '_credential_access_cfg',
                                        side_effect=self._cfg(cfg)):
            res = self.client.post('/api/browser-auth/request-login',
                                   json={'agentId': 'theo',
                                         'service': 'websvc'})
        self.assertEqual(res.status_code, 429)

    def test_container_start_failure_500(self):
        cfg = {'websvc': {'session': True, 'hosts': []}}
        with unittest.mock.patch.object(serve, '_credential_access_cfg',
                                        side_effect=self._cfg(cfg)), \
                unittest.mock.patch.object(
                    serve, '_start_operator_login_container',
                    return_value=(None, None, 'no free port')):
            res = self.client.post('/api/browser-auth/request-login',
                                   json={'agentId': 'theo',
                                         'service': 'websvc'})
        self.assertEqual(res.status_code, 500)
        self.assertEqual(res.json()['error'], 'no free port')

    def test_state_unavailable_503(self):
        cfg = {'websvc': {'session': True, 'hosts': []}}
        with unittest.mock.patch.object(serve, '_credential_access_cfg',
                                        side_effect=self._cfg(cfg)), \
                unittest.mock.patch.object(
                    serve, '_start_operator_login_container',
                    return_value=('http://100.64.0.1:6081/vnc.html',
                                  'pw', 'c')), \
                unittest.mock.patch.object(serve, '_state_begin',
                                           return_value=None):
            res = self.client.post('/api/browser-auth/request-login',
                                   json={'agentId': 'theo',
                                         'service': 'websvc'})
        self.assertEqual(res.status_code, 503)

    def test_happy_path_notifies_and_saves(self):
        cfg = {'websvc': {'session': True, 'hosts': ['websvc.example']}}
        saved = []
        tg = []
        with unittest.mock.patch.object(serve, '_credential_access_cfg',
                                        side_effect=self._cfg(cfg)), \
                unittest.mock.patch.object(
                    serve, '_start_operator_login_container',
                    return_value=('http://100.64.0.1:6081/vnc.html',
                                  'pw123', 'btank-login-websvc')), \
                unittest.mock.patch.object(
                    serve, 'save_state_to_db', side_effect=lambda s:
                    saved.append(s)), \
                unittest.mock.patch.object(
                    serve, '_telegram_send_text_sync',
                    side_effect=lambda text: tg.append(text)), \
                unittest.mock.patch.object(
                    serve, '_append_passport_decision'), \
                unittest.mock.patch.object(serve, '_state_begin',
                                           return_value={'playerInbox': []}), \
                unittest.mock.patch.object(serve, '_state_abort'):
            res = self.client.post('/api/browser-auth/request-login',
                                   json={'agentId': 'theo',
                                         'service': 'websvc',
                                         'taskId': 'task-9',
                                         'url': ''})
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body['ok'])
        self.assertEqual(body['vncPassword'], 'pw123')
        self.assertEqual(body['service'], 'websvc')
        # Default URL built from the configured host.
        self.assertIn('websvc.example', tg[0] + str(saved[0]))
        self.assertEqual(len(saved), 1)
        inbox = saved[0]['playerInbox'][-1]
        self.assertEqual(inbox['service'], 'websvc')
        self.assertEqual(inbox['agentId'], 'theo')
        self.assertEqual(inbox['status'], 'awaiting_input')
        self.assertIn('VNC password pw123', inbox['question'])
        self.assertEqual(len(tg), 1)
        self.assertIn('[auth-escalation] theo', tg[0])
        with serve._db() as conn:
            rows = conn.execute(
                "SELECT COUNT(*) FROM action_log WHERE action ="
                " 'operator_login_requested'").fetchone()
        self.assertEqual(rows[0], 1)
