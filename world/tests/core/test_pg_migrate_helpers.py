"""pg_migrate helper tests: the NUL-stripping row copier, sequence
fixing, and verification over a fake Postgres cursor + a real SQLite
snapshot in memory (the tool itself runs outside pytest by design)."""
import importlib.util
import os
import sqlite3
import sys
import unittest
import unittest.mock

_spec = importlib.util.spec_from_file_location(
    'pg_migrate', os.path.join(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))),
        'server', 'pg_migrate.py'))
pgm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pgm)


class FakePg:
    """Records statements; count(*) answers come from a table map."""

    def __init__(self, counts=None, seq_registry=None):
        self.executed = []
        self.counts = counts or {}
        self.seq_registry = seq_registry or {}
        self._batched = []

    def cursor(self):
        self._cur = unittest.mock.MagicMock()
        self._cur.execute.side_effect = self._exec
        self._cur.fetchone.side_effect = self._fetch
        self._cur.executemany.side_effect = self._execmany
        return self._cur

    def _exec(self, sql, params=None):
        self.executed.append((sql, params))
        self._pending = (sql, params)

    def _execmany(self, sql, batch):
        self._batched.extend(batch)

    def _fetch(self):
        sql = self._pending[0]
        if 'to_regclass' in sql:
            return (self.counts.get(self._pending[1][0]),)
        if 'count(*)' in sql.lower():
            table = sql.split('FROM')[1].strip().strip('";')
            return (self.counts.get(table, 0),)
        if 'COALESCE(MAX' in sql:
            return (7,)
        if 'pg_get_serial_sequence' in sql:
            name, pk = self._pending[1]
            return (self.seq_registry.get(name),)
        if 'SELECT tablename' in sql:
            return ([],)
        if 'setval' in sql:
            return (None,)
        return (None,)

    def commit(self):
        pass


def _snapshot(rows):
    src = sqlite3.connect(':memory:')
    for table, ddl, data in rows:
        src.execute(ddl)
        src.executemany(f'INSERT INTO "{table}" VALUES (%s)'
                        % ','.join('?' * len(data[0])), data)
    return src


class CopyRows(unittest.TestCase):
    def setUp(self):
        pgm._NUL_STRIPPED.clear()

    def test_batches_and_strips_nuls(self):
        src = _snapshot([
            ('items', 'CREATE TABLE items (id INTEGER PRIMARY KEY,'
                      ' name TEXT, blob BLOB)',
             [(1, 'a\x00b', b'x'), (2, 'c', b'y')]),
        ])
        info = src.execute('PRAGMA table_info("items")').fetchall()
        columns = [r[1] for r in info]
        col_types = [r[2] or '' for r in info]
        pg = FakePg()
        n = pgm._copy_table_rows(pg, src, 'items', columns, col_types)
        self.assertEqual(n, 2)
        self.assertEqual(pgm._NUL_STRIPPED.get('items'), 1)
        # rows ride executemany batches; NUL stripped from text while the
        # blob column stays raw bytes
        self.assertEqual(pg._batched, [[1, 'ab', b'x'], [2, 'c', b'y']])

    def test_missing_table_created_from_snapshot_ddl(self):
        src = _snapshot([
            ('lazy', 'CREATE TABLE lazy (id INTEGER PRIMARY KEY,'
                     ' note TEXT)',
             [(1, 'hi')]),
        ])
        pg = FakePg(counts={})
        info = src.execute('PRAGMA table_info("lazy")').fetchall()
        n = pgm._copy_table_rows(pg, src, 'lazy', [r[1] for r in info],
                                 [r[2] or '' for r in info])
        self.assertEqual(n, 1)
        create = [sql for sql, _ in pg.executed
                  if 'CREATE TABLE' in sql]
        # built through db_backend.translate_ddl, not the raw sqlite DDL
        self.assertTrue(any('BIGINT' in c for c in create), create)
        self.assertNotIn('CREATE TABLE lazy (id INTEGER PRIMARY KEY,'
                         ' note TEXT)', create)


class FixSequences(unittest.TestCase):
    def test_setval_per_autoincrement_table(self):
        src = _snapshot([
            ('alerts', 'CREATE TABLE alerts (id INTEGER PRIMARY KEY'
                       ' AUTOINCREMENT, ts REAL)',
             [(1, 1.0), (2, 2.0)]),
        ])
        # the AUTOINCREMENT inserts already registered alerts@2 in
        # sqlite_sequence -- no manual insert needed (a second row would
        # double-fix the sequence)
        pg = FakePg(seq_registry={'alerts': 'public.alerts_id_seq'})
        pgm._fix_sequences(pg, src)
        setvals = [p for sql, p in pg.executed if sql.startswith('SELECT setval')]
        self.assertEqual(setvals, [('public.alerts_id_seq', 7)])
        # a table with no serial sequence is skipped silently
        pg2 = FakePg(seq_registry={'alerts': None})
        pgm._fix_sequences(pg2, src)
        self.assertFalse([p for sql, p in pg2.executed
                          if sql.startswith('SELECT setval')])


class Verify(unittest.TestCase):
    def test_reports_mismatches(self):
        src = _snapshot([
            ('a', 'CREATE TABLE a (id INTEGER PRIMARY KEY)', [(1,)]),
            ('b', 'CREATE TABLE b (id INTEGER PRIMARY KEY)', [(1,)]),
        ])
        pg = FakePg(counts={'a': 1})   # b missing -> 0
        bad = pgm._verify(pg, src)
        self.assertEqual(bad, ['b'])
        self.assertEqual(pgm._verify(FakePg(counts={'a': 1, 'b': 1}),
                                     src), [])


class MainGuards(unittest.TestCase):
    def test_force_sqlite_refusal(self):
        # The refusal check runs before argparse, but argparse still
        # requires --source once reached; point it at a stub.
        with unittest.mock.patch.dict(os.environ,
                                      {'THINK_TANK_FORCE_SQLITE': '1'}), \
                unittest.mock.patch.object(
                    sys, 'argv', ['pg_migrate.py', '--source', 'x.db']):
            self.assertEqual(pgm.main(), 2)

    def test_no_dsn_refusal(self):
        with unittest.mock.patch.dict(os.environ,
                                      {'THINK_TANK_FORCE_SQLITE': '',
                                       'THINK_TANK_DB_URL': ''}), \
                unittest.mock.patch.object(
                    sys, 'argv', ['pg_migrate.py', '--source', 'x.db']):
            self.assertEqual(pgm.main(), 2)
