import sys
import os
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(
    os.path.dirname(__file__), '..', '..')))

import serve  # noqa: E402
import content  # noqa: E402  (serve import first: content rides serve)


class SemanticUpsert(unittest.TestCase):
    """semantic_upsert: the ONLY write path into semantic_index (rule 1 of
    library/skills/semantic-index-lane.md). Fail-soft everywhere."""

    def test_writes_conflicting_upsert_with_truncated_body(self):
        calls = []

        class FakeConn:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params):
                calls.append((sql, params))

        with mock.patch.object(serve, '_semantic_embed_batch',
                               return_value=[[0.1] * 2000]), \
             mock.patch.object(serve, '_db',
                               return_value=FakeConn()):
            ok = serve.semantic_upsert('task_archive', 'task-1',
                                       'A title', 'x' * 5000)
        self.assertTrue(ok)
        sql, params = calls[0]
        self.assertIn('INSERT INTO semantic_index', sql)
        self.assertIn('ON CONFLICT (source, source_id) DO UPDATE', sql)
        self.assertEqual(params[0], 'task_archive')
        self.assertEqual(params[1], 'task-1')
        self.assertEqual(len(params[3]), 2000)   # body clipped
        self.assertEqual(params[5], 'embed-v5.0-fast')

    def test_empty_inputs_never_reach_the_api(self):
        with mock.patch.object(serve, '_semantic_embed_batch') as emb:
            self.assertFalse(serve.semantic_upsert('task_archive', '', 't'))
            self.assertFalse(serve.semantic_upsert('task_archive', '1', ''))
            self.assertFalse(serve.semantic_upsert('', '1', 't'))
            emb.assert_not_called()

    def test_embed_failure_is_soft(self):
        with mock.patch.object(serve, '_semantic_embed_batch',
                               return_value=None):
            self.assertFalse(serve.semantic_upsert('task_archive', '1', 't'))

    def test_db_failure_is_soft(self):
        with mock.patch.object(serve, '_semantic_embed_batch',
                               return_value=[[0.1] * 2000]), \
             mock.patch.object(serve, '_db', side_effect=RuntimeError('db')):
            self.assertFalse(serve.semantic_upsert('task_archive', '1', 't'))


class SemanticNearby(unittest.TestCase):
    """semantic_nearby: the recall read. Filters + arg order + fail-soft."""

    def _fake_db(self, rows):
        result = type('R', (), {'fetchall': staticmethod(lambda: rows)})()
        pass

        class FakeConn:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params):
                FakeConn.sql = sql
                FakeConn.params = params
                return result

        return FakeConn()

    def test_query_shape_and_projection(self):
        fake = self._fake_db([('task_archive', 'task-2', 'Title', 0.12)])
        with mock.patch.object(serve, '_semantic_embed_batch',
                               return_value=[[0.2] * 2000]), \
             mock.patch.object(serve, '_db', return_value=fake):
            hits = serve.semantic_nearby('a title', k=3, max_dist=0.2,
                                         source='task_archive',
                                         exclude_source_id='task-9')
        self.assertEqual(hits, [{'source': 'task_archive',
                                 'sourceId': 'task-2',
                                 'title': 'Title', 'dist': 0.12}])
        sql, params = fake.sql, fake.params
        self.assertIn('ORDER BY dist', sql)
        self.assertIn('LIMIT ?', sql)
        self.assertIn('AND source = ?', sql)
        self.assertIn('AND source_id <> ?', sql)
        # vec literal appears for WHERE, max_dist, and ORDER param slots
        self.assertEqual(params[1], params[0])
        self.assertEqual(params[2], 0.2)
        self.assertEqual(params[3], 'task_archive')
        self.assertEqual(params[4], 'task-9')
        self.assertEqual(params[5], 3)

    def test_lane_down_returns_empty(self):
        with mock.patch.object(serve, '_semantic_embed_batch',
                               return_value=None):
            self.assertEqual(serve.semantic_nearby('t'), [])

    def test_db_failure_returns_empty(self):
        with mock.patch.object(serve, '_semantic_embed_batch',
                               return_value=[[0.2] * 2000]), \
             mock.patch.object(serve, '_db', side_effect=RuntimeError('x')):
            self.assertEqual(serve.semantic_nearby('t'), [])


class SemanticRecallBlock(unittest.TestCase):
    """The pre-task "what do I know about this?" block."""

    def test_hits_render_bounded_block_with_near_dup_marker(self):
        with mock.patch.object(serve, 'semantic_nearby', return_value=[
                {'source': 'task_archive', 'sourceId': 'a',
                 'title': 'Same thing again', 'dist': 0.01},
                {'source': 'task_archive', 'sourceId': 'b',
                 'title': 'Related work', 'dist': 0.28}]):
            block = serve.semantic_recall_block('x')
        self.assertIn('PRIOR WORK', block)
        self.assertIn('- Same thing again [dist 0.01] (near-duplicate)', block)
        self.assertIn('- Related work [dist 0.28]', block)
        self.assertNotIn('near-duplicate)  \n- Related', block)

    def test_no_hits_means_empty_block(self):
        with mock.patch.object(serve, 'semantic_nearby', return_value=[]):
            self.assertEqual(serve.semantic_recall_block('x'), '')

    def test_recall_wired_into_wiki_context_failsoft(self):
        state = {'wikiPages': {}}
        task = {'id': 'task-1', 'title': 'Some card'}
        with mock.patch.object(content._serve, 'semantic_recall_block',
                               return_value='PRIOR WORK\n- old card'):
            ctx = content._wiki_context_for_task(state, task)
        self.assertIn('PRIOR WORK', ctx)

    def test_recall_failure_leaves_context_unchanged(self):
        state = {'wikiPages': {}}
        task = {'id': 'task-1', 'title': 'Some card'}
        with mock.patch.object(content._serve, 'semantic_recall_block',
                               side_effect=RuntimeError('down')):
            ctx = content._wiki_context_for_task(state, task)
        self.assertNotIn('PRIOR WORK', ctx)


class ArchiveWiring(unittest.TestCase):
    """_reconcile_task_archive keeps the index current (bounded, soft)."""

    def test_changed_tasks_upsert_bounded_newest_300(self):
        upserts = []
        import sys
        old = serve.__dict__.get('semantic_upsert')
        serve.semantic_upsert = lambda *a, **k: upserts.append(a)
        try:
            changed = {('task-%04d' % i): {'title': 'T%d' % i, 'note': 'n'}
                       for i in range(350)}
            serve._semantic_index_changed_tasks(changed)
        finally:
            if old is None:
                serve.__dict__.pop('semantic_upsert', None)
            else:
                serve.semantic_upsert = old
        self.assertEqual(len(upserts), 300)
        sources = {u[0] for u in upserts}
        self.assertEqual(sources, {'task_archive'})
        ids = {u[1] for u in upserts}
        self.assertNotIn('task-0000', ids)   # oldest dropped, newest kept
        self.assertIn('task-0349', ids)

    def test_absent_helper_is_noop(self):
        saved = serve.__dict__.pop('semantic_upsert', None)
        try:
            serve._semantic_index_changed_tasks({'task-1': {'title': 'T'}})
        finally:
            if saved is not None:
                serve.semantic_upsert = saved
        # no exception = pass

    def test_rows_without_titles_skipped(self):
        upserts = []
        saved = serve.__dict__.get('semantic_upsert')
        serve.semantic_upsert = lambda *a, **k: upserts.append(a)
        try:
            serve._semantic_index_changed_tasks(
                {'task-1': {'title': '', 'note': 'x'},
                 'task-2': 'not-a-dict'})
        finally:
            if saved is None:
                serve.__dict__.pop('semantic_upsert', None)
            else:
                serve.semantic_upsert = saved
        self.assertEqual(upserts, [])


if __name__ == '__main__':
    unittest.main()
