"""Tests for the read-only summary tool in health.py."""
import json
import sqlite3

import pytest

import health


def make_db(path, blob=None, table=True):
    """Build a minimal think-tank database at ``path``."""
    connection = sqlite3.connect(path)
    try:
        if table:
            connection.execute(
                'CREATE TABLE kv_state (id INTEGER PRIMARY KEY, blob TEXT)')
            if blob is not None:
                connection.execute(
                    'INSERT INTO kv_state (id, blob) VALUES (1, ?)',
                    (blob,))
            connection.commit()
        else:
            connection.execute('CREATE TABLE other (id INTEGER)')
            connection.commit()
    finally:
        connection.close()
    return path


def sample_state():
    """A state with in-flight tasks, a tick epoch and mixed roles."""
    return {
        'tasks': {
            'a': {'title': 'fix gate', 'status': 'in_flight'},
            'b': {'title': 'fix gate', 'status': 'in_flight'},
            'c': {'title': 'done thing', 'status': 'done'},
        },
        'sim': {'tick': 42, 'lastTickEpochS': 1700000000},
        'workQueue': ['x', 'y'],
        'agents': {'r1': {'role': 'developer'}, 'r2': {}},
        '_pendingOnboard': {'p': 1},
    }


def test_load_state_reads_saved_blob(tmp_path):
    path = make_db(tmp_path / 'tank.db', json.dumps(sample_state()))
    assert health.load_state(path) == sample_state()


def test_load_state_rejects_missing_row(tmp_path):
    path = make_db(tmp_path / 'tank.db')
    with pytest.raises(ValueError):
        health.load_state(path)


def test_load_state_rejects_non_object_state(tmp_path):
    path = make_db(tmp_path / 'tank.db', '[]')
    with pytest.raises(ValueError):
        health.load_state(path)


def test_print_summary_reports_epoch_and_shares(capsys):
    health.print_summary(sample_state())
    out = capsys.readouterr().out
    assert 'tick 42' in out
    assert '11-14 22:13 UTC' in out
    assert '= 100% of in-flight' in out
    assert "'developer': 1" in out
    assert "'seed': 1" in out
    assert 'queue depth : 2' in out


def test_print_summary_without_sim_records_not_recorded(capsys):
    health.print_summary({'tasks': {}})
    out = capsys.readouterr().out
    assert 'not recorded' in out
    assert 'top title   : []' in out


def test_main_succeeds_on_valid_database(tmp_path, capsys):
    path = make_db(tmp_path / 'tank.db', json.dumps(sample_state()))
    assert health.main(['--database', str(path)]) == 0
    assert 'last tick' in capsys.readouterr().out


def test_main_reports_unreadable_database(tmp_path, capsys):
    missing = tmp_path / 'absent.db'
    assert health.main(['--database', str(missing)]) == 1
    assert 'Cannot read' in capsys.readouterr().err


def test_main_reports_missing_table(tmp_path, capsys):
    path = make_db(tmp_path / 'tank.db', table=False)
    assert health.main(['--database', str(path)]) == 1
    assert 'Cannot read' in capsys.readouterr().err
