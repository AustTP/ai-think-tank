"""GitHub issue mirror (operator, 2026-12-30): every tank issue is opened as
a real GitHub issue on the watched repo and follows the tank's status
transitions. The mirror never touches the state blob -- the key->GitHub
mapping lives in its own gh_issue_mirror side table -- and creation is
exactly-once through the external_writes ledger."""
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-ghmirror-')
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


def _issue(key='DEV-900', status='open', **extra):
    issue = {'key': key, 'type': 'bug', 'teamId': 'dev', 'status': status,
             'summary': 'The thing broke', 'title': 'The thing broke',
             'reporterId': 'nora',
             'description': {'userStory': 'As a worker I want a fix',
                             'acceptanceCriteria': ['works again'],
                             'never': ['no regressions']}}
    issue.update(extra)
    return issue


def _state(issues):
    return {'issues': issues}


def _mirror_rows():
    with serve._db() as conn:
        serve._ensure_gh_mirror_table(conn)
        return [dict(zip(('issue_key', 'gh_number', 'gh_url', 'gh_state',
                          'repo'), r)) for r in conn.execute(
            'SELECT issue_key, gh_number, gh_url, gh_state, repo '
            'FROM gh_issue_mirror ORDER BY issue_key').fetchall()]


class MirrorSweepTests(unittest.TestCase):
    def setUp(self):
        with serve._db() as conn:
            serve._ensure_gh_mirror_table(conn)
            conn.execute('DELETE FROM gh_issue_mirror')
            conn.execute('DELETE FROM external_writes')
        self._repo = unittest.mock.patch.object(
            serve, '_issue_mirror_repo', return_value='AustTP/ai-think-tank')
        self._repo.start()
        self._calls = []

    def tearDown(self):
        self._repo.stop()
        with serve._db() as conn:
            conn.execute('DELETE FROM gh_issue_mirror')
            conn.execute('DELETE FROM external_writes')

    def _gh(self, method, url, body=None):
        self._calls.append((method, url, body))
        if method == 'POST' and url.endswith('/issues'):
            return ({'number': 77,
                     'html_url': 'https://github.com/AustTP/ai-think-tank/'
                                 'issues/77',
                     'state': 'open'}, None)
        return ({}, None)

    def test_open_issue_is_mirrored_exactly_once(self):
        with unittest.mock.patch.object(
                serve, '_github_call', side_effect=self._gh), \
             unittest.mock.patch.object(
                 serve, 'get_state_from_db',
                 return_value=_state({'DEV-900': _issue()})), \
             unittest.mock.patch.object(
                 serve, 'log_action', lambda *a, **k: None):
            self.assertEqual(serve._issue_github_mirror_once(now=1000.0), 1)
            # A second sweep (restart, cadence, crash) must NOT create again:
            # the ledger replays and the side table already knows the row.
            self.assertEqual(serve._issue_github_mirror_once(now=2000.0), 0)
        self.assertEqual(len(self._calls), 1)
        method, url, body = self._calls[0]
        self.assertIn('/repos/AustTP/ai-think-tank/issues', url)
        self.assertEqual(body['title'], '[DEV-900] The thing broke')
        self.assertIn('think-tank', body['labels'])
        self.assertIn('team-dev', body['labels'])
        self.assertIn('type-bug', body['labels'])
        self.assertIn('As a worker I want a fix', body['body'])
        rows = _mirror_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['gh_number'], 77)
        self.assertEqual(rows[0]['gh_state'], 'open')

    def test_terminal_status_closes_the_github_issue(self):
        with unittest.mock.patch.object(
                serve, '_github_call', side_effect=self._gh), \
             unittest.mock.patch.object(
                 serve, 'get_state_from_db',
                 return_value=_state({'DEV-900': _issue()})), \
             unittest.mock.patch.object(
                 serve, 'log_action', lambda *a, **k: None):
            serve._issue_github_mirror_once(now=1000.0)
        with unittest.mock.patch.object(
                serve, '_github_call', side_effect=self._gh), \
             unittest.mock.patch.object(
                 serve, 'get_state_from_db',
                 return_value=_state({'DEV-900': _issue(status='done')})), \
             unittest.mock.patch.object(
                 serve, 'log_action', lambda *a, **k: None):
            self.assertEqual(serve._issue_github_mirror_once(now=2000.0), 1)
        closes = [c for c in self._calls
                  if c[0] == 'PATCH' and c[2].get('state') == 'closed']
        self.assertEqual(len(closes), 1)
        comments = [c for c in self._calls if '/comments' in c[1]]
        self.assertEqual(len(comments), 1)
        self.assertIn('reached `done`', comments[0][2]['body'])

    def test_reopened_tank_issue_reopens_the_github_issue(self):
        with unittest.mock.patch.object(
                serve, '_github_call', side_effect=self._gh), \
             unittest.mock.patch.object(
                 serve, 'get_state_from_db',
                 return_value=_state({'DEV-900': _issue()})), \
             unittest.mock.patch.object(
                 serve, 'log_action', lambda *a, **k: None):
            serve._issue_github_mirror_once(now=1000.0)
        # The GitHub side is already closed (e.g. closed during a done hop).
        with serve._db() as conn:
            serve._ensure_gh_mirror_table(conn)
            conn.execute("UPDATE gh_issue_mirror SET gh_state = 'closed' "
                         "WHERE issue_key = 'DEV-900'")
        with unittest.mock.patch.object(
                serve, '_github_call', side_effect=self._gh), \
             unittest.mock.patch.object(
                 serve, 'get_state_from_db',
                 return_value=_state(
                     {'DEV-900': _issue(status='in_progress')})), \
             unittest.mock.patch.object(
                 serve, 'log_action', lambda *a, **k: None):
            self.assertEqual(serve._issue_github_mirror_once(now=2000.0), 1)
        reopens = [c for c in self._calls
                   if c[0] == 'PATCH' and c[2].get('state') == 'open']
        self.assertEqual(len(reopens), 1)

    def test_terminal_issue_predating_the_mirror_is_skipped(self):
        with unittest.mock.patch.object(
                serve, '_github_call', side_effect=self._gh), \
             unittest.mock.patch.object(
                 serve, 'get_state_from_db',
                 return_value=_state(
                     {'DEV-OLD': _issue(status='closed')})), \
             unittest.mock.patch.object(
                 serve, 'log_action', lambda *a, **k: None):
            self.assertEqual(serve._issue_github_mirror_once(now=1000.0), 0)
        self.assertEqual(self._calls, [])

    def test_unconfigured_repo_is_a_noop(self):
        with unittest.mock.patch.object(
                serve, '_issue_mirror_repo', return_value=''), \
             unittest.mock.patch.object(
                 serve, 'get_state_from_db',
                 return_value=_state({'DEV-900': _issue()})):
            self.assertEqual(serve._issue_github_mirror_once(), 0)
        self.assertEqual(self._calls, [])

    def test_explicit_github_repo_wins_over_the_default(self):
        issue = _issue(githubRepo='AustTP/other-repo')
        self.assertEqual(serve._mirror_repo_for(issue), 'AustTP/other-repo')

    def test_team_map_default_applies_when_the_filer_names_no_repo(self):
        with unittest.mock.patch.object(
                serve, '_team_repo_map',
                return_value={'dev': 'AustTP/team-repo'}):
            self.assertEqual(serve._mirror_repo_for(_issue()),
                             'AustTP/team-repo')

    def test_default_falls_back_to_the_watch_repo(self):
        self.assertEqual(serve._mirror_repo_for(_issue()),
                         'AustTP/ai-think-tank')

    def test_sweep_creates_the_issue_on_the_named_repo(self):
        with unittest.mock.patch.object(
                serve, '_github_call', side_effect=self._gh), \
             unittest.mock.patch.object(
                 serve, 'get_state_from_db',
                 return_value=_state(
                     {'DEV-900': _issue(githubRepo='AustTP/other-repo')})), \
             unittest.mock.patch.object(
                 serve, 'log_action', lambda *a, **k: None):
            self.assertEqual(serve._issue_github_mirror_once(now=1000.0), 1)
        method, url, body = self._calls[0]
        self.assertIn('/repos/AustTP/other-repo/issues', url)
        rows = _mirror_rows()
        self.assertEqual(rows[0]['repo'], 'AustTP/other-repo')

    def test_status_sync_targets_the_row_repo(self):
        with unittest.mock.patch.object(
                serve, '_github_call', side_effect=self._gh), \
             unittest.mock.patch.object(
                 serve, 'get_state_from_db',
                 return_value=_state(
                     {'DEV-900': _issue(githubRepo='AustTP/other-repo')})), \
             unittest.mock.patch.object(
                 serve, 'log_action', lambda *a, **k: None):
            serve._issue_github_mirror_once(now=1000.0)
        with unittest.mock.patch.object(
                serve, '_github_call', side_effect=self._gh), \
             unittest.mock.patch.object(
                 serve, 'get_state_from_db',
                 return_value=_state(
                     {'DEV-900': _issue(status='done',
                                        githubRepo='AustTP/other-repo')})), \
             unittest.mock.patch.object(
                 serve, 'log_action', lambda *a, **k: None):
            self.assertEqual(serve._issue_github_mirror_once(now=2000.0), 1)
        patches = [c for c in self._calls if c[0] == 'PATCH']
        self.assertEqual(len(patches), 1)
        self.assertIn('/repos/AustTP/other-repo/issues/', patches[0][1])

    def test_allowlist_defaults_to_the_watch_repo(self):
        with unittest.mock.patch.object(
                serve, '_load_env',
                return_value={'GITHUB_WATCH_REPO': 'AustTP/ai-think-tank'}):
            self.assertEqual(serve._issue_repo_allowlist(),
                             ['AustTP/ai-think-tank'])

    def test_allowlist_extends_with_github_issue_repos(self):
        with unittest.mock.patch.object(
                serve, '_load_env',
                return_value={'GITHUB_WATCH_REPO': 'AustTP/ai-think-tank',
                              'GITHUB_ISSUE_REPOS':
                                  'AustTP/other-repo, AustTP/third-repo'}):
            self.assertEqual(serve._issue_repo_allowlist(),
                             ['AustTP/other-repo', 'AustTP/third-repo',
                              'AustTP/ai-think-tank'])


class MirrorCaptureFilterTests(unittest.TestCase):
    """What is captured as a GitHub issue (operator review, 2026-12-30):
    only real WORK items. A spike's deliverable is a report, a meeting's
    is minutes, a task's is a note -- none of those are GitHub issues, and
    the scan/audit lanes' report artifacts self-identify with a leading
    '#' title. The filter gates creation only; existing mirrors keep
    their status sync."""
    def setUp(self):
        with serve._db() as conn:
            serve._ensure_gh_mirror_table(conn)
            conn.execute('DELETE FROM gh_issue_mirror')
            conn.execute('DELETE FROM external_writes')
        self._repo = unittest.mock.patch.object(
            serve, '_issue_mirror_repo', return_value='AustTP/ai-think-tank')
        self._repo.start()
        self._calls = []

    def tearDown(self):
        self._repo.stop()
        with serve._db() as conn:
            conn.execute('DELETE FROM gh_issue_mirror')
            conn.execute('DELETE FROM external_writes')

    def _gh(self, method, url, body=None):
        self._calls.append((method, url, body))
        if method == 'POST' and url.endswith('/issues'):
            return ({'number': 77, 'html_url': 'https://x/77',
                     'state': 'open'}, None)
        return ({}, None)

    def _sweep(self, issues):
        with unittest.mock.patch.object(
                serve, '_github_call', side_effect=self._gh), \
             unittest.mock.patch.object(
                 serve, 'get_state_from_db',
                 return_value=_state(issues)), \
             unittest.mock.patch.object(
                 serve, 'log_action', lambda *a, **k: None):
            return serve._issue_github_mirror_once(now=1000.0)

    def test_a_spike_report_is_not_captured(self):
        spike = _issue(key='DEV-901', type='spike',
                       deliverable='report',
                       title='# Village scan report — 2026-12-30')
        self.assertEqual(self._sweep({'DEV-901': spike}), 0)
        self.assertEqual(self._calls, [])
        self.assertEqual(_mirror_rows(), [])

    def test_a_meeting_or_task_or_question_is_not_captured(self):
        meeting = _issue(key='DEV-902', type='meeting',
                         deliverable='meeting',
                         title='What day 2 should pick up')
        task = _issue(key='DEV-903', type='task', deliverable='note')
        question = _issue(key='DEV-904', type='question',
                          deliverable='report')
        self.assertEqual(self._sweep(
            {'DEV-902': meeting, 'DEV-903': task, 'DEV-904': question}), 0)
        self.assertEqual(self._calls, [])

    def test_the_type_default_fills_a_missing_deliverable(self):
        # _issue() carries no deliverable field: the type's own default
        # decides (bug -> code mirrors, spike -> report does not).
        spike = _issue(key='DEV-905', type='spike',
                       title='Provider machinery flapping')
        bug = _issue(key='DEV-906', type='bug')
        self.assertEqual(self._sweep({'DEV-905': spike, 'DEV-906': bug}), 1)
        posts = [c for c in self._calls if c[0] == 'POST']
        self.assertEqual(len(posts), 1)
        self.assertIn('[DEV-906]', posts[0][2]['title'])

    def test_a_leading_hash_title_is_skipped_even_when_coded(self):
        artifact = _issue(key='DEV-907', type='bug', deliverable='code',
                          title='# Village scan, 2026-12-30 ~10:40 UTC')
        self.assertEqual(self._sweep({'DEV-907': artifact}), 0)
        self.assertEqual(self._calls, [])

    def test_an_explicit_code_deliverable_mirrors(self):
        coded_spike = _issue(key='DEV-908', type='spike',
                             deliverable='code',
                             title='Extract the scan digest into library/')
        self.assertEqual(self._sweep({'DEV-908': coded_spike}), 1)
        self.assertEqual(len([c for c in self._calls
                              if c[0] == 'POST']), 1)

    def test_an_existing_mirror_keeps_syncing_after_the_filter_changes(self):
        spike = _issue(key='DEV-909', type='spike', deliverable='report',
                       title='# Village scan report')
        self.assertEqual(self._sweep({'DEV-909': spike}), 0)
        # The mirror row was created before the filter existed; the sweep
        # must still sync its status transitions.
        with serve._db() as conn:
            conn.execute(
                'INSERT INTO gh_issue_mirror (issue_key, gh_number, gh_url, '
                "gh_state, gh_title, repo, created_at, updated_at) VALUES "
                "('DEV-909', 909, 'https://x/909', 'open', '[DEV-909] scan', "
                "'AustTP/ai-think-tank', 1.0, 1.0)")
        self.assertEqual(
            self._sweep({'DEV-909': _issue(key='DEV-909', type='spike',
                                           deliverable='report', status='done',
                                           title='# Village scan')}), 1)
        patches = [c for c in self._calls if c[0] == 'PATCH']
        self.assertEqual(len(patches), 1)
        self.assertIn('/issues/909', patches[0][1])
