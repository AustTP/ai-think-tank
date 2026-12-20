"""Covers the browser-act verification hook and the browser-session
session-id/proxy helpers plus the session endpoints' auth gates (the
Chromium machinery itself stays mocked)."""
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
    _TMP = tempfile.mkdtemp(prefix='tt-bact-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
        COLAB_STANDBY_ENABLED=False,
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


class VerifyPageState(unittest.TestCase):
    def _decision(self, verdict, confidence=0.8):
        data = {'choice': {'verdict': verdict, 'confidence': confidence}}
        return data

    def test_no_model_configured(self):
        with unittest.mock.patch.object(serve, '_jev_model',
                                        return_value=None):
            out = serve._verify_page_state('the export page',
                                           {'url': 'http://x', 'text': ''})
        self.assertEqual(out, (None, None,
                               'no decisions model configured'))

    def test_yes_verdict(self):
        with unittest.mock.patch.object(serve, '_jev_model',
                                        return_value='m'), \
                unittest.mock.patch.object(
                    serve, '_call_openrouter_decision_sync',
                    return_value=self._decision('YES', 0.9)) as call, \
                unittest.mock.patch.object(serve, '_jev_choice',
                                           return_value=('yes', 0.9, 0.0)):
            verified, conf, note = serve._verify_page_state(
                'the export page', {'url': 'http://x/export',
                                    'title': 'Exports',
                                    'text': 'download ready'})
        self.assertTrue(verified)
        self.assertEqual(conf, 0.9)
        self.assertIsNone(note)
        # criteria sent as a RECORD (typed decisions endpoint), not a list
        qs = call.call_args[0][2]
        self.assertEqual(qs['choice']['criteria'],
                         {'yes': 'the page state matches the expectation',
                          'no': 'the page state does not match the '
                                'expectation'})
        self.assertIn('the export page',
                      qs['choice']['instructions'])

    def test_no_verdict(self):
        # The decisions call MUST be mocked: on CI it reaches the real
        # OpenRouter endpoint and 401s into the soft-failure path.
        with unittest.mock.patch.object(serve, '_jev_model',
                                        return_value='m'), \
                unittest.mock.patch.object(
                    serve, '_call_openrouter_decision_sync',
                    return_value={}), \
                unittest.mock.patch.object(
                    serve, '_jev_choice',
                    return_value=('no', 0.7, 0.0)):
            verified, conf, note = serve._verify_page_state(
                'nothing', {'url': 'http://x'})
        self.assertFalse(verified)
        self.assertEqual(conf, 0.7)
        self.assertIsNone(note)

    def test_unrecognized_verdict(self):
        with unittest.mock.patch.object(serve, '_jev_model',
                                        return_value='m'), \
                unittest.mock.patch.object(
                    serve, '_call_openrouter_decision_sync',
                    return_value={}), \
                unittest.mock.patch.object(
                    serve, '_jev_choice',
                    return_value=('maybe', 0.3, 0.0)):
            verified, conf, note = serve._verify_page_state(
                'x', {})
        self.assertIsNone(verified)
        self.assertIn('unrecognized verdict', note)

    def test_model_failure_is_soft(self):
        with unittest.mock.patch.object(serve, '_jev_model',
                                        side_effect=RuntimeError('dead')):
            verified, conf, note = serve._verify_page_state('x', {})
        self.assertIsNone(verified)
        self.assertIsNone(conf)
        self.assertIn('verify check failed', note)


class SessionHelpers(unittest.TestCase):
    def test_sandbox_id_generation_and_validation(self):
        with unittest.mock.patch.object(serve, '_village_sandbox_id',
                                        side_effect=lambda aid, sid: sid):
            sid = serve._browser_session_sandbox_id('theo', None)
            self.assertTrue(sid.startswith('sandbox-'))
            self.assertEqual(serve._browser_session_sandbox_id(
                'theo', 'sandbox-abc12345'), 'sandbox-abc12345')
            with self.assertRaises(ValueError):
                serve._browser_session_sandbox_id('theo', 'bad id!')

    def test_proxy_url_delegate(self):
        with unittest.mock.patch.object(
                serve, '_proxy_url_for_sandbox',
                return_value='http://proxy:8080'):
            self.assertEqual(serve._browser_session_proxy_url(),
                             'http://proxy:8080')


class SessionEndpoints(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(serve.app)
        self._sess = unittest.mock.patch.object(
            serve, '_require_player_session', return_value=True)
        self._sess.start()
        self.addCleanup(self._sess.stop)
        # The login middleware gates these paths before the handler runs.
        self._mid = unittest.mock.patch.object(serve, 'verify_session',
                                               return_value=True)
        self._mid.start()
        self.addCleanup(self._mid.stop)

    def _unauth(self):
        p = unittest.mock.patch.object(serve, '_require_player_session',
                                       return_value=False)
        p.start()
        self.addCleanup(p.stop)

    def test_list_requires_player_session(self):
        self._unauth()
        res = self.client.get('/api/browser-session/list')
        self.assertEqual(res.status_code, 401)

    def test_list_returns_sessions(self):
        with unittest.mock.patch.object(
                serve.browser_session, 'list_sessions',
                return_value=[{'id': 's1'}]):
            res = self.client.get('/api/browser-session/list')
        self.assertEqual(res.json()['sessions'], [{'id': 's1'}])

    def test_start_gates_execution(self):
        with unittest.mock.patch.object(serve, 'EXECUTION_ENABLED',
                                        False):
            res = self.client.post('/api/browser-session/start', json={})
        self.assertEqual(res.status_code, 403)

    def test_start_happy(self):
        # start(agent_id, *, sandbox_dir, profile_dir, ...) is wired from
        # the request body; networking is ensured first.
        with unittest.mock.patch.object(
                serve, 'ensure_sandbox_networking'), \
                unittest.mock.patch.object(serve, '_sandbox_dir_for',
                                           return_value='/tmp/sb'), \
                unittest.mock.patch.object(
                    serve, '_browser_profile_dir',
                    return_value='/tmp/prof'), \
                unittest.mock.patch.object(
                    serve.browser_session, 'start',
                    return_value={'id': 's2'}) as start:
            res = self.client.post('/api/browser-session/start',
                                   json={'agentId': 'theo',
                                         'sandboxId': 'sandbox-abc12345'})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue(res.json()['ok'])
        self.assertEqual(res.json()['session']['id'], 's2')
        self.assertEqual(start.call_args[0][0], 'theo')
        self.assertEqual(start.call_args[1]['sandbox_dir'], '/tmp/sb')
