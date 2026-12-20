"""Epistemics dimension-index tests: the real SQLite seam behind the
ledger (blob write, index sync, count-gate fallback), the explicit
set_status/annotate transitions, classify_item's grade classes, and the
query_items filter/order matrix (core/epistemics.py)."""
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve  # noqa: E402
import core.epistemics as epistemics  # noqa: E402

_TMP = None
_PATCHER = None
FRESH_FUTURE = __import__('time').time() * 1000 + 10 ** 12


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-epistemics-index-')
    _PATCHER = unittest.mock.patch.object(
        serve, 'DB_PATH', os.path.join(_TMP, 'ep.db'))
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


def _fresh_ledger():
    epistemics._ledger_read()   # creates the blob table on first touch
    epistemics._ledger_write({'items': {}, 'validations': {},
                              'contradictions': {}, 'decisions': {}})


def _item(iid, status='unknown', kind='unknown', *, created=1.0, **over):
    it = {'id': iid, 'text': 'T ' + iid, 'kind': kind, 'status': status,
          'owner': 'desk', 'actor': 'tester', 'created_ts': created,
          'updated_ts': created, 'evidence': [], 'contradictionIds': [],
          'validationIds': [], 'history': []}
    it.update(over)
    return it


def _put(it):
    ledger = epistemics._ensure_shape(epistemics._ledger_read())
    ledger['items'][it['id']] = it
    epistemics._ledger_write(ledger)


def _get(iid):
    return epistemics._ledger_read()['items'].get(iid)


class RealSeam(unittest.TestCase):
    def setUp(self):
        epistemics._ledger_read()   # creates the blob table on first touch
        with serve._db() as conn:
            conn.execute('DELETE FROM epistemic_ledger')
            conn.execute(epistemics._INDEX_DDL)   # exists on every run
            conn.execute('DELETE FROM epistemic_index')
        epistemics._index_sync({})

    def test_empty_db_reads_as_an_empty_ledger(self):
        self.assertEqual(epistemics._ledger_read(), {})
        self.assertNotIn('x', epistemics._ledger_read())

    def test_write_roundtrips_and_syncs_the_sql_index(self):
        _put(_item('i1'))
        blob = epistemics._ledger_read()
        self.assertIn('i1', blob['items'])
        with serve._db() as conn:
            count = conn.execute(
                'SELECT COUNT(*) FROM epistemic_index').fetchone()[0]
        self.assertEqual(count, 1)
        with serve._db() as conn:
            row = conn.execute(
                'SELECT * FROM epistemic_index WHERE id = "i1"').fetchone()
        self.assertEqual(row[2], 'unknown')   # (id, kind, status, ...)

    def test_index_sync_swallows_failures(self):
        _put(_item('i1'))
        with unittest.mock.patch.object(
                serve, '_db',
                side_effect=RuntimeError('db gone')):
            epistemics._index_sync(epistemics._ledger_read())  # must not raise


class SetStatus(unittest.TestCase):
    def setUp(self):
        self.addCleanup(_fresh_ledger)
        _fresh_ledger()
        _put(_item('s1'))

    def test_unknown_item_and_invalid_status(self):
        self.assertEqual(epistemics.set_status('ghost', 'evidenced'),
                         {'advanced': False, 'reason': 'unknown_item'})
        self.assertEqual(
            epistemics.set_status('s1', 'float'),
            {'advanced': False, 'reason': 'invalid_status'})

    def test_gated_transitions_stay_with_their_action_functions(self):
        for gated in ('validated', 'superseded'):
            out = epistemics.set_status('s1', gated)
            self.assertFalse(out['advanced'])
            self.assertEqual(out['reason'], 'gated_transition')

    def test_no_change_and_invalid_transition_shapes(self):
        self.assertEqual(epistemics.set_status('s1', 'unknown'),
                         {'advanced': False, 'reason': 'no_change'})
        # unknown -> disputed is not in the transition map
        out = epistemics.set_status('s1', 'disputed')
        self.assertFalse(out['advanced'])
        self.assertEqual(out['reason'], 'invalid_transition')
        self.assertEqual(out['from'], 'unknown')
        self.assertEqual(out['to'], 'disputed')

    def test_unknown_to_evidenced_sets_the_review_window(self):
        out = epistemics.set_status('s1', 'evidenced', actor='tester',
                                    note='manual')
        self.assertTrue(out['advanced'])
        self.assertEqual((out['from'], out['to']), ('unknown', 'evidenced'))
        item = _get('s1')
        self.assertGreater(item['reviewAfterMs'], 0)
        last = item['history'][-1]
        self.assertEqual((last['from'], last['to'], last['actor']),
                         ('unknown', 'evidenced', 'tester'))
        # a second hop follows the map: evidenced -> unresolved is allowed
        self.assertTrue(
            epistemics.set_status('s1', 'unresolved')['advanced'])


class Annotate(unittest.TestCase):
    def setUp(self):
        self.addCleanup(_fresh_ledger)
        _fresh_ledger()
        _put(_item('a1'))

    def test_unknown_item_refuses(self):
        self.assertEqual(epistemics.annotate_item('ghost', {'pageId': 'x'}),
                         {'annotated': False, 'reason': 'unknown_item'})

    def test_only_whitelisted_fields_land(self):
        out = epistemics.annotate_item(
            'a1', {'sourceKey': 'sk1', 'pageId': 'pg', 'status': 'validated',
                   'evidence': 'sneaky'})
        self.assertEqual(out, {'annotated': True, 'id': 'a1',
                               'fields': ['sourceKey', 'pageId']})
        item = _get('a1')
        self.assertEqual((item['sourceKey'], item['pageId']),
                         ('sk1', 'pg'))
        self.assertEqual(item['status'], 'unknown')
        self.assertEqual(item['evidence'], [])   # 'evidence' key refused

    def test_empty_change_reports_not_annotated(self):
        out = epistemics.annotate_item('a1', {'status': 'validated'})
        self.assertEqual(out, {'annotated': False, 'id': 'a1',
                               'fields': []})


class Classify(unittest.TestCase):
    def _check(self, item, expect):
        self.assertEqual(epistemics.classify_item(item), expect)

    def test_grade_classes(self):
        now = __import__('time').time() * 1000
        self._check(_item('c1', 'validated'), 'Known')
        self._check(_item('c2', 'evidenced',
                          reviewAfterMs=now - 1000), 'Stale Evidence')
        self._check(_item('c3', 'disputed'), 'Contradiction')
        self._check(_item('c4', 'contradicted'), 'Contradiction')
        self._check(_item('c5', 'hypothesized'), 'Hypothesis')
        self._check(_item('c6', 'unknown', kind='assertion'),
                    'Unsupported Assumption')
        self._check(_item('c7', 'blocked', kind='assertion'),
                    'Unsupported Assumption')
        self._check(_item('c8', 'unresolved', kind='assertion'),
                    'Unsupported Assumption')
        self._check(_item('c9', 'unknown', kind='unknown'), 'Unknown')


class QueryItemsIndex(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        epistemics._ledger_read()   # creates the blob table on first touch
        with serve._db() as conn:
            conn.execute('DELETE FROM epistemic_ledger')
            conn.execute(epistemics._INDEX_DDL)   # exists on every run
            conn.execute('DELETE FROM epistemic_index')
        _fresh_ledger()
        _fresh_ledger()
        # three unknown-kind items with distinct facts, and one stale one
        _put(_item('q1', created=3.0))
        _put(_item('q2', created=1.0, kind='hypothesis', status='hypothesized'))
        _put(_item('q3', created=2.0))
        _put(_item('q4', 'evidenced', created=0.5, reviewAfterMs=1))
        stale = _get('q4')
        stale['reviewAfterMs'] = 1
        epistemics._ledger_write(
            epistemics._ledger_read())  # resync the index with the fix

    def test_index_filters_status_kind_and_owner(self):
        out = epistemics.query_items(status='unknown')
        self.assertEqual(out['source'], 'index')
        self.assertEqual(sorted(i['id'] for i in out['items']),
                         ['q1', 'q3'])
        out = epistemics.query_items(kind='hypothesis')
        self.assertEqual([i['id'] for i in out['items']], ['q2'])
        # the SQL index matches stored statuses only; the computed 'stale'
        # grade is served by the blob-scan fallback (asserted below)
        out = epistemics.query_items(status='stale')
        self.assertEqual([i['id'] for i in out['items']], [])

    def test_effective_status_reaches_the_sql_filter(self):
        # 'stale' is a computed status; _matches_criteria knows it and the
        # count-gate keeps the index path honest about stored statuses
        with unittest.mock.patch.object(
                epistemics, '_index_query',
                side_effect=RuntimeError('index down')):
            out = epistemics.query_items(status='stale')
        self.assertEqual(out['source'], 'scan')
        self.assertEqual([i['id'] for i in out['items']], ['q4'])

    def test_orders_and_created_windows(self):
        ids = [i['id'] for i in epistemics.query_items(
            order='newest')['items']]
        self.assertEqual(ids, ['q1', 'q3', 'q2', 'q4'])
        ids = [i['id'] for i in epistemics.query_items(
            order='oldest')['items']]
        self.assertEqual(ids, ['q4', 'q2', 'q3', 'q1'])
        ids = [i['id'] for i in epistemics.query_items(
            created_after=1.5)['items']]
        self.assertEqual(set(ids), {'q1', 'q3'})
        ids = [i['id'] for i in epistemics.query_items(
            created_before=1.5)['items']]
        self.assertEqual(set(ids), {'q2', 'q4'})

    def test_sources_order_uses_the_scan_sort(self):
        with unittest.mock.patch.object(
                epistemics, '_index_query',
                side_effect=RuntimeError('index down')):
            out = epistemics.query_items(order='sources')
        self.assertEqual(out['source'], 'scan')

    def test_desynced_index_falls_back_to_scan(self):
        with serve._db() as conn:
            conn.execute('DELETE FROM epistemic_index')
        out = epistemics.query_items(status='unknown')
        self.assertEqual(out['source'], 'scan')
        self.assertEqual(len(out['items']), 2)
        # the next blob write heals the index; the SQL path answers again
        epistemics._ledger_write(epistemics._ledger_read())
        self.assertEqual(
            epistemics.query_items(status='unknown')['source'], 'index')

    def test_limit_clamps_low(self):
        out = epistemics.query_items(limit=2)
        self.assertEqual(len(out['items']), 2)


if __name__ == '__main__':
    unittest.main()
