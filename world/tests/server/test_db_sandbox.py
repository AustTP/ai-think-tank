"""Tripwire: a test process must NEVER resolve the production DSN.

On 2026-11-01 the repo .env gained THINK_TANK_DB_URL (production Postgres).
db_backend._dsn() falls back to the repo .env when the env var is unset, so
every test process started opening PRODUCTION Postgres instead of its own
isolated SQLite copy -- fixture saves clobbered the live row tables and the
whole-blob state. The guard lives in db_backend._test_sandboxed() (pytest
module present, or THINK_TANK_FORCE_SQLITE set) and tests/conftest.py sets
the env flag. If either regresses, this file fails before any fixture world
can reach production."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import db_backend  # noqa: E402


def test_test_process_never_resolves_production_dsn():
    assert db_backend._test_sandboxed() is True
    assert db_backend._dsn() in (None, ''), (
        'a test process resolved a production DSN; fixture writes would '
        f'hit {_dsn_or_env()}')
    assert db_backend.is_postgres() is False


def _dsn_or_env():
    dsn = os.environ.get('THINK_TANK_DB_URL')
    return dsn or 'the repo .env THINK_TANK_DB_URL'


def test_force_sqlite_flag_is_respected_without_pytest_module():
    """The env flag alone must force SQLite even where 'pytest' is not in
    sys.modules (embedded runners)."""
    import importlib
    env_flag = 'THINK_TANK_FORCE_SQLITE'
    old = os.environ.get(env_flag)
    try:
        os.environ[env_flag] = '1'
        fake = sys.modules.pop('pytest', None)
        try:
            assert db_backend._test_sandboxed() is True
            assert db_backend.is_postgres() is False
        finally:
            if fake is not None:
                sys.modules['pytest'] = fake
    finally:
        if old is None:
            os.environ.pop(env_flag, None)
        else:
            os.environ[env_flag] = old


def test_boolean_sum_does_not_double_wrap_a_case_body():
    # Live 2026-12-22 (nora's team_digest readout): the Postgres translator
    # wrapped an already-CASE'd SUM body again -- SUM(CASE WHEN ok=1 ...)
    # became SUM(CASE WHEN CASE WHEN ok=1 ...), and Postgres rejected the
    # integer CASE body ("argument of CASE/WHEN must be type boolean"). The
    # translation only fires on the bare SQLite idiom SUM(col = x).
    import db_backend
    already = ('SELECT COUNT(*), COALESCE(SUM(CASE WHEN ok=1 THEN 1 ELSE 0 END), 0) '
               'FROM decision_tape WHERE ts > ?')
    assert db_backend._translate_boolean_sum(already) == already
    bare = 'SELECT SUM(ok = 1) FROM decision_tape'
    out = db_backend._translate_boolean_sum(bare)
    assert 'CASE WHEN ok = 1 THEN 1 ELSE 0 END' in out


def test_compat_row_slice_semantics_match_sqlite3_row():
    """sqlite3.Row supports slices (row[1:] -> tuple of values). CompatRow
    promised the same semantics but raised KeyError on any slice -- so
    _rag_index_pass's known-index build (`tuple(r[1:])`) failed on Postgres
    ONLY, the swallowed failure left known={}, every pass re-ranked all
    candidates, the walk-order head of the Library monopolized the budget,
    and deliverables were never indexed (the near-duplicate hint went blind
    2026-11-16..12-02)."""
    row = db_backend.CompatRow(['a', 'b', 'c', 'd'], ['x', 'y', 'z', 'w'])
    assert tuple(row[1:]) == ('b', 'c', 'd')
    assert tuple(row[:2]) == ('a', 'b')
    assert tuple(row[::2]) == ('a', 'c')
    assert row[0] == 'a'
    assert row['y'] == 'b'
    assert row[-1] == 'd'
    assert list(row) == ['a', 'b', 'c', 'd']
