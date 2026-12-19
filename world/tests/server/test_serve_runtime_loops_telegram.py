"""Coverage-gap tests for serve.py -- Cluster A.

Covers the log-pruning/backup/idle loops, model-tier refresh loop, JEV
auto-failover, spend accounting helpers, forecast/bank views,
social/refinement/escalation digest loggers, fernet/secret helpers, external
account-balance calls (_treg_call, _digitalocean_account_balance,
_pixellab_call, _google_call, _github_call), telegram poll/api, health check
loop, tier-gate decider default, escalation/peer-review loops, _lifespan,
director backfill/chain/teams-in-db helpers, credential helpers, and
server-secret/device-key helpers.

Run: COVERAGE_FILE=/tmp/cov_gap_A.coverage python3 -m coverage run --source=serve tests/test_serve_gap_A.py
"""
import asyncio
import contextlib
import datetime
import json
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
import unittest.mock
import urllib.error

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import serve

_REAL_SLEEP = asyncio.sleep

_MODULE_TMP_DIR = None
_MODULE_PATCHER = None


def setUpModule():
    global _MODULE_TMP_DIR, _MODULE_PATCHER
    _MODULE_TMP_DIR = tempfile.mkdtemp(prefix='think-tank-serve-gap-')
    # Every module-level path constant derived from THINK_TANK_DIR must be
    # repointed too: they are computed AT IMPORT, so patching THINK_TANK_DIR
    # alone leaves them pointing at the real repo root and any test that hits a
    # write path pollutes it. That is exactly how the `e1` fixture
    # ({"kind": "routine", "question": "q?", "askCount": MAX}) escaped
    # test_stops_at_ask_cap into the live escalations.json on 2026-10-04 and sat
    # there as an unresolvable "routine x1" until 2026-10-13 -- the other test
    # modules already patch ESCALATIONS_PATH for this reason (test_browse_
    # allowlist.py, test_failure_ledger.py, test_serve_gap_E.py).
    _MODULE_PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_MODULE_TMP_DIR, 'test.db'),
        THINK_TANK_DIR=_MODULE_TMP_DIR,
        AGENTS_DIR=os.path.join(_MODULE_TMP_DIR, 'agents'),
        LIBRARY_DIR=os.path.join(_MODULE_TMP_DIR, 'library'),
        PASSPORT_PATH=os.path.join(_MODULE_TMP_DIR, 'library', '.passport.json'),
        ESCALATIONS_PATH=os.path.join(_MODULE_TMP_DIR, 'escalations.json'),
        FAILURES_PATH=os.path.join(_MODULE_TMP_DIR, 'failures.json'),
        RULE_PROPOSALS_PATH=os.path.join(_MODULE_TMP_DIR, 'rule_proposals.json'),
        SUCCESSES_PATH=os.path.join(_MODULE_TMP_DIR, 'successes.json'),
        SUCCESS_PROPOSALS_PATH=os.path.join(_MODULE_TMP_DIR, 'success_proposals.json'),
        BROWSE_TRAIL_PATH=os.path.join(_MODULE_TMP_DIR, 'browse_trail.json'),
        LIBRARY_USAGE_PATH=os.path.join(_MODULE_TMP_DIR, 'library_usage.json'),
        COLAB_STANDBY_ENABLED=False,
    )
    _MODULE_PATCHER.start()
    serve.init_db()


def tearDownModule():
    _MODULE_PATCHER.stop()
    shutil.rmtree(_MODULE_TMP_DIR, ignore_errors=True)


class _FakeResp:
    """Minimal stand-in for urllib response objects (supports `with` + read())."""

    def __init__(self, payload):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._payload.encode('utf-8')


class _FakeCounter:
    """Thread-safety-free stand-in for serve._thread_safe_counter."""

    def __init__(self):
        self._vals = {}

    def bump(self, key):
        self._vals[key] = self._vals.get(key, 0) + 1

    def reset(self, key):
        self._vals.pop(key, None)

    def get(self, key):
        return self._vals.get(key, 0)


async def _completed(value):
    return value


def _http_error(code, reason='err'):
    err = urllib.error.HTTPError('http://example.invalid', code, reason, {}, None)
    err.read = lambda: b'error detail'
    return err
class TelegramApiSync(unittest.TestCase):
    def test_success_returns_result(self):
        body = json.dumps({'ok': True, 'result': {'update_id': 1}})
        with unittest.mock.patch.object(serve, 'TELEGRAM_BOT_TOKEN', 'tok'), \
             unittest.mock.patch.object(serve.urllib.request, 'urlopen', return_value=_FakeResp(body)):
            self.assertEqual(serve._telegram_api_sync('getUpdates', {}), {'update_id': 1})

    def test_not_ok_returns_none(self):
        body = json.dumps({'ok': False, 'description': 'x'})
        with unittest.mock.patch.object(serve, 'TELEGRAM_BOT_TOKEN', 'tok'), \
             unittest.mock.patch.object(serve.urllib.request, 'urlopen', return_value=_FakeResp(body)):
            self.assertIsNone(serve._telegram_api_sync('getUpdates', {}))

    def test_409_raises_conflict_error(self):
        with unittest.mock.patch.object(serve, 'TELEGRAM_BOT_TOKEN', 'tok'), \
             unittest.mock.patch.object(serve.urllib.request, 'urlopen', side_effect=_http_error(409)):
            with self.assertRaises(serve._TelegramConflictError):
                serve._telegram_api_sync('getUpdates', {})

    def test_http_error_fails_closed(self):
        with unittest.mock.patch.object(serve, 'TELEGRAM_BOT_TOKEN', 'tok'), \
             unittest.mock.patch.object(serve.urllib.request, 'urlopen', side_effect=_http_error(500)):
            self.assertIsNone(serve._telegram_api_sync('getUpdates', {}))

    def test_generic_error_fails_closed(self):
        with unittest.mock.patch.object(serve, 'TELEGRAM_BOT_TOKEN', 'tok'), \
             unittest.mock.patch.object(serve.urllib.request, 'urlopen',
                                        side_effect=ConnectionError('no')):
            self.assertIsNone(serve._telegram_api_sync('getUpdates', {}))

    def test_send_message_success_logs_one_audit_row(self):
        body = json.dumps({'ok': True, 'result': {'message_id': 7}})
        rows = []
        with unittest.mock.patch.object(serve, 'TELEGRAM_BOT_TOKEN', 'tok'), \
             unittest.mock.patch.object(serve.urllib.request, 'urlopen',
                                        return_value=_FakeResp(body)), \
             unittest.mock.patch.object(serve, 'log_action',
                                        lambda *a, **k: rows.append((a, k))):
            self.assertEqual(serve._telegram_api_sync(
                'sendMessage', {'chat_id': '111', 'text': 'hello world'}),
                {'message_id': 7})
        self.assertEqual(len(rows), 1)
        args, kwargs = rows[0]
        self.assertEqual(args[0], '')
        self.assertEqual(args[1], 'telegram_sent')
        details = args[2]
        self.assertEqual(details['method'], 'sendMessage')
        self.assertEqual(details['chatId'], '111')
        self.assertTrue(details['ok'])
        self.assertEqual(details['preview'], 'hello world')

    def test_send_message_failure_logs_ok_false(self):
        rows = []
        with unittest.mock.patch.object(serve, 'TELEGRAM_BOT_TOKEN', 'tok'), \
             unittest.mock.patch.object(serve.urllib.request, 'urlopen',
                                        side_effect=_http_error(500)), \
             unittest.mock.patch.object(serve, 'log_action',
                                        lambda *a, **k: rows.append(a)):
            self.assertIsNone(serve._telegram_api_sync(
                'sendMessage', {'chat_id': '111', 'text': 'x'}))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], 'telegram_sent')
        self.assertFalse(rows[0][2]['ok'])

    def test_polling_and_setup_never_log(self):
        # A clean streak (no prior failures) must stay silent: a healthy poll
        # and setMyCommands log nothing at all. (The streak state is module-
        # level; reset it so failure-path tests elsewhere in this class do
        # not leak a recovery row into this assertion.)
        serve._TG_POLL_FAIL_STATE['consecutive'] = 0
        body = json.dumps({'ok': True, 'result': []})
        calls = []
        with unittest.mock.patch.object(serve, 'TELEGRAM_BOT_TOKEN', 'tok'), \
             unittest.mock.patch.object(serve.urllib.request, 'urlopen',
                                        return_value=_FakeResp(body)), \
             unittest.mock.patch.object(serve, 'log_action',
                                        lambda *a, **k: calls.append(a)):
            self.assertEqual(serve._telegram_api_sync('getUpdates', {}), [])
            serve._telegram_api_sync('setMyCommands', {'commands': []})
        self.assertEqual(calls, [])
        self.assertEqual(serve._TG_POLL_FAIL_STATE['consecutive'], 0)

    def test_poll_failure_streak_logs_transitions_only(self):
        # Incident visibility (2026-11-17): a getUpdates failure streak logs
        # telegram_poll_failed on the FIRST failure only, and exactly one
        # telegram_poll_recovered when the streak ends. Every 10th failure
        # also re-logs, so a long outage keeps a heartbeat without one row
        # per poll. This is the contract the alert digest relies on
        # (telegram_poll_failed / telegram_poll_recovered are in the
        # internal-signal list).
        serve._TG_POLL_FAIL_STATE['consecutive'] = 0
        rows = []
        with unittest.mock.patch.object(serve, 'TELEGRAM_BOT_TOKEN', 'tok'), \
             unittest.mock.patch.object(serve.urllib.request, 'urlopen',
                                        side_effect=ConnectionError('no')), \
             unittest.mock.patch.object(serve, 'log_action',
                                        lambda *a, **k: rows.append(a)):
            self.assertIsNone(serve._telegram_api_sync('getUpdates', {}))
            self.assertIsNone(serve._telegram_api_sync('getUpdates', {}))
            self.assertEqual(len(rows), 1)  # first failure only
            self.assertEqual(rows[0][1], 'telegram_poll_failed')
            self.assertEqual(rows[0][2]['consecutive'], 1)
        with unittest.mock.patch.object(serve, 'TELEGRAM_BOT_TOKEN', 'tok'), \
             unittest.mock.patch.object(serve.urllib.request, 'urlopen',
                                        return_value=_FakeResp(
                                            json.dumps({'ok': True, 'result': []}))), \
             unittest.mock.patch.object(serve, 'log_action',
                                        lambda *a, **k: rows.append(a)):
            self.assertEqual(serve._telegram_api_sync('getUpdates', {}), [])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][1], 'telegram_poll_recovered')
        self.assertEqual(rows[1][2]['afterFailures'], 2)
        self.assertEqual(serve._TG_POLL_FAIL_STATE['consecutive'], 0)

    def test_send_photo_logs_caption(self):
        body = json.dumps({'ok': True, 'result': {'message_id': 9}})
        rows = []
        with unittest.mock.patch.object(serve, 'TELEGRAM_BOT_TOKEN', 'tok'), \
             unittest.mock.patch.object(serve.urllib.request, 'urlopen',
                                        return_value=_FakeResp(body)), \
             unittest.mock.patch.object(serve, 'log_action',
                                        lambda *a, **k: rows.append(a)):
            serve._telegram_api_sync(
                'sendPhoto', {'chat_id': '111', 'caption': 'the shot'})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], 'telegram_sent')
        self.assertEqual(rows[0][2]['preview'], 'the shot')


class TelegramPollLoop(unittest.TestCase):
    def test_processes_updates_then_handles_conflict(self):
        updates = [
            {'update_id': 1, 'message': {'chat': {'id': '111'}, 'text': 'hi'}},
            {'update_id': 2, 'message': {'chat': {'id': '222'}, 'text': 'ignored'}},
        ]
        with unittest.mock.patch.object(serve, '_telegram_process_update',
                                        new=unittest.mock.AsyncMock(side_effect=[('111', 'hello back'), None])) as proc, \
             unittest.mock.patch.object(serve.asyncio, 'to_thread',
                                        side_effect=[{'ok': True}, updates, {'ok': True},
                                                     serve._TelegramConflictError('another poller')]) as to_thread, \
             unittest.mock.patch.object(serve.asyncio, 'sleep', side_effect=[asyncio.CancelledError()]):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(serve._telegram_poll_loop())
        self.assertEqual(proc.await_count, 2)
        self.assertEqual(to_thread.call_count, 4)

    def test_tolerates_generic_loop_errors(self):
        with unittest.mock.patch.object(serve.asyncio, 'to_thread',
                                        side_effect=[{'ok': True}, RuntimeError('blip')]), \
             unittest.mock.patch.object(serve.asyncio, 'sleep', side_effect=[asyncio.CancelledError()]):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(serve._telegram_poll_loop())

    def test_failed_poll_backs_off_before_retrying(self):
        # 2026-12-09: a failed getUpdates call (the API wrapper swallows
        # 429/5xx/network errors into a None return) must back off with an
        # escalating sleep instead of spinning with no delay at all. The
        # 01:11 upstream outage produced one 429 then 8 straight 502 calls
        # in 3 seconds because the old loop only slept on raised exceptions.
        with unittest.mock.patch.object(
                serve.asyncio, 'to_thread',
                side_effect=[{'ok': True}, None, None,
                             serve._TelegramConflictError('another poller')]), \
             unittest.mock.patch.object(
                serve.asyncio, 'sleep',
                side_effect=[5, 10, asyncio.CancelledError()]) as sleep_mock:
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(serve._telegram_poll_loop())
        # Two failed polls: 5s then 10s (doubling), then the 409 handler's
        # own full-window 60s backoff. No zero-delay spin.
        self.assertEqual([c.args[0] for c in sleep_mock.call_args_list],
                         [5, 10, 60])


class HealthCheckLoop(unittest.TestCase):
    def test_runs_pipeline(self):
        snapshot = {'alerts': []}
        with unittest.mock.patch.object(serve.asyncio, 'to_thread',
                                        side_effect=[snapshot, [], None, None]), \
             unittest.mock.patch.object(serve.asyncio, 'sleep', side_effect=[asyncio.CancelledError()]):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(serve._health_check_loop())

    def test_tolerates_loop_errors(self):
        with unittest.mock.patch.object(serve.asyncio, 'to_thread',
                                        side_effect=[RuntimeError('boom')]), \
             unittest.mock.patch.object(serve.asyncio, 'sleep', side_effect=[asyncio.CancelledError()]):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(serve._health_check_loop())




class TelegramOperatorWake(unittest.TestCase):
    """An allowlisted operator Telegram message must reset the idle clock and
    wake a dormant tank exactly like the HTTP middleware does -- otherwise an
    operator chatting via Telegram can never wake the tank, and a dormant
    tank never sees their idle streak reset (2026-10-30 Tier-0 drill finding)."""

    def test_wake_resets_timer_and_flips_dormancy(self):
        serve._LAST_REQUEST_TIME = 1000.0
        flips = []
        with unittest.mock.patch.object(serve, '_set_dormant',
                                        side_effect=lambda v: flips.append(v)), \
             unittest.mock.patch.object(serve, '_dormant', return_value=True), \
             unittest.mock.patch.object(serve.time, 'time', return_value=5000.0):
            self.assertTrue(serve._telegram_operator_wake())
        self.assertEqual(serve._LAST_REQUEST_TIME, 5000.0)
        self.assertEqual(flips, [False])

    def test_wake_when_already_awake_only_resets_timer(self):
        serve._LAST_REQUEST_TIME = 1000.0
        flips = []
        with unittest.mock.patch.object(serve, '_set_dormant',
                                        side_effect=lambda v: flips.append(v)), \
             unittest.mock.patch.object(serve, '_dormant', return_value=False), \
             unittest.mock.patch.object(serve.time, 'time', return_value=5000.0):
            self.assertTrue(serve._telegram_operator_wake())
        self.assertEqual(serve._LAST_REQUEST_TIME, 5000.0)
        self.assertEqual(flips, [], 'awake tank must not flip dormancy again')

    def test_allowlisted_message_triggers_wake(self):
        async def run():
            with unittest.mock.patch.object(serve, 'TELEGRAM_ALLOWED_CHAT_IDS',
                                            frozenset({'111'})), \
                 unittest.mock.patch.object(serve, '_telegram_operator_wake',
                                            return_value=True) as wake, \
                 unittest.mock.patch.object(serve, '_telegram_operator_command',
                                            side_effect=AsyncReturn(None)):
                outcome = await serve._telegram_process_update(
                    {'message': {'chat': {'id': 111}, 'text': 'status'}})
            return outcome, wake
        outcome, wake = asyncio.run(run())
        self.assertIsNotNone(outcome)
        wake.assert_called_once()

    def test_non_allowlisted_message_never_wakes(self):
        async def run():
            with unittest.mock.patch.object(serve, 'TELEGRAM_ALLOWED_CHAT_IDS',
                                            frozenset({'111'})), \
                 unittest.mock.patch.object(serve, '_telegram_operator_wake',
                                            return_value=True) as wake:
                outcome = await serve._telegram_process_update(
                    {'message': {'chat': {'id': 999}, 'text': 'hi'}})
            return outcome, wake
        outcome, wake = asyncio.run(run())
        self.assertIsNone(outcome)
        wake.assert_not_called()


class AsyncReturn:
    """Awaitable that resolves to value -- for patching async callees."""

    def __init__(self, value):
        self._value = value

    def __call__(self, *args, **kwargs):
        fut = asyncio.get_event_loop().create_future()
        fut.set_result(self._value)
        return fut


class TelegramMediaIntake(unittest.TestCase):
    """Photo/document intake (2026-11-21): the bridge used to silently drop
    every non-text message. An operator-sent image must download into
    world/telegram-media/ and come back as a text path the operator can
    reference. Same allowlist as text; largest photo size wins."""

    def _photo_update(self, chat_id=123, sizes=None, document=None):
        message = {'chat': {'id': chat_id}}
        if sizes:
            message['photo'] = sizes
        if document:
            message['document'] = document
        return {'update_id': 1, 'message': message}

    def test_photo_from_allowed_chat_picks_largest_and_replies_with_path(self):
        sizes = [
            {'file_id': 'small', 'file_size': 100},
            {'file_id': 'large', 'file_size': 9000},
        ]
        with unittest.mock.patch.object(serve, 'TELEGRAM_ALLOWED_CHAT_IDS',
                                        frozenset({'123'})), \
                unittest.mock.patch.object(
                    serve, '_telegram_save_media_sync',
                    return_value='Image saved to telegram-media/tg-x.jpg') as save:
            result = asyncio.run(serve._telegram_process_update(
                self._photo_update(chat_id='123', sizes=sizes)))
        save.assert_called_once_with('large')
        self.assertIn('Image saved', result[1])
        self.assertEqual(result[0], '123')

    def test_photo_from_unknown_chat_is_ignored(self):
        with unittest.mock.patch.object(serve, 'TELEGRAM_ALLOWED_CHAT_IDS',
                                        frozenset({'123'})):
            result = asyncio.run(serve._telegram_process_update(
                self._photo_update(chat_id='999', sizes=[{'file_id': 'x'}])))
        self.assertIsNone(result)

    def test_document_file_id_is_taken(self):
        with unittest.mock.patch.object(serve, 'TELEGRAM_ALLOWED_CHAT_IDS',
                                        frozenset({'123'})), \
                unittest.mock.patch.object(
                    serve, '_telegram_save_media_sync',
                    return_value='saved doc') as save:
            result = asyncio.run(serve._telegram_process_update(
                self._photo_update(
                    document={'file_id': 'doc1', 'file_name': 'r.png'})))
        save.assert_called_once_with('doc1')
        self.assertEqual(result[1], 'saved doc')

    def test_save_media_sync_downloads_trims_and_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            media_dir = os.path.join(tmp, 'telegram-media')
            os.makedirs(media_dir)
            for i in range(55):
                with open(os.path.join(media_dir, f'tg-old-{i:03d}.jpg'), 'wb') as fh:
                    fh.write(b'x')
            class _Resp:
                def read(self, n=-1):
                    return b'PNGDATA'
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return False
            fetched = {}
            def fake_api(method, params=None, timeout=30):
                fetched['file_id'] = (params or {}).get('file_id')
                return {'file_path': 'photos/report.jpg'}
            def fake_urlopen(req, timeout=60):
                return _Resp()
            with unittest.mock.patch.object(serve.config, 'ROOT', tmp), \
                    unittest.mock.patch.object(serve, '_telegram_api_sync',
                                               side_effect=fake_api), \
                    unittest.mock.patch('urllib.request.urlopen',
                                        side_effect=fake_urlopen):
                reply = serve._telegram_save_media_sync('fid-1')
            self.assertIn('tg-', reply)
            self.assertIn('7 bytes', reply)
            self.assertEqual(fetched['file_id'], 'fid-1')
            names = sorted(os.listdir(media_dir))
            self.assertEqual(len(names), 50, 'oldest files must be trimmed to 50')
            # The just-written file (newest mtime) must SURVIVE the trim.
            self.assertTrue(any(n.startswith('tg-2') for n in names),
                            f'new file must survive: {names[:5]}')
            self.assertIn('tg-old-054.jpg', names)
            self.assertNotIn('tg-old-000.jpg', names)

    def test_save_media_sync_failure_returns_soft_reply(self):
        with unittest.mock.patch.object(serve, '_telegram_api_sync',
                                        return_value=None):
            reply = serve._telegram_save_media_sync('fid-2')
        self.assertIn('could not fetch', reply.lower())
        self.assertIn('telegram', reply.lower())
