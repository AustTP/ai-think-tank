"""The auditor's microscope: read_db_records exposes SELECT-only evidence
reads (tool_receipts, action_log, ...) to every agent, with the secret-table
deny-list intact and no write path at all.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve


_TMP_DIR = None
_PATCHER = None


def setUpModule():
    global _TMP_DIR, _PATCHER
    _TMP_DIR = tempfile.mkdtemp(prefix='think tank-dbread-test-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP_DIR, 'test.db'),
        THINK_TANK_DIR=_TMP_DIR,
        AGENTS_DIR=os.path.join(_TMP_DIR, 'agents'),
        LIBRARY_DIR=os.path.join(_TMP_DIR, 'library'),
        PASSPORT_PATH=os.path.join(_TMP_DIR, 'library', '.passport.json'),
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP_DIR, ignore_errors=True)


class ReadDbRecords(unittest.TestCase):
    def test_tables_lists_receipts_and_hides_secret_tables(self):
        out = serve.read_db_records('lydia', {'op': 'tables'})
        names = {t['table'] for t in out['tables']}
        self.assertIn('tool_receipts', names)
        self.assertIn('action_log', names)
        self.assertNotIn('sessions', names)
        self.assertNotIn('jev_grants', names)
        self.assertNotIn('kv_state', names)

    def test_select_reads_receipt_rows_with_where_and_cap(self):
        # Seed a couple of receipts directly.
        with serve._db() as conn:
            conn.execute(serve._TOOL_RECEIPT_INSERT,
                         (1.0, 'tr-a', 'task-1', 'lydia', 'search_library',
                          1, 'ok', 'sha-a', 10, None))
            conn.execute(serve._TOOL_RECEIPT_INSERT,
                         (2.0, 'tr-b', 'task-2', 'lydia', 'self_edit',
                          0, 'policy_denied', None, None, 'not approved'))
        out = serve.read_db_records('lydia', {
            'op': 'select', 'table': 'tool_receipts',
            'where': [{'column': 'ok', 'op': '=', 'value': 0}],
        })
        self.assertTrue(out['ok'])
        self.assertEqual(len(out['rows']), 1)
        self.assertEqual(out['rows'][0]['tool'], 'self_edit')
        self.assertEqual(out['rows'][0]['status'], 'policy_denied')

    def test_write_ops_are_refused_by_design(self):
        for op in ('insert', 'update', 'delete'):
            out = serve.read_db_records('lydia', {
                'op': op, 'table': 'tool_receipts',
                'values': {'tool': 'x'}, 'where': [{'column': 'id', 'op': '=', 'value': 1}],
            })
            self.assertIn('error', out)
            self.assertIn('no write path', out['error'])

    def test_secret_table_select_is_refused(self):
        out = serve.read_db_records('lydia', {
            'op': 'select', 'table': 'sessions'})
        self.assertIn('error', out)

    def test_unknown_table_and_op_fail_clean(self):
        out = serve.read_db_records('lydia', {'op': 'select', 'table': 'nope'})
        self.assertIn('error', out)
        out = serve.read_db_records('lydia', {'op': 'drop_table', 'table': 'x'})
        self.assertIn('error', out)

    def test_error_hint_names_the_fix(self):
        # First auditor pass hit two real errors (PG): an ISO string against
        # an epoch column, and a malformed where term. The surfaced error
        # must name the fix, not just the PG internals. (SQLite binds both
        # without error, so this tests the hint helper directly.)
        from serve import _read_records_error_hint
        out = _read_records_error_hint(
            'invalid input syntax for type double precision: "2026-12-28T18:00:00Z"')
        self.assertIn('epoch', out)
        out = _read_records_error_hint(
            'argument of AND must be type boolean, not type information_schema.sql_identifier')
        self.assertIn('where entry', out)
        self.assertEqual(_read_records_error_hint('unrelated'), 'unrelated')

    def test_numeric_epoch_where_selects_rows(self):
        with serve._db() as conn:
            conn.execute(serve._TOOL_RECEIPT_INSERT,
                         (1798570000.0, 'tr-a', 'task-1', 'lydia', 'search_library',
                          1, 'ok', 'sha-a', 10, None))
        out = serve.read_db_records('lydia', {
            'op': 'select', 'table': 'tool_receipts',
            'where': [{'column': 'ts', 'op': '>', 'value': 1798560000}],
        })
        self.assertTrue(out['ok'])
        self.assertEqual(len(out['rows']), 1)

    def test_jsonfield_where_filters_blob_content(self):
        # G1 (auditor pass 13): task grades/status/room live inside the blob
        # JSON; {jsonField: ...} where entries make Classes 1/3 checkable.
        with serve._db() as conn:
            conn.execute('INSERT INTO task_archive (id, blob, updated_at) '
                         'VALUES (?, ?, ?)',
                         ('task-9001', json.dumps(
                             {'status': 'done', 'grade': 4.5, 'room': 'atlas'}),
                          1.0))
            conn.execute('INSERT INTO task_archive (id, blob, updated_at) '
                         'VALUES (?, ?, ?)',
                         ('task-9002', json.dumps(
                             {'status': 'failed', 'grade': 0.0, 'room': 'pressoffice'}),
                          2.0))
        out = serve.read_db_records('lydia', {
            'op': 'select', 'table': 'task_archive',
            'where': [{'jsonField': 'status', 'op': '=', 'value': 'failed'}],
        })
        self.assertTrue(out['ok'])
        self.assertEqual([r['id'] for r in out['rows']], ['task-9002'])

    def test_jsonfield_numeric_filter(self):
        # F1 (auditor pass 14): a numeric jsonField operand hit PG as
        # 'operator does not exist: text = integer' because ->> yields text
        # and the operand was bound raw. Grades must be filterable by
        # number -- the Class 2 grade-below-floor sweep depends on it.
        # Self-contained rows: tests in this module share one DB and run
        # alphabetically, so this test must not depend on another's inserts.
        with serve._db() as conn:
            conn.execute('INSERT INTO task_archive (id, blob, updated_at) '
                         'VALUES (?, ?, ?)',
                         ('task-9003', json.dumps(
                             {'status': 'done', 'grade': 0, 'room': 'atlas'}),
                          3.0))
            conn.execute('INSERT INTO task_archive (id, blob, updated_at) '
                         'VALUES (?, ?, ?)',
                         ('task-9005', json.dumps(
                             {'status': 'done', 'grade': 5.0, 'room': 'atlas'}),
                          5.0))
        out = serve.read_db_records('lydia', {
            'op': 'select', 'table': 'task_archive',
            'where': [{'jsonField': 'grade', 'op': '=', 'value': 0}],
        })
        self.assertTrue(out['ok'], out.get('error'))
        self.assertEqual([r['id'] for r in out['rows']], ['task-9003'])
        out = serve.read_db_records('lydia', {
            'op': 'select', 'table': 'task_archive',
            'where': [{'jsonField': 'grade', 'op': '>', 'value': 4}],
        })
        self.assertTrue(out['ok'], out.get('error'))
        self.assertEqual([r['id'] for r in out['rows']], ['task-9005'])

    def test_jsonfield_numeric_pg_clause_shape(self):
        # The PG branch binds numeric operands through CAST(... AS numeric)
        # and booleans as jsonb's lowercase text; prove the shape without a
        # live PG server.
        import db_backend
        with serve._db() as conn:
            clause, params = [], []
            with unittest.mock.patch.object(db_backend, 'is_postgres',
                                            return_value=True):
                clause, params = serve._db_records_where(conn, 'task_archive', [
                    {'jsonField': 'grade', 'op': '<', 'value': 2.5},
                    {'jsonField': 'flag', 'op': '=', 'value': True},
                    {'jsonField': 'room', 'op': '=', 'value': 'atlas'},
                ])
        self.assertIn("CAST(blob::jsonb->>'grade' AS numeric) < ?", clause)
        self.assertIn("blob::jsonb->>'flag' = ?", clause)
        self.assertIn("blob::jsonb->>'room' = ?", clause)
        self.assertEqual(params, [2.5, 'true', 'atlas'])

    def test_jsonfield_none_is_null(self):
        # = ? never matches SQL NULL on either dialect; a null/missing
        # jsonField value must render IS NULL instead.
        with serve._db() as conn:
            conn.execute('INSERT INTO task_archive (id, blob, updated_at) '
                         'VALUES (?, ?, ?)',
                         ('task-9004', json.dumps({'note': 'no grade here'}),
                          4.0))
        out = serve.read_db_records('lydia', {
            'op': 'select', 'table': 'task_archive',
            'where': [{'jsonField': 'grade', 'op': '=', 'value': None}],
        })
        self.assertTrue(out['ok'], out.get('error'))
        self.assertIn('task-9004', [r['id'] for r in out['rows']])
        out = serve.read_db_records('lydia', {
            'op': 'select', 'table': 'task_archive',
            'where': [{'jsonField': 'grade', 'op': '!=', 'value': None}],
        })
        self.assertTrue(out['ok'], out.get('error'))
        self.assertNotIn('task-9004', [r['id'] for r in out['rows']])

    def test_where_cast_numeric_on_text_grade_column(self):
        # Card A (auditor pass 15): grade_outcomes.grade is TEXT; a numeric
        # comparison needs an explicit {"cast":"numeric"} entry. Mimic the
        # schema with a TEXT grade column.
        with serve._db() as conn:
            conn.execute('CREATE TABLE cast_probe (id TEXT, grade TEXT)')
            for tid, grade in (('c-low', '0'), ('c-mid', '3'),
                               ('c-high', '9'), ('c-frac', '1.5'),
                               ('c-ten', '10')):
                conn.execute('INSERT INTO cast_probe (id, grade) VALUES (?, ?)',
                             (tid, grade))
        try:
            out = serve.read_db_records('lydia', {
                'op': 'select', 'table': 'cast_probe',
                'where': [{'column': 'grade', 'op': '<', 'value': 2,
                           'cast': 'numeric'}],
                'orderBy': 'grade',
            })
            self.assertTrue(out['ok'], out.get('error'))
            self.assertEqual([r['id'] for r in out['rows']],
                             ['c-low', 'c-frac'])
            # Without the cast the compare is wrong on every dialect: PG
            # raises 'text < integer'; SQLite (TEXT column affinity) coerces
            # the literal to text and string-orders, so '10' < '2' matches.
            out = serve.read_db_records('lydia', {
                'op': 'select', 'table': 'cast_probe',
                'where': [{'column': 'grade', 'op': '<', 'value': 2}],
            })
            self.assertIn('c-ten', [r['id'] for r in out['rows']])
        finally:
            with serve._db() as conn:
                conn.execute('DROP TABLE cast_probe')
        # cast_probe was never deny-listed; nothing to restore.

    def test_where_cast_rejects_unknown_cast(self):
        out = serve.read_db_records('lydia', {
            'op': 'select', 'table': 'tool_receipts',
            'where': [{'column': 'ts', 'op': '>', 'value': 1,
                       'cast': 'blob'}],
        })
        self.assertFalse(out.get('ok'))
        self.assertIn('unsupported cast', out.get('error', ''))

    def test_page_cap_hit_carries_continuation_hint(self):
        # F2 (auditor pass 14): a full page looked like the whole table and
        # no cursor existed. The response now says how to sweep the rest.
        with serve._db() as conn:
            for i in range(3):
                conn.execute('INSERT INTO tool_receipts (ts, trace_id, '
                             'task_id, tool, ok) VALUES (?, ?, ?, ?, 1)',
                             (1000.0 + i, 'tr-hint', 'task-hint', 't'))
        out = serve.read_db_records('lydia', {
            'op': 'select', 'table': 'tool_receipts', 'limit': 2,
            'orderBy': 'ts',
        })
        self.assertTrue(out['ok'])
        self.assertTrue(out.get('pageCapHit'))
        self.assertIn('ts', out.get('continuationHint', ''))
        out = serve.read_db_records('lydia', {
            'op': 'select', 'table': 'tool_receipts', 'limit': 50,
        })
        self.assertTrue(out['ok'])
        self.assertNotIn('pageCapHit', out)

    def test_jsonfield_requires_blob_column(self):
        out = serve.read_db_records('lydia', {
            'op': 'select', 'table': 'tool_receipts',
            'where': [{'jsonField': 'status', 'op': '=', 'value': 'ok'}],
        })
        self.assertFalse(out.get('ok'))
        self.assertIn('no blob column', out['error'])

    def test_jsonfield_rejects_bad_names(self):
        out = serve.read_db_records('lydia', {
            'op': 'select', 'table': 'task_archive',
            'where': [{'jsonField': "x'; DROP TABLE task_archive;--",
                       'op': '=', 'value': 'v'}],
        })
        self.assertFalse(out.get('ok'))
        self.assertIn('bad jsonField', out['error'])

    def test_tool_is_offered_in_the_ask_toolbelt(self):
        names = {t['function']['name'] for t in serve.AGENT_ASK_TOOLS}
        self.assertIn('read_db_records', names)

    def test_tool_is_research_tier_so_policy_allows_it_everywhere(self):
        from core.tool_policy import task_tool_policy
        policy = task_tool_policy({'taskType': 'report'})  # strictest lane
        self.assertTrue(policy('read_db_records'))


if __name__ == '__main__':
    unittest.main()
