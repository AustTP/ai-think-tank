"""db_backend translation-layer tests (no live Postgres).

The dual-backend adapter's SQL translation surface is pure string
machinery; the psycopg2 wrappers are exercised with fake connections and
cursors. Everything runs with the test sandbox active, so _dsn() is empty
and no statement can reach a real server.
"""
import os
import sqlite3
import sys
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import db_backend as db  # noqa: E402


# ---- placeholder + literal scanning ----

def test_translate_placeholders_outside_literals():
    assert db._translate_placeholders(
        "SELECT * FROM t WHERE a = ? AND b = 'x?y'") == \
        "SELECT * FROM t WHERE a = %s AND b = 'x?y'"
    assert db._translate_placeholders(
        "SELECT 'a''b?c' FROM t WHERE a = ?") == \
        "SELECT 'a''b?c' FROM t WHERE a = %s"
    assert db._translate_placeholders('SELECT "col?x" FROM t WHERE a = ?') \
        == 'SELECT "col?x" FROM t WHERE a = %s'
    assert db._translate_placeholders('no placeholders') == 'no placeholders'


def test_translate_placeholders_unclosed_literal():
    # An unterminated literal must not loop forever; the rest is literal.
    out = db._translate_placeholders("SELECT 'unclosed FROM t WHERE a = ?")
    assert out == "SELECT 'unclosed FROM t WHERE a = ?"
    out = db._translate_placeholders('SELECT "unclosed WHERE a = ?')
    assert '?' not in out.split('"', 1)[0]


# ---- DDL translation ----

def test_translate_ddl_autoincrement_and_types():
    ddl = db.translate_ddl(
        'CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT,'
        ' n INTEGER, x REAL, blob BLOB, v VARCHAR(30), n2 INTEGER'
        ' PRIMARY KEY)')
    assert 'BIGSERIAL PRIMARY KEY' in ddl
    assert 'DOUBLE PRECISION' in ddl
    assert 'blob bytea' in ddl
    assert 'TEXT' in ddl
    assert 'BIGINT PRIMARY KEY' in ddl


def test_translate_ddl_blob_type_position_only():
    # kv_state.blob is a COLUMN NAME; only the type position rewrites.
    ddl = db.translate_ddl(
        'CREATE TABLE kv_state (blob BLOB NOT NULL, ts REAL)')
    assert 'blob bytea NOT NULL' in ddl
    ddl = db.translate_ddl('CREATE TABLE t (blob TEXT)')
    assert '(blob TEXT' in ddl
    # blob in DEFAULT/UNIQUE-adjacent type position still rewrites.
    assert ' bytea' in db.translate_ddl('CREATE TABLE t (b BLOB UNIQUE)')


# ---- INSERT OR REPLACE / IGNORE ----

def _catalog_with(table, cols, pks, serials=()):
    c = db._Catalog()
    c._tables[table] = {col: 'text' for col in cols}
    c._pks[table] = list(pks)
    c._serials[table] = list(serials)
    return c


def test_insert_replace_becomes_upsert():
    c = _catalog_with('kv_state', ['k', 'blob'], ['k'])
    out = c.translate('INSERT OR REPLACE INTO kv_state (k, blob) VALUES (?, ?)')
    assert out.startswith('INSERT INTO kv_state (k, blob) VALUES (%s, %s)')
    assert 'ON CONFLICT (k) DO UPDATE SET blob = EXCLUDED.blob' in out


def test_insert_replace_without_column_list_uses_catalog():
    c = _catalog_with('t', ['id', 'a'], ['id'])
    out = c.translate('INSERT OR REPLACE INTO t VALUES (?, ?)')
    assert 'DO UPDATE SET a = EXCLUDED.a' in out


def test_insert_replace_all_pk_is_do_nothing():
    c = _catalog_with('t', ['id'], ['id'])
    out = c.translate('INSERT OR REPLACE INTO t (id) VALUES (?)')
    assert 'ON CONFLICT DO NOTHING' in out


def test_insert_replace_unknown_table_left_alone():
    c = _catalog_with('t', ['id'], ['id'])
    sql = 'INSERT OR REPLACE INTO ghost (id) VALUES (?)'
    out = c.translate(sql)
    assert out.startswith('INSERT OR REPLACE INTO ghost')
    assert 'ON CONFLICT' not in out


def test_insert_ignore_adds_conflict_nothing():
    c = _catalog_with('t', ['id'], ['id'])
    out = c.translate('INSERT OR IGNORE INTO t (id) VALUES (?);')
    assert out.startswith('INSERT INTO t (id) VALUES (%s)')
    assert out.endswith('ON CONFLICT DO NOTHING;')
    # An existing ON CONFLICT clause is preserved, not duplicated.
    out = c.translate('INSERT OR IGNORE INTO t (id) VALUES (?)'
                      ' ON CONFLICT (id) DO NOTHING;')
    assert out.count('ON CONFLICT') == 1


# ---- assignment casts ----

def test_cast_columns_update_and_insert():
    c = db._Catalog()
    c._tables = {'t': {'a': 'text', 'n': 'integer', 'id': 'integer'}}
    # UPDATE assignments get casts; WHERE-side placeholders stay untyped.
    out = c.translate('UPDATE t SET a = ?, n = ? WHERE id = ?')
    assert 'a = %s::text' in out
    assert 'n = %s::bigint' in out
    assert 'id = %s' in out
    # INSERT: the rewrite anchors on the statement head, which ends at the
    # VALUES keyword, so insert placeholders pass through uncast (pinned
    # behavior; Postgres infers from the column in practice).
    out = c.translate('INSERT INTO t (a, n) VALUES (?, ?)')
    assert out == 'INSERT INTO t (a, n) VALUES (%s, %s)'


def test_cast_columns_skips_default_values_and_unknown_tables():
    c = db._Catalog()
    c._tables = {'t': {'a': 'text'}}
    out = c.translate('INSERT INTO t (a) DEFAULT VALUES')
    assert '::text' not in out
    out = c.translate('INSERT INTO ghost (a) VALUES (?)')
    assert '::text' not in out


def test_cast_columns_update_parenthesized_assignment_untouched():
    c = db._Catalog()
    c._tables = {'t': {'a': 'text'}}
    out = c.translate("UPDATE t SET a = (SELECT f(x, ?)) WHERE id = 1")
    assert '::text' not in out


# ---- strftime / boolean sum / sqlite_master ----

def test_translate_strftime_epoch_and_formats():
    assert 'FLOOR(EXTRACT(EPOCH FROM now()))::bigint' in \
        db._translate_strftime("strftime('%s', 'now')")
    out = db._translate_strftime("strftime('%Y-%m-%d', x)")
    assert "to_char(x, 'YYYY-MM-DD')" in out
    assert db._translate_strftime('SELECT 1') == 'SELECT 1'
    # Unknown format passes through.
    assert db._translate_strftime("strftime('%q', x)") == "strftime('%q', x)"


def test_translate_boolean_sum():
    out = db._translate_boolean_sum('SELECT SUM(status = 0) FROM t')
    assert 'SUM(CASE WHEN status = 0 THEN 1 ELSE 0 END)' in out
    out = db._translate_boolean_sum('SELECT SUM(n) FROM t')
    assert 'SUM(n)' in out


def test_translate_sqlite_master_shapes():
    out = db._translate_sqlite_master(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='x'")
    assert 'information_schema.tables' in out
    assert "table_type = 'BASE TABLE'" in out
    assert 'table_name' in out
    assert "table_schema = 'public'" in out
    out = db._translate_sqlite_master(
        'SELECT name FROM sqlite_master')
    assert "table_type" not in out
    assert "table_schema = 'public'" in out


def test_translate_sqlite_master_order_by_keeps_schema_filter_in_where():
    # Live 2026-12-29 (read_db_records op=tables on PG): the schema filter
    # was appended AFTER "ORDER BY name", producing
    # "ORDER BY table_name AND table_schema = 'public'" and PG's
    # "argument of AND must be type boolean" error on every tables listing.
    out = db._translate_sqlite_master(
        "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
    assert "table_schema = 'public'" in out
    assert 'ORDER BY table_name AND' not in out
    assert out.index("AND table_schema") < out.index('ORDER BY')
    assert out.strip().endswith('table_name')


def test_translate_sqlite_master_view_type():
    out = db._translate_sqlite_master(
        "SELECT 1 FROM sqlite_master WHERE type='view' AND name = 'v'")
    assert "table_type = 'VIEW'" in out


# ---- literal percent escaping ----

def test_escape_literal_percent():
    out = db._escape_literal_percent(
        "SELECT * FROM t WHERE details LIKE '%\"blocked\"%' AND a = %s")
    assert "LIKE '%%\"blocked\"%%'" in out
    assert out.count('%s') == 1
    assert db._escape_literal_percent('SELECT 1') == 'SELECT 1'
    out = db._escape_literal_percent("SELECT 'it''s 100%' FROM t WHERE a = %s")
    assert "it''s 100%%" in out


# ---- error mapping ----

def test_as_sqlite_error_maps_pg_classes():
    psycopg2 = __import__('psycopg2')
    from psycopg2 import errors as pge
    exc = pge.UniqueViolation()
    assert isinstance(db._as_sqlite_error(exc), sqlite3.IntegrityError)
    exc = pge.UndefinedTable()
    assert isinstance(db._as_sqlite_error(exc), sqlite3.OperationalError)
    exc = pge.DivisionByZero()
    assert isinstance(db._as_sqlite_error(exc), sqlite3.DatabaseError)
    plain = RuntimeError('nope')
    assert db._as_sqlite_error(plain) is plain


# ---- CompatRow ----

def test_compat_row_sqlite_semantics():
    row = db.CompatRow((1, 'a', 3.5), ('id', 'name', 'x'))
    assert row[0] == 1 and row['name'] == 'a'
    assert tuple(row[1:]) == ('a', 3.5)
    assert row.keys() == ['id', 'name', 'x']
    assert len(row) == 3
    assert list(row) == [1, 'a', 3.5]
    assert bool(row) is True
    assert bool(db.CompatRow((), ())) is False
    assert 'a' in repr(row)


# ---- cursors over fakes ----

class _FakeCursor:
    def __init__(self, rows=None, description=(('k',),), status=''):
        self.rows = list(rows or [])
        self.description = description
        self.statusmessage = status
        self.rowcount = len(self.rows)
        self.executed = []
        self.closed = False

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    def fetchall(self):
        rows, self.rows = self.rows, []
        return rows

    def executemany(self, sql, seq):
        self.executed.append((sql, list(seq)))

    def close(self):
        self.closed = True


class _FakeCatalog:
    def __init__(self):
        self._tables = {'t': {'k': 'text'}}
        self.column_calls = []

    def refresh(self, conn, table=None):
        pass

    def column_types(self, table):
        self.column_calls.append(table)
        return {'k': 'text'}

    def pk_columns(self, table):
        return ['k']

    def translate(self, sql):
        return sql.replace('?', '%s')

    def adapt_params(self, sql, params):
        return tuple(params) if params else params

    def maybe_add_returning(self, sql, table):
        return sql

    def serial_columns(self, table):
        return []


def test_noop_and_table_info_cursors():
    noop = db._NoopCursor()
    assert noop.fetchone() is None and noop.fetchall() == []
    assert list(noop) == [] and noop.lastrowid is None
    assert noop.description is None
    noop.close()
    ti = db._TableInfoCursor([('row',)])
    assert ti.fetchone() == ('row',)
    assert ti.fetchall() == [('row',)]
    assert list(ti) == [('row',)]


def test_compat_cursor_wraps_rows_and_reads():
    fake = _FakeCursor(rows=[(1,), (2,)])
    cur = db.CompatCursor(fake, _FakeCatalog())
    rows = cur.fetchall()
    assert rows[0][0] == 1 and rows[0]['k'] == 1
    assert rows[1].keys() == ['k']
    assert cur.description == (('k',),)
    assert cur.rowcount == 2
    cur.close()
    assert fake.closed


def test_compat_cursor_fetchone_none_and_iter():
    cur = db.CompatCursor(_FakeCursor(rows=[]), _FakeCatalog())
    assert cur.fetchone() is None
    fake = _FakeCursor(rows=[(1,), (2,)])
    cur = db.CompatCursor(fake, _FakeCatalog())
    assert [r[0] for r in cur] == [1, 2]


def test_compat_cursor_pragma_table_info():
    catalog = _FakeCatalog()
    cur = db.CompatCursor(_FakeCursor(), catalog)
    out = cur.execute('PRAGMA table_info(t)')
    rows = out.fetchall()
    assert rows and rows[0]['name'] == 'k'
    assert rows[0]['pk'] == 1


def test_compat_cursor_pragma_journal_mode_is_noop():
    cur = db.CompatCursor(_FakeCursor(), _FakeCatalog())
    out = cur.execute('PRAGMA journal_mode=WAL')
    assert isinstance(out, db._NoopCursor)


def test_compat_cursor_begin_is_noop():
    cur = db.CompatCursor(_FakeCursor(), _FakeCatalog())
    out = cur.execute('BEGIN IMMEDIATE')
    assert isinstance(out, db._NoopCursor)


def test_compat_cursor_read_only_guard():
    db.set_read_only(True)
    try:
        cur = db.CompatCursor(_FakeCursor(), _FakeCatalog())
        try:
            cur.execute('DELETE FROM t WHERE k = ?', ('a',))
            assert False, 'write allowed in read-only mode'
        except sqlite3.OperationalError as e:
            assert 'read-only' in str(e)
        # SELECT passes (needs a ctrl cursor for the savepoint wrapper).
        cur2 = db.CompatCursor(_FakeCursor(), _FakeCatalog(), pg_conn=type(
            'C', (), {'cursor': lambda self: _FakeCursor()})())
        out = cur2.execute('SELECT * FROM t')
        assert out is cur2
        # SELECT-only writes rejected through executemany too.
        cur = db.CompatCursor(_FakeCursor(), _FakeCatalog())
        try:
            cur.executemany('UPDATE t SET k = ?', [('a',)])
            assert False, 'executemany write allowed in read-only mode'
        except sqlite3.OperationalError:
            pass
    finally:
        db.set_read_only(False)
    # The flag toggles both ways: writes work again afterwards.
    cur3 = db.CompatCursor(_FakeCursor(), _FakeCatalog(), pg_conn=type(
        'C', (), {'cursor': lambda self: _FakeCursor()})())
    assert cur3.execute('DELETE FROM t WHERE k = ?', ('a',)) is cur3


def test_set_read_only_toggles_module_flag():
    db.set_read_only(True)
    assert db._READONLY is True
    db.set_read_only(False)
    assert db._READONLY is False


def test_compat_cursor_executemany_translates_and_adapts():
    fake = _FakeCursor(description=None)
    catalog = _FakeCatalog()
    cur = db.CompatCursor(fake, catalog)
    result = cur.executemany('INSERT INTO t (k) VALUES (?)',
                             [('a',), ('b',)])
    assert result is cur
    assert fake.executed[0][0] == 'INSERT INTO t (k) VALUES (%s)'
    assert fake.executed[0][1] == [('a',), ('b',)]
    assert len(fake.executed) == 1


def test_compat_cursor_execute_savepoint_success_and_failure():
    fake = _FakeCursor(rows=[(9,)], description=(('id',),),
                       status='INSERT 0 1')
    catalog = _FakeCatalog()
    catalog.serial_columns = lambda table: ['id']
    cur = db.CompatCursor(fake, catalog, pg_conn=type(
        'C', (), {'cursor': lambda self: _FakeCursor()})())
    out = cur.execute('INSERT INTO t (k) VALUES (?)', ('a',))
    assert out is cur
    ctrl_sqls = [c[0] for c in cur._ctrl_cursor().executed]
    assert ctrl_sqls[0] == 'SAVEPOINT _rea_sp'
    assert ctrl_sqls[-1] == 'RELEASE SAVEPOINT _rea_sp'
    assert cur.lastrowid == 9


def test_compat_cursor_execute_maps_pg_error_to_sqlite():
    from psycopg2 import errors as pge
    real_cur = _FakeCursor()

    def boom(sql, params=None):
        raise pge.UndefinedTable('missing table')
    real_cur.execute = boom
    cur = db.CompatCursor(real_cur, _FakeCatalog(), pg_conn=type(
        'C', (), {'cursor': lambda self: _FakeCursor()})())
    try:
        cur.execute('INSERT INTO ghost (k) VALUES (?)', ('a',))
        assert False
    except sqlite3.OperationalError as e:
        assert 'missing table' in str(e)
        # The savepoint was rolled back and released around the failure.
        ctrl_sqls = [c[0] for c in cur._ctrl_cursor().executed]
        assert 'ROLLBACK TO SAVEPOINT _rea_sp' in ctrl_sqls
        assert 'RELEASE SAVEPOINT _rea_sp' in ctrl_sqls


def test_compat_cursor_lastrowid_absent_when_not_serial():
    fake = _FakeCursor(rows=[(9,)], description=(('id',),),
                       status='INSERT 0 1')
    catalog = _FakeCatalog()
    catalog.serial_columns = lambda table: []
    cur = db.CompatCursor(fake, catalog, pg_conn=type(
        'C', (), {'cursor': lambda self: _FakeCursor()})())
    cur.execute('INSERT INTO t (k) VALUES (?)', ('a',))
    assert cur.lastrowid is None


def test_compat_cursor_refreshes_catalog_for_new_table():
    catalog = _FakeCatalog()
    catalog.refresh_called = []
    catalog.refresh = lambda conn, table=None: catalog.refresh_called.append(
        table)
    cur = db.CompatCursor(_FakeCursor(), catalog, pg_conn=type(
        'C', (), {'cursor': lambda self: _FakeCursor()})())
    cur.execute('INSERT OR REPLACE INTO newtable (k) VALUES (?)', ('a',))
    assert catalog.refresh_called and catalog.refresh_called[0] is None


def test_compat_cursor_refresh_on_create_table():
    catalog = _FakeCatalog()
    calls = []
    catalog.refresh = lambda conn, table=None: calls.append(table)
    cur = db.CompatCursor(_FakeCursor(), catalog, pg_conn=type(
        'C', (), {'cursor': lambda self: _FakeCursor()})())
    cur.execute('CREATE TABLE IF NOT EXISTS brand (k TEXT)')
    assert calls == ['brand']
    cur.execute('ALTER TABLE old ADD COLUMN x TEXT')
    assert calls[-1] == 'old'


# ---- table_of_insert / script splitter ----

def test_table_of_insert():
    assert db.table_of_insert('INSERT INTO t (a) VALUES (1)') == 't'
    # Quoted table names are outside the _IDENT grammar: None (pinned).
    assert db.table_of_insert('insert into "Quoted" VALUES (1)') is None
    assert db.table_of_insert('SELECT 1') is None


def test_split_sql_script():
    script = '''
-- a comment; with a semicolon
CREATE TABLE a (x TEXT); /* block; comment */
INSERT INTO a VALUES ('x;y');
'''
    parts = db._split_sql_script(script)
    assert len(parts) == 2
    assert "INSERT INTO a VALUES ('x;y')" in parts[1]
    assert db._split_sql_script('   ') == []
    assert db._split_sql_script('SELECT 1') == ['SELECT 1']
    assert db._split_sql_script("SELECT 'a;b'; SELECT 2") == \
        ["SELECT 'a;b'", ' SELECT 2']


# ---- CompatConnection over fakes ----

def _fake_pg_conn():
    conn = unittest.mock.MagicMock()
    conn.cursor.return_value = _FakeCursor()
    return conn


def test_compat_connection_execute_and_commit():
    raw = _fake_pg_conn()
    raw.cursor.return_value = _FakeCursor(rows=[(1,)])
    conn = db.CompatConnection(raw, _FakeCatalog())
    assert conn.postgres is True
    conn.row_factory = None  # accepted
    out = conn.execute('SELECT 1')
    assert out.fetchone() is not None
    conn.commit()
    raw.commit.assert_called_once()
    conn.rollback()
    raw.rollback.assert_called_once()
    conn.close()
    raw.rollback.assert_called_with()


def test_compat_connection_close_returns_to_pool():
    raw = _fake_pg_conn()
    pool = unittest.mock.MagicMock()
    conn = db.CompatConnection(raw, _FakeCatalog(), pool=pool)
    conn.close()
    pool.putconn.assert_called_once_with(raw)


def test_compat_connection_close_swallows_rollback_errors():
    raw = _fake_pg_conn()
    raw.rollback.side_effect = RuntimeError('dead')
    conn = db.CompatConnection(raw, _FakeCatalog())
    conn.close()   # rollback failure is suppressed
    raw = _fake_pg_conn()
    raw.close.side_effect = RuntimeError('dead')
    conn = db.CompatConnection(raw, _FakeCatalog())
    try:
        conn.close()
        assert False, 'close errors are not suppressed'
    except RuntimeError:
        pass


def test_compat_connection_executescript_runs_each_statement():
    raw = _fake_pg_conn()
    conn = db.CompatConnection(raw, _FakeCatalog())
    conn.executescript("CREATE TABLE a (x TEXT); INSERT INTO a VALUES ('y');")
    stmts = [sql for sql, _p in raw.cursor.return_value.executed
             if 'SAVEPOINT' not in sql]
    assert any('CREATE TABLE a' in s for s in stmts)
    assert any("INSERT INTO a VALUES ('y')" in s for s in stmts)


def test_compat_connection_execute_batch_sequential_sqlite_path():
    raw = _fake_pg_conn()
    conn = db.CompatConnection(raw, _FakeCatalog())
    conn.postgres = False
    conn.execute_batch('INSERT INTO t (k) VALUES (?)',
                       [('a',), ('b',)])
    stmts = [sql for sql, _p in raw.cursor.return_value.executed]
    assert any('INSERT INTO t' in s for s in stmts)


def test_compat_connection_execute_batch_pipelined():
    from psycopg2.extras import execute_batch as real_eb
    calls = []
    with unittest.mock.patch(
            'psycopg2.extras.execute_batch',
            side_effect=lambda *a, **k: calls.append((a, k))):
        raw = _fake_pg_conn()
        conn = db.CompatConnection(raw, _FakeCatalog())
        conn.execute_batch(
            "INSERT INTO t (k) VALUES (?)", [('a',), (None,)], page_size=5)
    assert calls, 'execute_batch not invoked'
    assert calls[0][1]['page_size'] == 5


def test_compat_connection_execute_batch_params_prepared():
    from psycopg2.extras import execute_batch as real_eb
    calls = []
    with unittest.mock.patch(
            'psycopg2.extras.execute_batch',
            side_effect=lambda cur, sql, rows, **k: calls.append(rows)):
        raw = _fake_pg_conn()
        conn = db.CompatConnection(raw, _FakeCatalog())
        conn.execute_batch('INSERT INTO t (k) VALUES (?)', [('a',), ('b',)])
    assert calls and calls[0] == [('a',), ('b',)]


def test_compat_connection_execute_batch_escapes_percent():
    from psycopg2.extras import execute_batch as real_eb
    seen = []
    with unittest.mock.patch(
            'psycopg2.extras.execute_batch',
            side_effect=lambda cur, sql, rows, **k: seen.append(sql)):
        raw = _fake_pg_conn()
        conn = db.CompatConnection(raw, _FakeCatalog())
        conn.execute_batch(
            "SELECT * FROM t WHERE k LIKE '%x%' AND a = ?", [('a',)])
    assert seen and '%%x%%' in seen[0]


# ---- Catalog metadata over fake introspection ----

def _catalog_conn(cols, pks, serials, tables=('t',)):
    calls = {'n': 0}

    class Cur:
        def execute(self, sql, params=None):
            calls['last'] = sql

        def fetchone(self):
            return None

        def fetchall(self):
            sql = calls.get('last', '')
            if 'information_schema.tables ' in sql and 'table_name' in sql:
                return [(t,) for t in tables]
            if 'column_name, data_type' in sql:
                return cols
            if 'constraint_type' in sql:
                return [(p,) for p in pks]
            if 'nextval' in sql:
                return [(s,) for s in serials]
            return []

        def close(self):
            pass
    return type('C', (), {'cursor': lambda self: Cur()})()


def test_catalog_refresh_full_sweep_and_lookup():
    c = db._Catalog()
    c.refresh(_catalog_conn([('k', 'text')], ['k'], []))
    assert c.column_types('T') == {'k': 'text'}
    assert c.pk_columns('t') == ['k']
    assert c.serial_columns('t') == []
    assert c.column_types('ghost') == {}


def test_catalog_refresh_incremental_single_table():
    c = db._Catalog()
    c.refresh(_catalog_conn([('k', 'text')], ['k'], ['k']),
              table='t')
    assert c.serial_columns('t') == ['k']
    assert 't' in c._tables and 'ghost' not in c._tables


def test_catalog_translate_and_adapt_params():
    c = _catalog_with('t', ['k'], ['k'])
    assert c.adapt_params('SELECT 1', None) is None
    assert c.adapt_params('SELECT 1', {'a': 1}) == {'a': 1}
    out = c.adapt_params('SELECT %s', [True, 2, 'x'])
    assert out == (1, 2, 'x')
    out = c.adapt_params('SELECT %s', ('a',))
    assert out == ('a',)
    assert c.maybe_add_returning('SELECT 1', None) == 'SELECT 1'
    out = c.maybe_add_returning('INSERT INTO t (k) VALUES (%s);', 't')
    assert 'RETURNING' not in out   # k is not serial
    c._serials['t'] = ['id']
    out = c.maybe_add_returning('INSERT INTO t (k) VALUES (%s)', 't')
    assert out.endswith('RETURNING id')
    out = c.maybe_add_returning('INSERT INTO t (k) VALUES (%s) RETURNING k',
                                't')
    assert out.count('RETURNING') == 1


def test_catalog_ctrl_cursor_cached():
    c = db._Catalog()
    raw = _fake_pg_conn()
    c._conn = raw
    a = c.ctrl()
    b = c.ctrl()
    assert a is b


# ---- DSN + sandbox + module-level knobs ----

def test_dsn_is_empty_under_pytest():
    assert db._test_sandboxed() is True
    assert db._dsn() in ('', None)


def test_dsn_env_override_when_not_sandboxed(monkeypatch):
    monkeypatch.setattr(db, '_test_sandboxed', lambda: False)
    monkeypatch.setenv('THINK_TANK_DB_URL', 'postgresql://x/y')
    db._dsn.__dict__.pop('cache', None)
    try:
        assert db._dsn() == 'postgresql://x/y'
    finally:
        db._dsn.__dict__.pop('cache', None)


def test_dsn_reads_repo_env_when_not_sandboxed(monkeypatch):
    monkeypatch.setattr(db, '_test_sandboxed', lambda: False)
    monkeypatch.delenv('THINK_TANK_DB_URL', raising=False)
    db._dsn.__dict__.pop('cache', None)
    try:
        first = db._dsn()
        # Repo .env (if present) may carry a production DSN; either way the
        # process-wide cache sticks and a second read skips the file.
        assert first in ('', None) or first.startswith('postgresql')
        db._dsn.cache = 'postgresql://cached-sentinel'
        assert db._dsn() == 'postgresql://cached-sentinel'
    finally:
        db._dsn.__dict__.pop('cache', None)


def test_dsn_survives_unreadable_env_file(monkeypatch, tmp_path):
    monkeypatch.setattr(db, '_test_sandboxed', lambda: False)
    monkeypatch.delenv('THINK_TANK_DB_URL', raising=False)
    db._dsn.__dict__.pop('cache', None)

    def boom(*a, **k):
        raise OSError('unreadable')
    env_path = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(db.__file__))), '.env')
    real_open = open

    def fake_open(path, *a, **k):
        if str(path) == env_path:
            raise OSError('unreadable')
        return real_open(path, *a, **k)
    try:
        with unittest.mock.patch('builtins.open', side_effect=fake_open):
            assert db._dsn() in ('', None)
    finally:
        db._dsn.__dict__.pop('cache', None)


def test_connect_sqlite_passthrough(tmp_path, monkeypatch):
    target = str(tmp_path / 'sandbox.db')
    monkeypatch.setenv('THINK_TANK_DB', target)
    conn = db.connect()
    conn.execute('CREATE TABLE probe (x INTEGER)')
    conn.execute('INSERT INTO probe VALUES (1)')
    row = conn.execute('SELECT x FROM probe').fetchone()
    assert row[0] == 1
    conn.close()


def test_connect_postgres_unavailable_raises(monkeypatch):
    # A dead-endpoint DSN in a non-sandboxed process -> PostgresUnavailable.
    monkeypatch.setattr(db, '_test_sandboxed', lambda: False)
    monkeypatch.setenv('THINK_TANK_DB_URL', 'postgresql://nobody@127.0.0.1:1/x')
    saved_pool = db._POOL
    db._POOL = None
    try:
        try:
            db.connect()
            assert False, 'expected PostgresUnavailable'
        except db.PostgresUnavailable:
            pass
    finally:
        db._POOL = saved_pool


def test_is_postgres_false_in_tests():
    assert db.is_postgres() is False


def test_prime_session_sets_gucs_and_survives_failure():
    raw = _fake_pg_conn()
    db._prime_session(raw)
    executed = [sql for sql, _p in raw.cursor.return_value.executed]
    assert any('statement_timeout' in s for s in executed)
    assert any('idle_in_transaction_session_timeout' in s for s in executed)
    bad = _fake_pg_conn()
    bad.cursor.side_effect = RuntimeError('dead')
    db._prime_session(bad)   # must not raise


def test_apply_socket_timeouts_tolerant():
    raw = unittest.mock.MagicMock()
    raw.fileno.return_value = -1
    db._apply_socket_timeouts(raw)
    raw.fileno.return_value = None
    db._apply_socket_timeouts(raw)
    raw.fileno.side_effect = RuntimeError('no fd')
    db._apply_socket_timeouts(raw)
    # A real fd gets the options set on a detached socket.
    import socket as _socket
    a, b = _socket.socketpair()
    try:
        raw2 = unittest.mock.MagicMock()
        raw2.fileno.return_value = a.fileno()
        db._apply_socket_timeouts(raw2)
    finally:
        a.close()
        b.close()


def test_checkout_falls_back_to_unpooled():
    saved_pool = db._POOL
    db._POOL = None
    try:
        with unittest.mock.patch.object(
                db, '_get_pool', side_effect=RuntimeError('pool wedged')), \
                unittest.mock.patch(
                    'psycopg2.connect',
                    return_value=_fake_pg_conn()) as connect_mock:
            raw, pool = db._checkout('postgresql://fake')
            assert pool is None
            assert connect_mock.call_args.kwargs['connect_timeout'] == 10
            assert 'statement_timeout' in \
                connect_mock.call_args.kwargs['options']
    finally:
        db._POOL = saved_pool


def test_get_pool_builds_threaded_pool():
    saved_pool = db._POOL
    db._POOL = None
    try:
        import psycopg2.pool as pgpool
        with unittest.mock.patch.object(
                pgpool, 'ThreadedConnectionPool',
                return_value=object()) as pool_cls:
            out = db._get_pool('postgresql://fake')
            assert out is not None
            assert pool_cls.call_args.args[1] >= 2
            # Second call reuses the same pool.
            assert db._get_pool('postgresql://fake') is out
    finally:
        db._POOL = saved_pool


def test_get_pool_bad_max_env_falls_back():
    saved_pool = db._POOL
    db._POOL = None
    try:
        import psycopg2.pool as pgpool
        with unittest.mock.patch.dict(os.environ,
                                      {'THINK_TANK_PG_POOL_MAX': 'bogus'}), \
                unittest.mock.patch.object(
                    pgpool, 'ThreadedConnectionPool',
                    return_value=object()) as pool_cls:
            db._get_pool('postgresql://fake')
            assert pool_cls.call_args.args[1] >= 2
    finally:
        db._POOL = saved_pool
