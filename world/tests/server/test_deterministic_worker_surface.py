"""The atel-derived deterministic worker surface (2026-12-17):
supervisor_activity_log (rank-scoped own-history queries), the batched
read_library_file (paths + re-read note), and the zero-match navigation
surface on search_library. Evidence: 2447/5055 library reads re-read a
file read <5min earlier by the same agent; 58% of searches returned zero
with nothing actionable in the reply; workers had no read access to their
own action_log at all."""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402
import content  # noqa: E402

from test_serve_helpers import setUpModule, tearDownModule  # noqa: E402,F401


def _roster():
    return [
        {'id': 'theo', 'name': 'Theo', 'isAdmin': True},
        {'id': 'ruth', 'name': 'Ruth'},
    ]


class ActivityLog(unittest.TestCase):
    def setUp(self):
        # Unique agents per test: action_log is one shared tmp DB for the
        # whole module, so every test reads back only what it wrote.
        self.agent = f'w{self.id().rsplit(".", 1)[-1]}'
        self.admin = f'adm{self.id().rsplit(".", 1)[-1]}'
        p = unittest.mock.patch.object(serve, 'get_state_from_db', return_value={
            'agentRoster': [{'id': self.admin, 'isAdmin': True},
                            {'id': self.agent}]})
        p.start()
        self.addCleanup(p.stop)

    def _log(self, agent_id, action, details, authorized=True):
        serve.log_action(agent_id, action, details, authorized=authorized)

    def test_worker_reads_only_own_rows(self):
        self._log(self.agent, 'execute', {'command': 'hers'})
        self._log(self.admin, 'execute', {'command': 'theos'})
        out = serve.supervisor_activity_log(self.agent, {'agentId': self.admin})
        self.assertIn('error', out)
        out = serve.supervisor_activity_log(self.agent, {})
        self.assertTrue(out['ok'])
        self.assertEqual(self.agent, out['agentId'])
        self.assertEqual(1, len(out['events']))
        self.assertEqual('hers', out['events'][0]['details']['command'])

    def test_admin_may_read_others(self):
        self._log(self.agent, 'chat', {'model': 'm'})
        out = serve.supervisor_activity_log(self.admin, {'agentId': self.agent})
        self.assertTrue(out['ok'])
        self.assertEqual(self.agent, out['agentId'])

    def test_action_filter_and_search(self):
        marker = self.id()
        self._log(self.agent, 'execute', {'command': f'ls -la {marker}'})
        self._log(self.agent, 'execute', {'command': f'npm test {marker}'})
        self._log(self.agent, 'chat', {'note': f'{marker} prose'})
        out = serve.supervisor_activity_log(self.agent, {'action': 'execute'})
        self.assertEqual(2, len(out['events']))
        out = serve.supervisor_activity_log(self.agent, {'search': f'npm test {marker}'})
        self.assertEqual(1, len(out['events']))
        self.assertIn('npm test', out['events'][0]['details']['command'])

    def test_summary_counts_and_window(self):
        self._log(self.agent, 'execute', {'n': 1})
        self._log(self.agent, 'execute', {'n': 2})
        self._log(self.agent, 'browser_act', {'n': 3})
        out = serve.supervisor_activity_log(self.agent, {'op': 'summary'})
        actions = {a['action']: a['count'] for a in out['actions']}
        self.assertEqual(2, actions['execute'])
        self.assertEqual(1, actions['browser_act'])

    def test_paging_next_before_id(self):
        for i in range(3):
            self._log(self.agent, 'execute', {'i': i})
        out = serve.supervisor_activity_log(self.agent, {'limit': 2})
        self.assertEqual(2, len(out['events']))
        self.assertIsNotNone(out['nextBeforeId'])
        page2 = serve.supervisor_activity_log(
            self.agent, {'limit': 2, 'beforeId': out['nextBeforeId']})
        self.assertEqual(1, len(page2['events']))

    def test_op_validation(self):
        out = serve.supervisor_activity_log(self.agent, {'op': 'delete'})
        self.assertIn('error', out)


class BatchReadAndReread(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp(prefix='tt-batch-read-')
        self._lib = os.path.join(self.tmp, 'library')
        os.makedirs(self._lib, exist_ok=True)
        self._patches = [
            unittest.mock.patch.object(serve, 'LIBRARY_DIR', self._lib),
            # log_action stays REAL: the re-read note is derived from the
            # agent's own read rows in action_log, so the tests need them.
            unittest.mock.patch.object(serve, 'record_library_read'),
            unittest.mock.patch.object(serve, '_may_access_client_path_for',
                                       return_value=True),
            unittest.mock.patch.object(serve, '_searcher_client_clearances',
                                       return_value=None),
        ]
        for p in self._patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self._patches])
        for name, text in (('a.md', 'Alpha content\n'), ('b.md', 'Bravo\n'),
                           ('c.md', 'Charlie\n')):
            with open(os.path.join(self._lib, name), 'w') as f:
                f.write(text)
        self.agent = f'r{self.id().rsplit(".", 1)[-1][:20]}'

    def test_batch_reads_several_files_in_one_call(self):
        run = content._make_library_tools_executor(self.agent)
        out = run('read_library_file', {'paths': ['a.md', 'b.md']})
        self.assertIn('=== a.md ===', out)
        self.assertIn('Alpha content', out)
        self.assertIn('=== b.md ===', out)
        self.assertIn('Bravo', out)

    def test_batch_marks_missing_files_and_keeps_going(self):
        run = content._make_library_tools_executor(self.agent)
        out = run('read_library_file', {'paths': ['a.md', 'ghost.md']})
        self.assertIn('Not found: ghost.md', out)
        self.assertIn('Alpha content', out)

    def test_batch_cap_is_enforced(self):
        run = content._make_library_tools_executor(self.agent)
        out = run('read_library_file', {'paths': [f'{i}.md' for i in range(15)]})
        self.assertIn('at most 12', out)

    def test_reread_note_after_a_recent_read(self):
        run = content._make_library_tools_executor(self.agent)
        first = run('read_library_file', {'path': 'a.md'})
        self.assertNotIn('note: you read this file', first)
        second = run('read_library_file', {'path': 'a.md'})
        self.assertIn('note: you read this file', second)
        self.assertIn('Alpha content', second)  # content still returned

    def test_no_reread_note_for_a_cold_file(self):
        run = content._make_library_tools_executor(self.agent)
        out = run('read_library_file', {'path': 'c.md'})
        self.assertNotIn('note: you read this file', out)


class ZeroMatchSuggest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp(prefix='tt-zero-match-')
        self._lib = os.path.join(self.tmp, 'library')
        os.makedirs(os.path.join(self._lib, 'archive'), exist_ok=True)
        with open(os.path.join(self._lib, 'archive', 'x.md'), 'w') as f:
            f.write('unrelated words entirely\n')
        self._patches = [
            unittest.mock.patch.object(serve, 'LIBRARY_DIR', self._lib),
            unittest.mock.patch.object(serve, 'log_action', unittest.mock.Mock()),
            unittest.mock.patch.object(serve, 'get_state_from_db',
                                       return_value={'agentRoster': []}),
            unittest.mock.patch.object(serve, '_requester_villages',
                                       return_value=None),
            unittest.mock.patch.object(serve, '_searcher_client_clearances',
                                       return_value=None),
        ]
        for p in self._patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self._patches])

    def test_zero_match_lists_newest_in_scope(self):
        run = content._make_library_tools_executor('ruth')
        out = run('search_library', {'query': 'quantum flux capacitor'})
        self.assertIn('No Library matches', out)
        self.assertIn('archive/x.md', out)
        self.assertIn('newest files', out)


if __name__ == '__main__':
    unittest.main()
