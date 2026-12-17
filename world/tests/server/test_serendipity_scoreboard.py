"""Serendipity surface + pod-shop scoreboard tests (a16z 2027 items 2/7).

- _library_serendipity: high-trail in-scope files the agent never read; the
  tank's watercooler. Filter rules: trail > 0, village scope, client
  clearances, own-read exclusion (action_log), image extensions skipped.
- _pod_shop_lines: 24h per-agent spend-vs-output digest section from pure
  action_log SQL, with the spend-concentration flag.
"""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve  # noqa: E402


class SerendipityTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp(prefix='tt-serendipity-')
        self.lib = os.path.join(self.tmp, 'library')
        self.patches = [
            unittest.mock.patch.object(serve, 'LIBRARY_DIR', self.lib),
            unittest.mock.patch.object(serve, '_library_usage_read',
                                       return_value={
                                           'hot.md': {'count': 5, 'lastRead': serve.time.time() - 60},
                                           'cold.md': {'count': 0, 'lastRead': 0},
                                       }),
        ]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self.patches])
        os.makedirs(os.path.join(self.lib, 'archive'), exist_ok=True)
        with open(os.path.join(self.lib, 'hot.md'), 'w') as f:
            f.write('walked by others\n')
        with open(os.path.join(self.lib, 'cold.md'), 'w') as f:
            f.write('never walked\n')
        with open(os.path.join(self.lib, 'pic.png'), 'w') as f:
            f.write('binary-ish')
        self.state = {'agents': {'ada': {'id': 'ada'}}}

    def test_high_trail_unread_file_is_surfaced(self):
        with unittest.mock.patch.object(serve, '_agent_recently_read_paths',
                                        return_value=set()):
            out = serve._library_serendipity('ada', None, state=self.state)
        self.assertEqual([m['path'] for m in out], ['hot.md'])
        self.assertEqual(out[0]['trail'], 5.0)

    def test_own_recent_reads_are_excluded(self):
        with unittest.mock.patch.object(serve, '_agent_recently_read_paths',
                                        return_value={'hot.md'}):
            out = serve._library_serendipity('ada', None, state=self.state)
        self.assertEqual(out, [])

    def test_never_walked_files_never_surface(self):
        # cold.md has no trail: noise, not proven-useful knowledge.
        usage = serve._library_usage_read()
        usage.pop('hot.md')
        with unittest.mock.patch.object(serve, '_library_usage_read',
                                        return_value=usage), \
             unittest.mock.patch.object(serve, '_agent_recently_read_paths',
                                        return_value=set()):
            out = serve._library_serendipity('ada', None, state=self.state)
        self.assertEqual(out, [])

    def test_village_scope_filters(self):
        # hot.md resolves to a village ada cannot see -> nothing else qualifies.
        with unittest.mock.patch.object(serve, '_library_path_village',
                                        return_value='winter'), \
             unittest.mock.patch.object(serve, '_agent_recently_read_paths',
                                        return_value=set()):
            out = serve._library_serendipity('ada', {'main'}, state=self.state)
        self.assertEqual(out, [])

    def test_image_extensions_are_skipped(self):
        usage = serve._library_usage_read()
        usage['pic.png'] = {'count': 9, 'lastRead': serve.time.time()}
        with unittest.mock.patch.object(serve, '_library_usage_read',
                                        return_value=usage), \
             unittest.mock.patch.object(serve, '_agent_recently_read_paths',
                                        return_value={'hot.md'}):
            out = serve._library_serendipity('ada', None, state=self.state)
        self.assertEqual([m['path'] for m in out], [])


class PodShopScoreboardTests(unittest.TestCase):
    def _rows(self, sql_rows):
        conn = unittest.mock.MagicMock()
        conn.execute.return_value.fetchall.side_effect = sql_rows
        ctx = unittest.mock.MagicMock()
        ctx.__enter__ = unittest.mock.Mock(return_value=conn)
        ctx.__exit__ = unittest.mock.Mock(return_value=False)
        return ctx

    def test_lines_rank_by_spend_with_cost_per_card(self):
        now = 1_800_000_000
        with unittest.mock.patch.object(serve, '_db',
                                        return_value=self._rows([
                                            [('ada', 3), ('ben', 1)],
                                            [('ada', 0.002), ('ben', 0.010)],
                                            [('ada', 0)],
                                        ])):
            lines = serve._pod_shop_lines(now)
        joined = '\n'.join(lines)
        self.assertIn('ben: 1 done, $0.0100 chat spend ($0.0100/closed card)',
                      joined)
        self.assertIn('ada: 3 done, $0.0020 chat spend ($0.0007/closed card)',
                      joined)
        self.assertIn('CONCENTRATION: ben is 83% of', joined)

    def test_blocked_count_is_named(self):
        now = 1_800_000_000
        with unittest.mock.patch.object(serve, '_db',
                                        return_value=self._rows([
                                            [('ada', 1)],
                                            [('ada', 0.001)],
                                            [('ada', 2)],
                                        ])):
            lines = serve._pod_shop_lines(now)
        self.assertIn('2 blocked/refused', '\n'.join(lines))

    def test_db_failure_degrades_to_no_lines(self):
        ctx = unittest.mock.MagicMock()
        ctx.__enter__ = unittest.mock.Mock(side_effect=RuntimeError('db down'))
        ctx.__exit__ = unittest.mock.Mock(return_value=False)
        with unittest.mock.patch.object(serve, '_db', return_value=ctx):
            self.assertEqual(serve._pod_shop_lines(1_800_000_000), [])

    def test_system_rows_are_excluded(self):
        now = 1_800_000_000
        with unittest.mock.patch.object(serve, '_db',
                                        return_value=self._rows([
                                            [('system', 9)],
                                            [('system', 0.5)],
                                            [],
                                        ])):
            self.assertEqual(serve._pod_shop_lines(now), [])


if __name__ == '__main__':
    unittest.main()


class SerendipitySizeCapTests(unittest.TestCase):
    """A skim surface cannot hand over a data dump: the trail leader on the
    live tank was a 53MB ingest corpus, not knowledge."""

    def test_oversize_trail_leader_is_skipped(self):
        import tempfile
        tmp = tempfile.mkdtemp(prefix='tt-serendipity-cap-')
        lib = os.path.join(tmp, 'library')
        os.makedirs(lib)
        with open(os.path.join(lib, 'corpus.jsonl'), 'w') as f:
            f.write('x' * 300_000)
        with open(os.path.join(lib, 'note.md'), 'w') as f:
            f.write('real knowledge\n')
        usage = {'corpus.jsonl': {'count': 50, 'lastRead': serve.time.time()},
                 'note.md': {'count': 3, 'lastRead': serve.time.time()}}
        with unittest.mock.patch.object(serve, 'LIBRARY_DIR', lib), \
             unittest.mock.patch.object(serve, '_library_usage_read',
                                        return_value=usage), \
             unittest.mock.patch.object(serve, '_agent_recently_read_paths',
                                        return_value=set()):
            out = serve._library_serendipity('ada', None, state={'agents': {}})
        self.assertEqual([m['path'] for m in out], ['note.md'])
