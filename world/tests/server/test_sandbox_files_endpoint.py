"""The deterministic sandbox file-read surface (/api/sandbox/files) and its
helpers. Born 2026-12-17 from eleven days of action_log: the same context
dump ran 508 times by 14 agents through the agentic execute channel, each
paying a sandbox boot + Jev classification for a pure read of the agent's
own workspace. These tests pin the walk semantics the shell loop had
(whole-file budget skips, oversize head+tail excerpts, priorities first),
the existence mode, and the endpoint's auth/shape, without any docker.
"""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve  # noqa: E402


class BudgetWalk(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.mkdtemp(prefix='tt-sandbox-files-')
        self._write('index.html', '<html>a</html>\n' * 10)
        self._write('app.js', 'console.log(1);\n' * 10)
        self._write('notes.md', 'hello\n')

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def _write(self, name, text):
        with open(os.path.join(self.dir, name), 'w') as f:
            f.write(text)

    def _path(self, name):
        return os.path.join(self.dir, name)

    def test_walk_includes_real_files_with_headers(self):
        ctx = serve._sandbox_budget_walk(self.dir, 15000)
        self.assertIn('--- index.html ---', ctx)
        self.assertIn('--- app.js ---', ctx)
        self.assertIn('--- notes.md ---', ctx)
        self.assertIn('<html>a</html>', ctx)

    def test_over_budget_file_is_skipped_whole_with_a_note(self):
        # A tiny budget cannot fit anything: every file is skipped WHOLE
        # with its own note -- never truncated mid-content.
        ctx = serve._sandbox_budget_walk(self.dir, 5)
        for name in ('index.html', 'app.js', 'notes.md'):
            self.assertIn(f'--- {name} --- (skipped, over context budget)', ctx)
        self.assertNotIn('<html>a</html>', ctx)

    def test_oversize_file_is_head_and_tail_excerpted(self):
        big = 'X' * 30000
        self._write('big.js', big)
        ctx = serve._sandbox_budget_walk(self.dir, 15000)
        self.assertIn('(oversize: 30000 bytes; head+tail excerpts, middle omitted)', ctx)
        self.assertIn('[... 18000 bytes omitted ...]', ctx)
        self.assertNotIn(big, ctx)

    def test_priorities_come_first_even_in_subdirectories(self):
        os.makedirs(os.path.join(self.dir, 'world'), exist_ok=True)
        self._write(os.path.join('world', 'deep.py'), 'DEEP = True\n')
        ctx = serve._sandbox_budget_walk(self.dir, 15000,
                                         priorities=['world/deep.py'])
        self.assertLess(ctx.index('--- world/deep.py ---'), ctx.index('--- notes.md ---'))
        self.assertIn('DEEP = True', ctx)

    def test_patterns_narrow_the_walk(self):
        ctx = serve._sandbox_budget_walk(self.dir, 15000, patterns=['*.html'])
        self.assertIn('--- index.html ---', ctx)
        self.assertNotIn('--- app.js ---', ctx)


class ExistenceMode(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.mkdtemp(prefix='tt-sandbox-files-')
        with open(os.path.join(self.dir, 'app.js'), 'w') as f:
            f.write('x')

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_reports_exists_and_bytes(self):
        out = serve._sandbox_files_existence(self.dir, ['app.js', 'missing.js'])
        self.assertEqual(out[0], {'path': 'app.js', 'exists': True, 'bytes': 1})
        self.assertEqual(out[1], {'path': 'missing.js', 'exists': False, 'bytes': None})

    def test_traversal_refused(self):
        out = serve._sandbox_files_existence(self.dir, ['../serve.py', '/etc/passwd'])
        for row in out:
            self.assertFalse(row['exists'])


class Endpoint(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.mkdtemp(prefix='tt-sandbox-files-')
        with open(os.path.join(self.dir, 'app.js'), 'w') as f:
            f.write('console.log(1);\n')
        self.patches = [
            unittest.mock.patch.object(serve, 'EXECUTION_ENABLED', True),
            unittest.mock.patch.object(serve, 'check_rate_limit', return_value=True),
            unittest.mock.patch.object(serve, '_actor_is_authorized', return_value=True),
            # The deny-by-default require_login middleware (190:1652) runs
            # before the handler; without this it 401s the TestClient outright.
            unittest.mock.patch.object(serve, '_valid_agent_key_presented',
                                       return_value=True),
            unittest.mock.patch.object(serve, '_village_sandbox_id',
                                       side_effect=lambda a, s: s),
            unittest.mock.patch.object(serve, 'log_action', unittest.mock.Mock()),
        ]
        for p in self.patches:
            p.start()
        self._mk = unittest.mock.patch.object(
            serve, '_sandbox_dir_for', return_value=self.dir)
        self._mk.start()

    def tearDown(self):
        import shutil
        for p in self.patches:
            p.stop()
        self._mk.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def _post(self, body):
        from fastapi.testclient import TestClient
        client = TestClient(serve.app, raise_server_exceptions=True)
        return client.post('/api/sandbox/files', json=body,
                           headers={'X-Agent-Key': 'k'})

    def test_context_mode(self):
        resp = self._post({'agentId': 'ruth', 'sandboxId': 'sb1'})
        self.assertEqual(200, resp.status_code)
        data = resp.json()
        self.assertTrue(data['allowed'])
        self.assertEqual('context', data['mode'])
        self.assertIn('--- app.js ---', data['context'])
        self.assertIn('now', data)

    def test_existence_mode(self):
        resp = self._post({'agentId': 'ruth', 'sandboxId': 'sb1',
                           'paths': ['app.js', 'nope.js']})
        data = resp.json()
        files = {f['path']: f for f in data['files']}
        self.assertTrue(files['app.js']['exists'])
        self.assertFalse(files['nope.js']['exists'])

    def test_list_mode(self):
        resp = self._post({'agentId': 'ruth', 'sandboxId': 'sb1', 'list': True})
        data = resp.json()
        self.assertEqual('list', data['mode'])
        self.assertIn('app.js', [e['name'] for e in data['entries']])

    def test_auth_required(self):
        with unittest.mock.patch.object(serve, '_actor_is_authorized',
                                        return_value=False):
            resp = self._post({'agentId': 'ruth', 'sandboxId': 'sb1'})
        self.assertEqual(401, resp.status_code)

    def test_bad_paths_shape(self):
        resp = self._post({'agentId': 'ruth', 'sandboxId': 'sb1',
                           'paths': [1, 2]})
        self.assertEqual(400, resp.status_code)

    def test_logged_once_per_call(self):
        self._post({'agentId': 'ruth', 'sandboxId': 'sb1'})
        action = serve.log_action.call_args[0][1]
        self.assertEqual('sandbox_files', action)


if __name__ == '__main__':
    unittest.main()
