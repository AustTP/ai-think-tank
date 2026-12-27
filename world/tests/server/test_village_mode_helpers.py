"""Village-mode helper tests (serve_parts/105_village_mode.py) without
enabling VILLAGE_MODE: heartbeat payloads, due-visitor scans, the
return-firing loop body, and inbox delivery, all against a temp DB with
the parent HTTP surface mocked."""
import asyncio
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-villagemode-')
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


class HeartbeatAgents(unittest.TestCase):
    def test_shape_from_roster_and_state(self):
        state = {
            'agentRoster': [
                {'id': 'theo', 'name': 'Theo', 'role': 'worker'},
                {'id': 'ghostless'},
                'not-a-dict',
                {'id': '', 'name': 'x'},
            ],
            'agents': {'theo': {'inRoom': 'pressoffice'}},
        }
        with unittest.mock.patch.object(serve, 'get_state_from_db',
                                        return_value=state):
            out = serve._village_heartbeat_agents()
        # Any roster dict with an id ships; missing agent state falls back
        # to the id for name and empty room.
        self.assertEqual(out, [
            {'id': 'theo', 'name': 'Theo', 'role': 'worker',
             'room': 'pressoffice'},
            {'id': 'ghostless', 'name': 'ghostless', 'role': '', 'room': ''},
        ])

    def test_failure_returns_empty(self):
        with unittest.mock.patch.object(
                serve, 'get_state_from_db', side_effect=RuntimeError('x')):
            self.assertEqual(serve._village_heartbeat_agents(), [])


class HeartbeatPayload(unittest.TestCase):
    def _seed(self, blob_tasks, live_tasks=(), alerts=0):
        with serve._db() as conn:
            conn.execute('DELETE FROM kv_state')
            if blob_tasks is not None:
                conn.execute(
                    'INSERT INTO kv_state (id, blob, updated_at)'
                    ' VALUES (1, ?, ?)',
                    (json.dumps({'tasks': blob_tasks}), 1.0))
            conn.execute('DELETE FROM task_live')
            for tid, status in live_tasks:
                conn.execute(
                    'INSERT INTO task_live (id, blob, updated_at)'
                    ' VALUES (?, ?, ?)',
                    (tid, json.dumps({'status': status}), 1.0))
            with unittest.mock.patch.object(serve.time, 'time',
                                            return_value=2000.0):
                pass
            conn.execute('DELETE FROM health_alerts')
            for i in range(alerts):
                conn.execute(
                    'INSERT INTO health_alerts (ts, kind, detail)'
                    ' VALUES (?, ?, ?)',
                    (serve.time.time() - 3600, 'k', 'd'))

    def test_counts_open_tasks_from_live_rows(self):
        self._seed(
            {'t0': {'status': 'queued'}},
            live_tasks=[('t1', 'working'), ('t2', 'done'),
                        ('t3', 'queued')])
        with unittest.mock.patch.object(serve, 'VILLAGE_ID', 'v1'):
            payload = serve._village_heartbeat_payload()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['villageId'], 'v1')
        # blob copy t0 + live rows t1..t3; done excluded; t1,t3 open -> 3.
        self.assertEqual(payload['openTasks'], 3)
        self.assertEqual(payload['queued'], 0)
        self.assertEqual(payload['alerts24h'], 0)

    def test_no_state_row_still_ok(self):
        self._seed(None)
        payload = serve._village_heartbeat_payload()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['openTasks'], 0)

    def test_db_failure_reports_error_payload(self):
        with unittest.mock.patch.object(serve, '_db',
                                        side_effect=RuntimeError('down')):
            payload = serve._village_heartbeat_payload()
        self.assertFalse(payload['ok'])
        self.assertIn('down', payload['error'])

    def test_active_work_manifest_lists_assigned_active_cards(self):
        # 2026-12-24, the cross-village who-is-on-what feed: active
        # assigned cards ride the heartbeat as a bounded manifest.
        self._seed(
            {'t9': {'status': 'working'}},
            live_tasks=[
                ('t1', 'working'), ('t2', 'done'), ('t3', 'queued'),
                ('t4', 'needs_review'), ('t5', 'walking'),
                ('t6', 'working')])
        # Reseed t1/t4/t5/t6 with assignedTo + titles: the seed helper
        # writes bare blobs, so patch the live rows directly here.
        with serve._db() as conn:
            for tid, aid, title in [('t1', 'ben', 'Fix the pump'),
                                    ('t4', 'zoe', 'Review the brief'),
                                    ('t5', 'ada', 'Walk the plan'),
                                    ('t6', 'ben', 'Ship the patch')]:
                b = json.loads(conn.execute(
                    'SELECT blob FROM task_live WHERE id = ?',
                    (tid,)).fetchone()[0])
                b.update({'assignedTo': aid, 'title': title,
                          'taskType': 'report', 'createdAt': 1000})
                conn.execute('UPDATE task_live SET blob = ? WHERE id = ?',
                             (json.dumps(b), tid))
        with unittest.mock.patch.object(serve, 'VILLAGE_ID', 'v1'):
            payload = serve._village_heartbeat_payload()
        rows = {(r['taskId'], r['agentId']) for r in payload['work']}
        self.assertEqual(rows, {('t1', 'ben'), ('t4', 'zoe'),
                                ('t5', 'ada'), ('t6', 'ben')})
        self.assertEqual(payload['activeWorkCount'], 4)
        row = next(r for r in payload['work'] if r['taskId'] == 't1')
        self.assertEqual(row['title'], 'Fix the pump')
        self.assertEqual(row['startedAtMs'], 1000)

    def test_active_work_manifest_bounded_and_unassigned_skipped(self):
        live = [(f't{i}', 'working') for i in range(40)]
        self._seed(None, live_tasks=live)
        with serve._db() as conn:
            for i in range(40):
                conn.execute(
                    'UPDATE task_live SET blob = ? WHERE id = ?',
                    (json.dumps({'status': 'working',
                                 'assignedTo': f'a{i}',
                                 'title': f'card {i}'}), f't{i}'))
        with unittest.mock.patch.object(serve, 'VILLAGE_ID', 'v1'):
            payload = serve._village_heartbeat_payload()
        self.assertEqual(len(payload['work']), 25,
                         'bounded: 25 rows max per beat')
        self.assertEqual(payload['activeWorkCount'], 25)
        # An unassigned active card is never a manifest row.
        with serve._db() as conn:
            conn.execute(
                "INSERT INTO task_live (id, blob, updated_at)"
                " VALUES ('t-noagent', ?, 1)",
                (json.dumps({'status': 'working', 'title': 'nobody'}),))
        with unittest.mock.patch.object(serve, 'VILLAGE_ID', 'v1'):
            payload = serve._village_heartbeat_payload()
        self.assertFalse(any(r['taskId'] == 't-noagent'
                             for r in payload['work']))


class DueVisitors(unittest.TestCase):
    def test_scan_live_rows(self):
        now_ms = serve.time.time() * 1000
        with serve._db() as conn:
            conn.execute('DELETE FROM live_agent')
            for rid, ret in (('due', now_ms - 1000),
                             ('later', now_ms + 100000),
                             ('novalue', None),
                             ('junk', 'soon')):
                conn.execute(
                    'INSERT OR REPLACE INTO live_agent (id, seq, blob,'
                    ' updated_at) VALUES (?, 1, ?, 1.0)',
                    (rid, json.dumps({'_visitReturnAt': ret})))
            conn.execute(
                'INSERT OR REPLACE INTO live_agent (id, seq, blob,'
                ' updated_at) VALUES (?, 1, ?, 1.0)',
                ('badjson', '{not json'))
        self.assertEqual(serve._village_due_visitors(), ['due'])

    def test_db_failure_returns_empty(self):
        with unittest.mock.patch.object(serve, '_db',
                                        side_effect=RuntimeError('down')):
            self.assertEqual(serve._village_due_visitors(), [])


class FireReturns(unittest.TestCase):
    def setUp(self):
        with serve._db() as conn:
            conn.execute('DELETE FROM live_agent')

    def test_fires_parent_for_due_visitors(self):
        opened = []
        fake_last = {'data': None}

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{}'

        def fake_urlopen(req, *args):
            opened.append(req.full_url)
            fake_last['data'] = req.data
            return Resp()

        now_ms = serve.time.time() * 1000
        with serve._db() as conn:
            conn.execute('DELETE FROM live_agent')
            conn.execute(
                'INSERT OR REPLACE INTO live_agent (id, seq, blob,'
                ' updated_at) VALUES (?, 1, ?, 1.0)',
                ('due1', json.dumps({'_visitReturnAt': now_ms - 1})))
        with unittest.mock.patch.object(serve, 'PARENT_URL',
                                        'http://parent'), \
                unittest.mock.patch.object(serve, 'VILLAGE_ID', 'v1'), \
                unittest.mock.patch.dict(os.environ,
                                         {'THINK_TANK_PARENT_TOKEN':
                                          'tok'}), \
                unittest.mock.patch.object(urllib.request, 'urlopen',
                                           side_effect=fake_urlopen):
            asyncio.run(serve._village_fire_returns())
        self.assertEqual(len(opened), 1)
        self.assertIn('/api/villages/v1/return-visitor', opened[0])
        self.assertIn('agentId', str(fake_last['data']))

    def test_fires_at_most_three(self):
        opened = []

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, *args):
            opened.append(req.full_url)
            return Resp()

        now_ms = serve.time.time() * 1000
        with serve._db() as conn:
            conn.execute('DELETE FROM live_agent')
            for i in range(5):
                conn.execute(
                    'INSERT OR REPLACE INTO live_agent (id, seq, blob,'
                    ' updated_at) VALUES (?, 1, ?, 1.0)',
                    (f'due{i}', json.dumps({'_visitReturnAt': now_ms - 1})))
        with unittest.mock.patch.object(serve, 'PARENT_URL', 'http://p'), \
                unittest.mock.patch.object(serve, 'VILLAGE_ID', 'v1'), \
                unittest.mock.patch.object(urllib.request, 'urlopen',
                                           side_effect=fake_urlopen):
            asyncio.run(serve._village_fire_returns())
        self.assertEqual(len(opened), 3)

    def test_parent_failure_is_swallowed(self):
        with unittest.mock.patch.object(serve, 'PARENT_URL', 'http://p'), \
                unittest.mock.patch.object(serve, 'VILLAGE_ID', 'v1'), \
                unittest.mock.patch.object(urllib.request, 'urlopen',
                                           side_effect=OSError('down')):
            asyncio.run(serve._village_fire_returns())


class InboxDelivery(unittest.TestCase):
    def setUp(self):
        self.saved = []
        self._p1 = unittest.mock.patch.object(
            serve, '_state_begin', return_value={'agents': {
                'theo': {'mailbox': []},
                'ruth': {'mailbox': []}}})
        self._p2 = unittest.mock.patch.object(serve, '_state_abort')
        self._p3 = unittest.mock.patch.object(
            serve, 'save_state_to_db', side_effect=lambda s: self.saved.append(s))
        for p in (self._p1, self._p2, self._p3):
            p.start()
            self.addCleanup(p.stop)

    def test_delivers_to_known_recipients(self):
        serve._village_deliver_inbox([
            {'to': 'theo', 'kind': 'directive', 'text': 'Focus on A'},
            {'to': 'ghost', 'text': 'dropped'},
        ])
        self.assertEqual(len(self.saved), 1)
        state = self.saved[0]
        box = state['agents']['theo']['mailbox']
        self.assertEqual(len(box), 1)
        self.assertEqual(box[0]['kind'], 'directive')
        self.assertIn('Chief of staff (org): Focus on A', box[0]['text'])
        self.assertFalse(box[0]['read'])

    def test_no_items_no_save(self):
        serve._village_deliver_inbox([])
        self.assertEqual(self.saved, [])

    def test_state_begin_failure_is_silent(self):
        with unittest.mock.patch.object(
                serve, '_state_begin', return_value=None):
            serve._village_deliver_inbox([{'to': 'theo', 'text': 'x'}])
        self.assertEqual(self.saved, [])

    def test_mailbox_truncates_to_200(self):
        state = {'agents': {'theo': {'mailbox': [
            {'ts': i} for i in range(250)]}}}
        with unittest.mock.patch.object(serve, '_state_begin',
                                        return_value=state):
            serve._village_deliver_inbox([{'to': 'theo', 'text': 'x'}])
        self.assertLessEqual(len(state['agents']['theo']['mailbox']), 200)


class VillageSlimFlag(unittest.TestCase):
    """The slim village profile (2026-12-27): village mode skips the
    recurring tier sweep and the midnight score ingest (090_lifespan
    reads VILLAGE_SLIM); tiers still arrive from the one-shot boot
    backfill. The flag is env-overridable so an operator can restore the
    full profile per village without a redeploy."""

    def test_default_on_in_village_mode(self):
        self.assertTrue(serve._village_slim_flag(True))

    def test_env_zero_restores_full_profile(self):
        for raw in ('0', 'false', 'no'):
            with unittest.mock.patch.dict(
                    serve.os.environ, {'THINK_TANK_VILLAGE_SLIM': raw}):
                self.assertFalse(serve._village_slim_flag(True), raw)

    def test_env_junk_and_absent_stay_slim(self):
        self.assertTrue(serve._village_slim_flag(True))  # absent
        with unittest.mock.patch.dict(serve.os.environ,
                                      {'THINK_TANK_VILLAGE_SLIM': '1'}):
            self.assertTrue(serve._village_slim_flag(True))

    def test_parent_mode_never_slims(self):
        self.assertFalse(serve._village_slim_flag(False))
