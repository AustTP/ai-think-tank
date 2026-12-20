"""Full-path tests for serve_parts/431_pair_service.py: pairing threads,
handoff extraction + mail fan-out, and the auth surface. Hermetic: the
service-local sqlite is redirected, the model loopback and mail calls are
mocked, and the agent key is stubbed."""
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
    _TMP = tempfile.mkdtemp(prefix='tt-pair-')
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


def _client(session=False, pair_key=None):
    with unittest.mock.patch.object(serve, 'verify_session',
                                    return_value=session):
        c = TestClient(serve.app)
        headers = {'X-Pair-Key': pair_key} if pair_key else {}
        yield c, headers


class KeyGate(unittest.TestCase):
    def _request(self, key=None):
        req = unittest.mock.MagicMock()
        req.headers = {'X-Pair-Key': key} if key else {}
        req.cookies = {}
        return req

    def test_player_session_passes(self):
        with unittest.mock.patch.object(serve, 'verify_session',
                                        return_value=True):
            self.assertEqual(serve._pair_key_ok(self._request()), 'player')

    def test_no_key_no_session(self):
        with unittest.mock.patch.object(serve, 'verify_session',
                                        return_value=False):
            self.assertIsNone(serve._pair_key_ok(self._request()))

    def test_pair_key_configured_and_matching(self):
        with unittest.mock.patch.object(serve, 'verify_session',
                                        return_value=False), \
                unittest.mock.patch.object(
                    serve, '_load_env', return_value={'PAIR_KEY': 'sek'}):
            self.assertEqual(serve._pair_key_ok(self._request('sek')),
                             'player')

    def test_pair_key_wrong_is_refused(self):
        with unittest.mock.patch.object(serve, 'verify_session',
                                        return_value=False), \
                unittest.mock.patch.object(
                    serve, '_load_env', return_value={'PAIR_KEY': 'sek'}):
            self.assertIsNone(serve._pair_key_ok(self._request('nope')))

    def test_pair_key_unconfigured_fails_closed(self):
        with unittest.mock.patch.object(serve, 'verify_session',
                                        return_value=False), \
                unittest.mock.patch.object(
                    serve, '_load_env', return_value={}):
            self.assertIsNone(serve._pair_key_ok(self._request('sek')))


class ModelPick(unittest.TestCase):
    def _tiers(self, low, mid):
        with serve._pair_db() as conn:
            conn.execute('DELETE FROM model_tiers')
            for band, slug in (('low', low), ('mid', mid)):
                if slug is not None:
                    conn.execute(
                        'INSERT INTO model_tiers (band, slug, name,'
                        ' price_per_m, chosen_at) VALUES (?, ?, ?, 0, 0)',
                        (band, slug, band))

    def test_paid_low_slug_wins(self):
        self._tiers('paid-small', 'paid-mid')
        self.assertEqual(serve._pair_chat_model(), 'paid-small')

    def test_overlay_low_falls_to_paid_mid(self):
        self._tiers('@freepool:low:x', 'paid-mid')
        self.assertEqual(serve._pair_chat_model(), 'paid-mid')

    def test_no_tiers_falls_back_to_band_name(self):
        self._tiers(None, None)
        self.assertEqual(serve._pair_chat_model(), 'low')


class ReplyAndHandoff(unittest.TestCase):
    def test_model_reply_success(self):
        with unittest.mock.patch.object(
                serve, '_http_json',
                return_value={'reply': ' hi ', 'ok': True}), \
                unittest.mock.patch.object(
                    serve, 'get_or_create_agent_key',
                    return_value='agent-key'):
            reply, err = serve._pair_model_reply('t1', 'hello')
        self.assertEqual(reply, 'hi')
        self.assertIsNone(err)

    def test_model_reply_error_dict(self):
        with unittest.mock.patch.object(
                serve, '_http_json',
                return_value={'error': 'upstream down'}):
            reply, err = serve._pair_model_reply('t1', 'hello')
        self.assertIsNone(reply)
        self.assertEqual(err, 'upstream down')

    def test_model_reply_non_dict(self):
        with unittest.mock.patch.object(serve, '_http_json',
                                        return_value='garbage'):
            reply, err = serve._pair_model_reply('t1', 'hello')
        self.assertIsNone(reply)
        self.assertEqual(err, 'garbage')

    def test_handoff_mail_ok(self):
        with unittest.mock.patch.object(
                serve, '_http_json', return_value={'ok': True}), \
                unittest.mock.patch.object(
                    serve, 'get_or_create_agent_key',
                    return_value='agent-key'):
            ok, err = serve._pair_send_handoff('build the thing')
        self.assertTrue(ok)
        self.assertIsNone(err)

    def test_handoff_mail_failure(self):
        with unittest.mock.patch.object(
                serve, '_http_json', return_value={'error': 'no route'}), \
                unittest.mock.patch.object(
                    serve, 'get_or_create_agent_key',
                    return_value='agent-key'):
            ok, err = serve._pair_send_handoff('build the thing')
        self.assertFalse(ok)
        self.assertIn('no route', err)

    def test_handoff_mail_non_dict(self):
        with unittest.mock.patch.object(serve, '_http_json',
                                        return_value=None), \
                unittest.mock.patch.object(
                    serve, 'get_or_create_agent_key',
                    return_value='agent-key'):
            ok, err = serve._pair_send_handoff('build the thing')
        self.assertFalse(ok)
        self.assertTrue(err)


class Endpoints(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(serve.app)
        self._sess = unittest.mock.patch.object(
            serve, 'verify_session', return_value=True)
        self._sess.start()
        self.addCleanup(self._sess.stop)
        with serve._db() as conn:
            for t in ('pair_threads', 'pair_messages'):
                conn.execute(f'DELETE FROM {t}')

    def test_message_requires_auth(self):
        with unittest.mock.patch.object(serve, 'verify_session',
                                        return_value=False):
            res = self.client.post('/api/pair/message', json={'text': 'hi'})
        self.assertEqual(res.status_code, 401)

    def test_message_validates_text(self):
        res = self.client.post('/api/pair/message', json={})
        self.assertEqual(res.status_code, 400)
        res = self.client.post('/api/pair/message', json={'text': '   '})
        self.assertEqual(res.status_code, 400)

    def test_message_unknown_thread_404(self):
        res = self.client.post('/api/pair/message',
                               json={'text': 'hi', 'threadId': 'ghost'})
        self.assertEqual(res.status_code, 404)

    def test_message_creates_thread_and_replies(self):
        with unittest.mock.patch.object(
                serve, '_pair_model_reply',
                return_value=('Here is my take.', None)), \
                unittest.mock.patch.object(serve, '_pair_agent_key',
                                           return_value='k'):
            res = self.client.post('/api/pair/message',
                                   json={'text': 'How do we build it?'})
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertTrue(body['ok'])
        tid = body['threadId']
        self.assertTrue(tid.startswith('pair-'))
        self.assertEqual(body['reply'], 'Here is my take.')
        self.assertIsNone(body['handoff'])

    def test_message_extracts_handoff_and_mails(self):
        mailed = []

        def fake_reply(tid, text):
            mailed.append(tid)
            return ('Sounds good.\nHANDOFF: Build the export tool', None)

        with unittest.mock.patch.object(serve, '_pair_model_reply',
                                        side_effect=fake_reply), \
                unittest.mock.patch.object(
                    serve, '_pair_send_handoff',
                    return_value=(True, None)) as send, \
                unittest.mock.patch.object(serve, '_pair_agent_key',
                                           return_value='k'):
            res = self.client.post('/api/pair/message',
                                   json={'text': 'do the thing'})
        body = res.json()
        self.assertEqual(body['reply'], 'Sounds good.')
        self.assertTrue(body['handoff']['mailed'])
        self.assertEqual(body['handoff']['to'], 'ruth')
        self.assertEqual(body['handoff']['request'], 'Build the export tool')
        send.assert_called_once()
        rows = serve._pair_db() and None
        with serve._pair_db() as conn:
            agent_rows = conn.execute(
                "SELECT handoff_request, handoff_mailed FROM pair_messages"
                " WHERE role = 'agent'").fetchall()
        self.assertEqual(len(agent_rows), 1)
        self.assertEqual(agent_rows[0]['handoff_request'],
                         'Build the export tool')
        self.assertEqual(agent_rows[0]['handoff_mailed'], 1)

    def test_message_handoff_mail_failure_recorded(self):
        def fake_reply(tid, text):
            return ('HANDOFF: Build it', None)

        with unittest.mock.patch.object(serve, '_pair_model_reply',
                                        side_effect=fake_reply), \
                unittest.mock.patch.object(
                    serve, '_pair_send_handoff',
                    return_value=(False, 'mail down')), \
                unittest.mock.patch.object(serve, '_pair_agent_key',
                                           return_value='k'):
            res = self.client.post('/api/pair/message', json={'text': 'go'})
        handoff = res.json()['handoff']
        self.assertFalse(handoff['mailed'])
        self.assertEqual(handoff['error'], 'mail down')

    def test_message_model_error_keeps_player_text(self):
        with unittest.mock.patch.object(
                serve, '_pair_model_reply',
                return_value=(None, 'upstream down')):
            res = self.client.post('/api/pair/message', json={'text': 'hi'})
        body = res.json()
        self.assertTrue(body['ok'])
        self.assertIn('model error', body['reply'])
        self.assertEqual(body['modelError'], 'upstream down')
        with serve._pair_db() as conn:
            roles = [r['role'] for r in conn.execute(
                'SELECT role FROM pair_messages ORDER BY ts')]
        self.assertEqual(roles, ['player'])

    def test_history_and_threads(self):
        with unittest.mock.patch.object(
                serve, '_pair_model_reply', return_value=('fine', None)):
            tid = self.client.post('/api/pair/message',
                                   json={'text': 'hi'}).json()['threadId']
        res = self.client.get(f'/api/pair/history?threadId={tid}')
        body = res.json()
        self.assertTrue(body['ok'])
        self.assertEqual(body['title'], 'hi'[:60])
        self.assertEqual([m['role'] for m in body['messages']],
                         ['player', 'agent'])
        res = self.client.get('/api/pair/threads')
        threads = res.json()['threads']
        self.assertEqual(threads[0]['id'], tid)

    def test_history_validations(self):
        res = self.client.get('/api/pair/history')
        self.assertEqual(res.status_code, 400)
        res = self.client.get('/api/pair/history?threadId=ghost')
        self.assertEqual(res.status_code, 404)

    def test_threads_requires_auth(self):
        with unittest.mock.patch.object(serve, 'verify_session',
                                        return_value=False):
            res = self.client.get('/api/pair/threads')
        self.assertEqual(res.status_code, 401)
