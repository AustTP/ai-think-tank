"""Lane guard machinery tests (2026-12-20 operator wave): machinery tier
matcher, anomaly watcher (multi-family thresholds + 5-min throttle),
Fix-card send-back, deliverable-contract enforcement inside the lifter,
and the operator pause/resume/status endpoints. Hermetic: DB redirected
to a temp dir; git and the GitHub API are mocked."""
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve
from world.tests.server.test_change_lane import _J, _api_caller

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-laneguards-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
        LIBRARY_DIR=os.path.join(_TMP, 'library'),
        PASSPORT_PATH=os.path.join(_TMP, 'library', '.passport.json'),
        COLAB_STANDBY_ENABLED=False,
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


class MachineryMatcher(unittest.TestCase):
    def test_runtime_files_match(self):
        for path in ('world/server/serve.py', './world/core/db.py',
                     'requirements.txt', 'Dockerfile',
                     'docker-compose.yml', '.env', 'prod.env',
                     '.github/workflows/ci.yml', 'pytest.ini',
                     'world/agents/code_workspaces.py'):
            self.assertTrue(serve._change_lane_is_machinery([path]), path)

    def test_deliverables_do_not_match(self):
        for path in ('world/tools/report.py', 'docs/change-lane.md',
                     'world/tests/server/test_x.py', 'library/note.md',
                     'tools/ingest.py'):
            self.assertFalse(serve._change_lane_is_machinery([path]), path)

    def test_empty_and_garbage(self):
        self.assertFalse(serve._change_lane_is_machinery([]))
        self.assertFalse(serve._change_lane_is_machinery(None))
        self.assertFalse(serve._change_lane_is_machinery(['   ']))


class AnomalyWatcher(unittest.TestCase):
    def setUp(self):
        with serve._db() as conn:
            conn.execute('DELETE FROM action_log')
        serve._CHANGE_LANE_ANOM_LAST = 0.0
        self._logged = []
        self._patch = unittest.mock.patch.object(
            serve, 'log_action',
            side_effect=lambda *a, **k: self._logged.append(a))
        self._patch.start()
        self.addCleanup(self._patch.stop)

    def _seed(self, action, n, ts_offset=0.0):
        with serve._db() as conn:
            for i in range(n):
                conn.execute(
                    'INSERT INTO action_log (ts, agent_id, action, details) '
                    'VALUES (?, ?, ?, ?)',
                    (serve.time.time() - ts_offset, 'system', action,
                     '{}'))

    def test_crossed_family_logs_anomaly(self):
        self._seed('change_lane_withheld', 3)
        serve._change_lane_anomaly_check(force=True)
        rows = [a for a in self._logged if a[1] == 'change_lane_anomaly']
        self.assertEqual(len(rows), 1)
        details = rows[0][2]
        self.assertEqual(details['crossed'], ['laneFailures'])
        self.assertEqual(details['lastHourCounts']['laneFailures'], 3)

    def test_below_threshold_is_silent(self):
        self._seed('change_lane_withheld', 1)
        serve._change_lane_anomaly_check(force=True)
        self.assertEqual([a for a in self._logged
                          if a[1] == 'change_lane_anomaly'], [])

    def test_thirty_minute_dedupe(self):
        with serve._db() as conn:
            conn.execute(
                "INSERT INTO action_log (ts, agent_id, action, details) "
                "VALUES (?, ?, 'change_lane_anomaly', '{}')",
                (serve.time.time() - 60.0, 'system'))
        self._seed('change_lane_withheld', 3)
        serve._change_lane_anomaly_check(force=True)
        self.assertEqual([a for a in self._logged
                          if a[1] == 'change_lane_anomaly'], [])

    def test_five_minute_throttle_without_force(self):
        self._seed('change_lane_withheld', 3)
        serve._change_lane_anomaly_check()
        serve._change_lane_anomaly_check()
        self.assertEqual(len([a for a in self._logged
                              if a[1] == 'change_lane_anomaly']), 1)


class SendBack(unittest.TestCase):
    def setUp(self):
        with serve._db() as conn:
            conn.execute('DELETE FROM action_log')
        self._mints = []
        fake_sim = unittest.mock.MagicMock()
        fake_sim.queue_work = lambda state, items: self._mints.extend(items)
        self._sim_patch = unittest.mock.patch.dict(
            sys.modules, {'sim': fake_sim})
        self._sim_patch.start()
        self._state_patch = unittest.mock.patch.object(
            serve, 'get_state_from_db', return_value={'agents': {}})
        self._save_patch = unittest.mock.patch.object(
            serve, 'save_state_to_db')
        for p in (self._state_patch, self._save_patch):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self._sim_patch.stop)

    def test_mints_pinned_fix_card(self):
        serve._change_lane_send_back(
            {'taskId': 'task-9', 'agent': 'clara', 'room': 'pressoffice',
             'title': 'Publish docs/change-lane.md'},
            'change-lane CI red on PR #54')
        self.assertEqual(len(self._mints), 1)
        card = self._mints[0]
        self.assertEqual(card['reviewOf'], 'task-9')
        self.assertEqual(card['reviewAuthorId'], 'clara')
        self.assertEqual(card['assignedTo'], 'clara')
        self.assertEqual(card['priority'], 2)
        self.assertIn('CI red on PR #54', card['instructions'])

    def test_unknown_author_is_a_noop(self):
        serve._change_lane_send_back(
            {'taskId': 'task-9', 'agent': 'unknown'}, 'reason')
        self.assertEqual(self._mints, [])


class ContractEnforcement(unittest.TestCase):
    """The deliverable-contract block inside _change_lane_process_inner:
    a missing requested file blocks pre-push; a matching digest passes."""

    def _run(self, contract, blob_text):
        import hashlib
        rec = []
        logs = []
        digest = hashlib.sha256(
            blob_text.encode('utf-8', 'replace')).hexdigest()

        def git(args, timeout=300, cwd=None, env_extra=None):
            joined = ' '.join(args)
            if '--count' in joined:
                return (0, '2')
            if '--binary' in joined:
                return (0, 'diff --git a/world/tools/report.py '
                           'b/world/tools/report.py\nnew file mode 100644\n'
                           '--- /dev/null\n+++ b/world/tools/report.py\n'
                           '@@ -0,0 +1 @@\n+x\n')
            if args and args[-1] == 'HEAD':
                return (0, 'abc123')
            if '--name-only' in joined:
                return (0, 'world/tools/report.py')
            if 'show' in joined:
                return (0, blob_text)
            return (0, '')

        with unittest.mock.patch.object(
                serve, '_change_lane_sandbox_for',
                return_value='sandboxes/story-task-12345'), \
            unittest.mock.patch.object(
                serve, '_change_lane_url',
                return_value='https://git.example/repo.git'), \
            unittest.mock.patch.object(serve, '_change_lane_run',
                                       side_effect=git), \
            unittest.mock.patch.object(serve, '_change_lane_api',
                                       side_effect=_api_caller(rec)), \
            unittest.mock.patch.object(
                serve, '_jev_quorum_choice_sync',
                return_value=('approve', 0.95, 0.01)), \
            unittest.mock.patch.object(
                serve, '_change_lane_shared_workroom_ahead',
                return_value=None), \
            unittest.mock.patch.object(serve.time, 'sleep',
                                       lambda s: None), \
            unittest.mock.patch.object(
                serve, 'log_action',
                side_effect=lambda *a, **k: logs.append(a)):
            serve._change_lane_process(dict(
                _J, deliverableContract=contract))
        merges = [c for c in rec if c[0] == 'PUT' and '/merge' in c[1]]
        return merges, rec, logs

    def test_satisfied_contract_merges(self):
        merges, rec, logs = self._run(
            {'requestedFiles': ['world/tools/report.py'],
             'digests': {}}, 'content\n')
        self.assertEqual(
            len(merges), 1,
            f'no merge; rec={rec} logs={logs} '
            f'capCount={serve._CHANGE_LANE_COUNT} '
            f'day={serve._CHANGE_LANE_DAY}')

    def test_missing_requested_file_blocks(self):
        merges, _rec, _logs = self._run(
            {'requestedFiles': ['world/tools/other.py'],
             'digests': {}}, 'content\n')
        self.assertEqual(merges, [])


class PauseEndpoints(unittest.TestCase):
    """The require_login middleware runs before routing, so session
    verification is patched too; _operator_gate decides authorization."""

    def setUp(self):
        self.client = TestClient(serve.app)
        self._session = unittest.mock.patch.object(
            serve, 'verify_session', return_value={'agent': 'theo'})
        self._session.start()
        self.addCleanup(self._session.stop)

    def test_pause_resume_roundtrip(self):
        with unittest.mock.patch.object(serve, '_operator_gate',
                                        return_value=(True, 'player')):
            self.assertTrue(
                self.client.post('/api/change-lane/pause',
                                 json={'reason': 'storm'}).json()['paused'])
            status = self.client.get('/api/change-lane/status').json()
            self.assertTrue(status['paused'])
            self.assertEqual(self.client.post(
                '/api/change-lane/resume').json()['paused'], False)

    def test_unauthorized_401(self):
        with unittest.mock.patch.object(serve, '_operator_gate',
                                        return_value=(False, None)):
            self.assertEqual(
                self.client.post('/api/change-lane/pause').status_code, 401)
            self.assertEqual(
                self.client.get('/api/change-lane/status').status_code, 401)


if __name__ == '__main__':
    unittest.main()
