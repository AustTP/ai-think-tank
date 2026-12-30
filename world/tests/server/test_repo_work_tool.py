"""The github_repo tool's repo-work actions (operator, 2026-12-30): work /
write / commit / push let a card executor cut a tank/ branch on an
OPERATOR-ALLOWLISTED repo, open its PR, and hand the change to the repo_work
approval chain. Everything else stays refused: a non-allowlisted repo never
gets a writeable workspace, a read-only workspace never gets writes, and a
push without a real commit is refused before any credential is used."""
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
    _TMP = tempfile.mkdtemp(prefix='tt-repowork-tool-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
        LIBRARY_DIR=os.path.join(_TMP, 'library'),
        PASSPORT_PATH=os.path.join(_TMP, 'library', '.passport.json'),
        GITHUB_TOKEN='gh-test-token',
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


class _GitFake:
    """A per-checkout git stub. Tracks a head sha and a dirty flag so the
    commit/push contract (nothing staged, HEAD at the clone point) is
    exercised for real. One failure can be armed (fail_on) to exercise the
    token-redaction on a real error path."""

    def __init__(self):
        self.checkouts = {}   # cwd -> {'head': ..., 'clean': set(relpaths)}
        self.clone_dirs = []
        self.pushes = []
        self.counter = 0
        self.fail_on = None   # 'push' | 'commit'
        self.fail_stderr = b''

    def _state(self, cwd):
        return self.checkouts.setdefault(cwd, {'head': None, 'clean': set()})

    def _walk_files(self, cwd):
        found = set()
        for base, _dirs, names in os.walk(cwd):
            if '.git' in base.split(os.sep):
                continue
            for name in names:
                found.add(os.path.relpath(os.path.join(base, name), cwd))
        return found

    def __call__(self, argv, timeout=30):
        if 'clone' in argv[:3]:
            cwd = argv[-1]
            self.clone_dirs.append(cwd)
            os.makedirs(cwd, exist_ok=True)
            self.counter += 1
            state = self._state(cwd)
            state['head'] = f'sha-base-{self.counter:03d}'
            with open(os.path.join(cwd, 'README.md'), 'w') as handle:
                handle.write('# repo\n')
            state['clean'] = self._walk_files(cwd)
            return unittest.mock.Mock(returncode=0, stdout=b'', stderr=b'')
        cwd = argv[argv.index('-C') + 1] if '-C' in argv else None
        state = self._state(cwd)
        if 'rev-parse' in argv:
            if state['head']:
                return unittest.mock.Mock(
                    returncode=0, stdout=state['head'].encode(),
                    stderr=b'')
            return unittest.mock.Mock(returncode=1, stdout=b'',
                                      stderr=b'unknown ref')
        if '--porcelain' in argv:
            dirty = self._walk_files(cwd) != state['clean']
            body = b' M note.txt\n' if dirty else b''
            return unittest.mock.Mock(returncode=0, stdout=body, stderr=b'')
        if ' add ' in ' '.join(argv) or argv[-2:] == ['add', '-A']:
            state['clean'] = self._walk_files(cwd)
            return unittest.mock.Mock(returncode=0, stdout=b'', stderr=b'')
        if 'commit' in argv:
            if self.fail_on == 'commit':
                return unittest.mock.Mock(returncode=1, stdout=b'',
                                          stderr=self.fail_stderr)
            self.counter += 1
            state['head'] = f'sha-work-{self.counter:03d}'
            return unittest.mock.Mock(returncode=0, stdout=b'', stderr=b'')
        if 'push' in argv[1:]:
            if self.fail_on == 'push':
                return unittest.mock.Mock(returncode=128, stdout=b'',
                                          stderr=self.fail_stderr)
            self.pushes.append(argv[argv.index('push') + 2:])
            return unittest.mock.Mock(returncode=0, stdout=b'', stderr=b'')
        if 'diff' in argv[1:]:
            return unittest.mock.Mock(returncode=0, stdout=b'note.txt\n',
                                      stderr=b'')
        if 'log' in argv[1:]:
            return unittest.mock.Mock(returncode=0, stdout=b'Fix the widget\n',
                                      stderr=b'')
        return unittest.mock.Mock(returncode=1, stdout=b'', stderr=b'unexpected')


class RepoWorkToolTests(unittest.TestCase):
    def setUp(self):
        self._allow = unittest.mock.patch.object(
            serve, '_repo_work_allowlist',
            return_value=['owner/repo-x'])
        self._allow.start()
        self.addCleanup(self._allow.stop)
        self._fake = _GitFake()
        self._git = unittest.mock.patch.object(serve, '_git_clone', self._fake)
        self._git.start()
        self.addCleanup(self._git.stop)

    def _patch_github(self, side_effect):
        patcher = unittest.mock.patch.object(
            serve, '_github_call', side_effect=side_effect)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _github_repos(self, existing=('main',)):
        self._patch_github(
            lambda method, url, body=None, timeout=30: (
                ({'html_url': 'https://github.com/owner/repo-x/pull/7',
                  'number': 7}, None)
                if '/pulls' in url else
                ({'name': url.split('/branches/')[1]}, None)
                if '/branches/' in url
                and url.split('/branches/')[1] in existing else
                (None, 'Not Found (base branch missing)')
                if '/branches/' in url else
                ({'default_branch': 'main'}, None)))

    def _open_work(self, agent='agent-1', existing=('main',)):
        self._github_repos(existing=existing)
        out = serve._github_repo_tool(
            agent, {'action': 'work', 'url': 'https://github.com/owner/repo-x',
                    'issueKey': 'DEV-527'})
        return out

    def _workspace_id(self, out):
        return out.split(' ', 2)[1]

    def _push_github(self):
        self._patch_github(
            lambda method, url, body=None, timeout=30: (
                ({'html_url': 'https://github.com/owner/repo-x/pull/7',
                  'number': 7}, None)
                if '/pulls' in url else
                (({'default_branch': 'main'}, None), None)[1]))

    def test_work_refuses_a_repo_the_operator_never_named(self):
        out = serve._github_repo_tool(
            'agent-1',
            {'action': 'work', 'url': 'https://github.com/owner/other'})
        self.assertIn('not allowlisted', out)
        self.assertEqual(self._fake.clone_dirs, [])

    def test_work_opens_a_writeable_workspace_and_a_work_order(self):
        out = self._open_work()
        self.assertIn('open for repo work', out)
        self.assertEqual(len(self._fake.clone_dirs), 1)
        workspace = self._workspace_id(out)
        record = serve._repo_ws_read_record(workspace)
        self.assertTrue(record['work'])
        self.assertEqual(record['ownerRepo'], 'owner/repo-x')
        self.assertEqual(record['baseBranch'], 'main')
        with serve._db() as conn:
            row = serve._repo_work_row(conn, record['workId'])
        self.assertEqual(row[2], 'owner/repo-x')
        self.assertTrue(row[3].startswith('tank/dev-527'))
        self.assertEqual(row[4], 'building')

    def test_work_targets_the_operator_configured_base_branch(self):
        # A repo with an environment flow (feature -> dev -> test -> prod)
        # PRs into its integration branch, never the default.
        config = unittest.mock.patch.object(
            serve, '_repo_work_base_branches',
            return_value={'owner/repo-x': 'dev'})
        config.start()
        self.addCleanup(config.stop)
        self._github_repos(existing=('dev', 'main'))
        out = self._open_work(existing=('dev', 'main'))
        self.assertIn('PR base dev (config override of default main)', out)
        workspace = self._workspace_id(out)
        record = serve._repo_ws_read_record(workspace)
        self.assertEqual(record['baseBranch'], 'dev')
        with serve._db() as conn:
            row = serve._repo_work_row(conn, record['workId'])
        self.assertEqual(row[18], 'dev')

    def test_work_refuses_a_configured_base_that_does_not_exist(self):
        config = unittest.mock.patch.object(
            serve, '_repo_work_base_branches',
            return_value={'owner/repo-x': 'dev'})
        config.start()
        self.addCleanup(config.stop)
        with serve._db() as conn:
            serve._ensure_repo_work_table(conn)
            before = conn.execute(
                'SELECT COUNT(*) FROM repo_work').fetchone()[0]
        self._github_repos(existing=('main',))
        out = self._open_work()
        self.assertIn('base branch', out)
        self.assertIn('dev', out)
        with serve._db() as conn:
            after = conn.execute(
                'SELECT COUNT(*) FROM repo_work').fetchone()[0]
        self.assertEqual(after, before)

    def test_write_refuses_a_read_only_review_workspace(self):
        out = serve._github_repo_tool(
            'agent-1',
            {'action': 'open', 'url': 'https://github.com/owner/repo-x'})
        workspace = self._workspace_id(out)
        out = serve._github_repo_tool(
            'agent-1', {'action': 'write', 'workspace': workspace,
                        'path': 'x.txt', 'content': 'hi'})
        self.assertIn('read-only review', out)

    def test_write_refuses_another_agents_workspace(self):
        out = self._open_work()
        workspace = self._workspace_id(out)
        out = serve._github_repo_tool(
            'agent-2', {'action': 'write', 'workspace': workspace,
                        'path': 'x.txt', 'content': 'hi'})
        self.assertIn('belongs to another agent', out)

    def test_write_refuses_escapes_and_the_git_tree(self):
        out = self._open_work()
        workspace = self._workspace_id(out)
        escaped = serve._github_repo_tool(
            'agent-1', {'action': 'write', 'workspace': workspace,
                        'path': '../escape.txt', 'content': 'x'})
        self.assertIn('escapes', escaped)
        git_tree = serve._github_repo_tool(
            'agent-1', {'action': 'write', 'workspace': workspace,
                        'path': '.git/config', 'content': 'x'})
        self.assertIn('.git tree is not writable', git_tree)

    def test_write_commit_push_reports_the_pr_and_registers_the_order(self):
        out = self._open_work()
        workspace = self._workspace_id(out)
        nothing = serve._github_repo_tool(
            'agent-1', {'action': 'commit', 'workspace': workspace,
                        'message': 'first'})
        self.assertIn('Nothing to commit', nothing)
        written = serve._github_repo_tool(
            'agent-1', {'action': 'write', 'workspace': workspace,
                        'path': 'src/note.txt', 'content': 'fixed'})
        self.assertIn('Wrote', written)
        committed = serve._github_repo_tool(
            'agent-1', {'action': 'commit', 'workspace': workspace,
                        'message': 'Fix the widget'})
        self.assertIn('Committed', committed)
        self._push_github()
        pushed = serve._github_repo_tool(
            'agent-1', {'action': 'push', 'workspace': workspace})
        self.assertIn('https://github.com/owner/repo-x/pull/7', pushed)
        self.assertIn('validator director', pushed)
        record = serve._repo_ws_read_record(workspace)
        with serve._db() as conn:
            row = serve._repo_work_row(conn, record['workId'])
        self.assertEqual(row[4], 'awaiting_validator')
        self.assertEqual(row[5], 'https://github.com/owner/repo-x/pull/7')
        self.assertEqual(row[6], 7)
        self.assertEqual(self._fake.pushes[0][-1],
                         f'HEAD:refs/heads/{row[3]}')

    def test_push_refuses_when_nothing_was_committed(self):
        out = self._open_work()
        workspace = self._workspace_id(out)
        pushed = serve._github_repo_tool(
            'agent-1', {'action': 'push', 'workspace': workspace})
        self.assertIn('Nothing to push', pushed)

    def test_push_scrubs_the_token_from_a_failed_push(self):
        out = self._open_work()
        workspace = self._workspace_id(out)
        serve._github_repo_tool(
            'agent-1', {'action': 'write', 'workspace': workspace,
                        'path': 'note.txt', 'content': 'x'})
        serve._github_repo_tool(
            'agent-1', {'action': 'commit', 'workspace': workspace,
                        'message': 'Fix the widget'})
        self._fake.fail_on = 'push'
        self._fake.fail_stderr = (
            'fatal: could not read Username for '
            'x-access-token:gh-test-token@github.com').encode()
        pushed = serve._github_repo_tool(
            'agent-1', {'action': 'push', 'workspace': workspace})
        self.assertIn('Push failed', pushed)
        self.assertNotIn('gh-test-token', pushed)
        self.assertIn('x-access-token:***@', pushed)

    def test_commit_scrubs_the_token_from_a_failure_too(self):
        out = self._open_work()
        workspace = self._workspace_id(out)
        serve._github_repo_tool(
            'agent-1', {'action': 'write', 'workspace': workspace,
                        'path': 'note.txt', 'content': 'x'})
        self._fake.fail_on = 'commit'
        self._fake.fail_stderr = f'fatal: {serve.GITHUB_TOKEN} leaked'.encode()
        committed = serve._github_repo_tool(
            'agent-1', {'action': 'commit', 'workspace': workspace,
                        'message': 'Fix the widget'})
        self.assertIn('git commit failed', committed)
        self.assertNotIn('gh-test-token', committed)


if __name__ == '__main__':
    unittest.main()
