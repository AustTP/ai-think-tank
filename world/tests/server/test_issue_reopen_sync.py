"""Reverse reopen sync (operator, 2026-12-31): the mirror is
tracker->GitHub, but the operator can reopen a GitHub issue directly. The
reopen check (every 10 minutes) examines mirrors WE closed recently whose
tracker issue is still terminal; a GitHub-side reopen reopens the tracker
issue, re-queues the work as a fresh backlog request so the scrum master
re-grooms it into a real card, and logs the rework row the ops panel
reads. A reopen must never just flip a status and end there."""
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve  # noqa: E402
import sim  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-reopen-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
        LIBRARY_DIR=os.path.join(_TMP, 'library'),
        PASSPORT_PATH=os.path.join(_TMP, 'library', '.passport.json'),
        GITHUB_TOKEN='tok',
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


def _seed_mirror(key='DEV-700', number=700, repo='AustTP/ai-think-tank',
                 gh_state='closed', updated_at=1.0):
    with serve._db() as conn:
        serve._ensure_gh_mirror_table(conn)
        conn.execute(
            'INSERT OR REPLACE INTO gh_issue_mirror (issue_key, gh_number, '
            'gh_url, gh_state, gh_title, repo, created_at, updated_at) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            (key, number, f'https://x/{number}', gh_state, f'[{key}] t',
             repo, 1.0, updated_at))


class ReopenSyncTests(unittest.TestCase):
    def setUp(self):
        with serve._db() as conn:
            serve._ensure_gh_mirror_table(conn)
            conn.execute('DELETE FROM gh_issue_mirror')
            conn.execute('DELETE FROM external_writes')
        self.kicks = []
        self._kick = unittest.mock.patch.object(
            sim, 'kick_refinement_now',
            side_effect=lambda state, team_id, now_ms=None:
                self.kicks.append(team_id))
        self._kick.start()
        self.addCleanup(self._kick.stop)
        self._saves = []
        self._save = unittest.mock.patch.object(
            serve, 'save_state_to_db',
            side_effect=lambda state: self._saves.append(dict(state)))
        self._save.start()
        self.addCleanup(self._save.stop)

    def tearDown(self):
        with serve._db() as conn:
            conn.execute('DELETE FROM gh_issue_mirror')
            conn.execute('DELETE FROM external_writes')

    def _env(self):
        return {'GITHUB_WATCH_REPO': 'AustTP/ai-think-tank'}

    def _state(self, key, status):
        return {'issues': {key: {
            'key': key, 'type': 'bug', 'teamId': 'dev',
            'title': 'The thing broke', 'summary': 'The thing broke',
            'status': status, 'deliverable': 'code',
            'userStory': 'As a worker I want a fix',
            'acceptanceCriteria': ['works again'],
        }}}

    def test_a_github_side_reopen_reopens_the_tracker_and_requeues_work(self):
        _seed_mirror()
        with unittest.mock.patch.object(
                serve, '_load_env', return_value=self._env()), \
             unittest.mock.patch.object(
                 serve, '_github_call',
                 return_value=({'state': 'open'}, None)), \
             unittest.mock.patch.object(
                 serve, 'get_state_from_db',
                 return_value=self._state('DEV-700', 'closed')):
            reopened = serve._issue_reopen_check_once(now=1.0)
        self.assertEqual(reopened, 1)
        saved = self._saves[-1]
        self.assertEqual(saved['issues']['DEV-700']['status'], 'open')
        reqs = saved.get('backlogRequests') or []
        self.assertEqual(len(reqs), 1)
        req = reqs[0]
        self.assertEqual(req['origin'], 'issue_reopened')
        self.assertEqual(req['issueKey'], 'DEV-700')
        self.assertEqual(req['deliverable'], 'code')
        self.assertIn('reopened', req['reason'])
        self.assertEqual(self.kicks, ['dev'])

    def test_a_github_side_reopen_of_an_already_open_issue_is_ignored(self):
        _seed_mirror()
        with unittest.mock.patch.object(
                serve, '_load_env', return_value=self._env()), \
             unittest.mock.patch.object(
                 serve, '_github_call',
                 return_value=({'state': 'open'}, None)), \
             unittest.mock.patch.object(
                 serve, 'get_state_from_db',
                 return_value=self._state('DEV-700', 'open')):
            self.assertEqual(serve._issue_reopen_check_once(now=1.0), 0)
        self.assertEqual(self._saves, [])

    def test_a_still_closed_github_issue_costs_one_get_and_changes_nothing(
            self):
        _seed_mirror()
        calls = []

        def gh(method, url, body=None, timeout=30):
            calls.append(url)
            return ({'state': 'closed'}, None)

        with unittest.mock.patch.object(
                serve, '_load_env', return_value=self._env()), \
             unittest.mock.patch.object(serve, '_github_call',
                                        side_effect=gh), \
             unittest.mock.patch.object(
                 serve, 'get_state_from_db',
                 return_value=self._state('DEV-700', 'closed')):
            self.assertEqual(serve._issue_reopen_check_once(now=1.0), 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self._saves, [])

    def test_the_lookback_limits_the_check_to_recent_closes(self):
        old = 1.0 - (serve._ISSUE_REOPEN_LOOKBACK_S + 86400)
        _seed_mirror(updated_at=old)
        with unittest.mock.patch.object(
                serve, '_load_env', return_value=self._env()), \
             unittest.mock.patch.object(
                 serve, '_github_call',
                 return_value=({'state': 'open'}, None)), \
             unittest.mock.patch.object(
                 serve, 'get_state_from_db',
                 return_value=self._state('DEV-700', 'closed')):
            self.assertEqual(serve._issue_reopen_check_once(now=1.0), 0)
        self.assertEqual(self._saves, [])

    def test_the_tracker_issue_contract_travels_onto_the_request(self):
        _seed_mirror()
        state = self._state('DEV-700', 'closed')
        state['issues']['DEV-700']['never'] = ['no regressions']
        state['issues']['DEV-700']['githubRepo'] = 'owner/repo-x'
        with unittest.mock.patch.object(
                serve, '_load_env', return_value=self._env()), \
             unittest.mock.patch.object(
                 serve, '_github_call',
                 return_value=({'state': 'open'}, None)), \
             unittest.mock.patch.object(
                 serve, 'get_state_from_db', return_value=state):
            serve._issue_reopen_check_once(now=1.0)
        req = self._saves[-1]['backlogRequests'][0]
        self.assertEqual(req['userStory'], 'As a worker I want a fix')
        self.assertEqual(req['never'], ['no regressions'])
        self.assertEqual(req['teamId'], 'dev')
        self.assertEqual(req['filedBy'], 'player')
        # A reopened repo-targeted issue keeps its repo on the way back in.
        self.assertEqual(req['githubRepo'], 'owner/repo-x')