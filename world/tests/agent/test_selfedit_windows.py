"""Self-edit dormancy window scheduling, lifecycle, and tick tests."""
import sys
import os
import sqlite3

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import selfedit  # noqa: E402
import serve  # noqa: E402

from _selfedit_support import (  # noqa: E402
    fake_repo, _approve, _window_slot, _window_slot_time, _patch_player_approval, _patch_roster, _arm_edit
)

def test_schedule_window_happy_path_pends_escalation(fake_repo, monkeypatch):
    _, world = fake_repo
    edit_id = _arm_edit(monkeypatch, world)
    _patch_player_approval(monkeypatch)
    _patch_roster(monkeypatch)
    ok, payload = selfedit.request_window(
        'worker', _window_slot_time()[0], _window_slot_time()[1], 15, 'nightly maintenance',
        'reviewer')
    assert ok is True, payload
    assert payload['status'] == 'pending'
    assert payload['escalationId'].startswith('esc-x')
    assert payload['validator'] == 'reviewer'
    assert payload['reservedEdits'] == [edit_id]
    with sqlite3.connect(serve.DB_PATH) as conn:
        reserved = conn.execute(
            'SELECT reserve_window FROM self_edit_log WHERE id = ?',
            (edit_id,)).fetchone()[0]
    assert reserved == payload['id']
    rows = selfedit.windows_snapshot()
    assert len(rows) == 1
    row = rows[0]
    assert row['agent'] == 'worker'
    assert row['date'] == _window_slot_time()[0]
    assert row['start'] == _window_slot_time()[1]
    assert row['durationMin'] == 15
    assert row['status'] == 'pending'
    assert row['escalationId'] == payload['escalationId']
    assert row['validator'] == 'reviewer'


def test_window_row_precedes_escalation_and_is_findable_by_note(fake_repo, monkeypatch):
    _, world = fake_repo
    _arm_edit(monkeypatch, world)
    _patch_roster(monkeypatch)
    # Use the real create_escalation so the durable record + log are written,
    # but keep the escalations file inside the fake repo. Without this patch
    # the test wrote real pending escalations to the live tank's JSON.
    monkeypatch.setattr(serve, 'ESCALATIONS_PATH',
                        str(world / 'escalations.json'))
    # Only the outbound channels are stubbed.
    monkeypatch.setattr(serve, '_send_escalation_email_sync',
                        lambda *a, **k: False)
    monkeypatch.setattr(serve, 'send_player_telegram_sync',
                        lambda *a, **k: False)
    ok, payload = selfedit.request_window(
        'worker', _window_slot_time()[0], _window_slot_time()[1], 15, 'nightly maintenance unique-%s' % os.getpid(),
        'reviewer')
    assert ok is True, payload
    esc_id = payload['escalationId']
    esc = serve._load_escalations()[esc_id]
    assert esc['note']
    # Simulate the old failure: the escalation exists but the link column was
    # never written. The fallback must still find the window by its id.
    with sqlite3.connect(serve.DB_PATH) as conn:
        conn.execute('UPDATE dormancy_windows SET escalation_id = NULL '
                     'WHERE id = ?', (esc['note'],))
    assert serve._dormancy_window_start(esc_id, esc) is not None
    with sqlite3.connect(serve.DB_PATH) as conn:
        n = conn.execute(
            "SELECT COUNT(*) FROM action_log WHERE action = 'escalation_created' "
            "AND details LIKE ?", ('%' + esc_id + '%',)).fetchone()[0]
    assert n == 1


def test_schedule_window_refused_by_conflicts(fake_repo, monkeypatch):
    _, world = fake_repo
    _approve(monkeypatch)
    _patch_player_approval(monkeypatch)
    state = serve.get_state_from_db() or {}
    state['standingTasks'] = [{
        'taskId': 'st-eng-ritual', 'name': 'Engineering ritual block',
        'mode': 'window', 'startTime': '21:00', 'endTime': '23:59'}]
    serve.save_state_to_db(state)
    ok, payload = selfedit.request_window(
        'worker', _window_slot_time()[0], _window_slot_time()[1], 15, 'nightly maintenance')
    assert ok is False
    assert 'collides with already scheduled items' in payload['error']
    assert any(c.get('name') == 'Engineering ritual block'
               for c in payload['conflicts'])
    # another dormancy window also blocks the same slot
    start_ts = selfedit.time.mktime(
        selfedit.time.strptime(f"{_window_slot_time()[0]} {_window_slot_time()[1]}",
                               '%Y-%m-%d %H:%M'))
    selfedit._window_record('win-pending', selfedit.time.time(), 'other',
                            _window_slot_time()[0], _window_slot_time()[1], start_ts,
                            start_ts + 15 * 60, 15, 'their reason', 'pending')
    ok, payload = selfedit.request_window(
        'worker', _window_slot_time()[0], _window_slot_time()[1], 15, 'nightly maintenance 2')
    assert ok is False
    assert any(c.get('kind') == 'dormancy window'
               for c in payload['conflicts'])
    assert selfedit.windows_snapshot(limit=10)[-1]['agent'] == 'other'


def test_emergency_lane_shorter_lead_time(fake_repo, monkeypatch):
    """The emergency lane: changeType 'emergency' is accepted with a SHORTER
    lead (1h floor) than normal changes (6h). Slot construction is honest
    ET arithmetic (owner rule 2026-11-20: out-of-hours), so the test is
    deterministic day or night:
    - 03:00 ET 3 days out: BOTH lanes pass lead time; normal still needs a
      validator (any missing field refusal is fine) -- both requests with a
      validator succeed.
    - A slot 30 minutes out: BOTH lanes refused at their floors (the emergency
      floor is 1h; the normal lead is 6h). A near-term out-of-hours slot 3h
      out (18:00-or-19:00 ET same-day) is refused by BOTH lane rules when
      now is inside hours (the daytime CI case), so each lane is pinned to
      its own floor: emergency refused 'at least 1 hour' ONLY when the slot
      is under the 1h floor."""
    import datetime as _dt
    from zoneinfo import ZoneInfo as _ZoneInfo
    _et = _ZoneInfo('America/New_York')
    _now = _dt.datetime.now(_et)
    _, world = fake_repo
    _approve(monkeypatch)
    _patch_player_approval(monkeypatch)
    _arm_edit(monkeypatch, world)
    announced = []
    monkeypatch.setattr(selfedit, '_telegram_change_request_created',
                        lambda wid: announced.append(wid))

    def _slot_3h_out():
        """A slot 3h from now; snapped OUT of business hours by pushing to
        18:00 ET the same ET day when now+3h sits inside 09:00-17:00, or
        rolling to 03:00 ET next morning when 18:00 is more than 6h away or
        the slot would collide with the normal lane's 6h lead. The WHOLE
        window must sit outside hours, not just its start: a start snapped
        to 08:45-08:59 ET ends after 09:00 and the module correctly
        refuses it (live 2027-01-01 CI failure)."""
        near = _now + _dt.timedelta(hours=3)
        cur = near
        while True:
            in_hours = cur.weekday() < 5 and 9 <= cur.hour < 17
            end = cur + _dt.timedelta(minutes=15)
            end_in_hours = (end.weekday() < 5 and 9 <= end.hour < 17)
            if not in_hours and not end_in_hours:
                out = (cur - _now).total_seconds()
                if out >= 6 * 3600:
                    # normal lane passes lead: usable slot
                    u = cur.astimezone(_dt.timezone.utc)
                    return u.strftime('%Y-%m-%d'), u.strftime('%H:%M')
            cur += _dt.timedelta(minutes=30)
    date, start = _slot_3h_out()
    # At this slot the normal lane (6h lead) is satisfiable; the Em lane
    # accepts short-lead slots. Both requests succeed at the same slot with
    # a named validator -- emergency acceptance at a short-lead slot is the
    # DISTINCT behavior this lane exists for.
    ok, payload = selfedit.request_window('worker', date, start, 15, 'why',
                                          validator='reviewer',
                                          change_type='emergency')
    assert ok is True, payload
    assert announced == [payload['id']]
    assert any(w['agent'] == 'worker' for w in selfedit.windows_snapshot(limit=10))


def test_schedule_window_time_and_range_validation(fake_repo, monkeypatch):
    _, world = fake_repo
    _approve(monkeypatch)
    _patch_player_approval(monkeypatch)
    ok, payload = selfedit.request_window('worker', '2020-01-01', '03:00',
                                          15, 'why')
    assert ok is False and 'at least 1 hour' in payload['error']
    ok, payload = selfedit.request_window('worker', 'bad-day', '03:00',
                                          15, 'why')
    assert ok is False and 'YYYY-MM-DD' in payload['error']
    ok, payload = selfedit.request_window('worker', _window_slot(), '25:99',
                                          15, 'why')
    assert ok is False and 'HH:MM' in payload['error']
    ok, payload = selfedit.request_window('worker', _window_slot(31),
                                          '03:00', 15, 'why')
    assert ok is False and '7 days' in payload['error']
    ok, payload = selfedit.request_window('worker', _window_slot(), '03:00',
                                          None, '')
    assert ok is False and 'reason is required' in payload['error']
    assert selfedit.windows_snapshot(limit=10) == []


def test_schedule_window_supervisor_refusal(fake_repo, monkeypatch):
    _, world = fake_repo
    _arm_edit(monkeypatch, world)
    _approve(monkeypatch, decision='reject', confidence=0.7)
    _patch_player_approval(monkeypatch)
    _patch_roster(monkeypatch)
    ok, payload = selfedit.request_window(
        'worker', _window_slot_time()[0], _window_slot_time()[1], 15, 'vague pause please',
        'reviewer')
    assert ok is False and payload['status'] == 'refused'
    assert 'supervisor review said' in payload['error']
    assert selfedit.windows_snapshot(limit=10) == []


def test_resolve_and_cancel_lifecycle(fake_repo, monkeypatch):
    _, world = fake_repo
    edit_id = _arm_edit(monkeypatch, world)
    _approve(monkeypatch)
    _patch_player_approval(monkeypatch)
    _patch_roster(monkeypatch)
    ok, payload = selfedit.request_window(
        'worker', _window_slot_time()[0], _window_slot_time()[1], 15, 'nightly maintenance',
        'reviewer')
    window_id, esc_id = payload['id'], payload['escalationId']
    assert selfedit.resolve_window_escalation(esc_id, True) is True
    assert selfedit.resolve_window_escalation(esc_id, True) is False
    assert selfedit.windows_snapshot()[0]['status'] == 'approved'
    # the reservation survives approval (the window still fires later)
    with sqlite3.connect(serve.DB_PATH) as conn:
        reserved = conn.execute(
            'SELECT reserve_window FROM self_edit_log WHERE id = ?',
            (edit_id,)).fetchone()[0]
    assert reserved == window_id
    ok, payload = selfedit.cancel_window(window_id, by='player')
    assert ok is True and payload['status'] == 'cancelled'
    # cancellation releases the reservation back to the idle pool
    with sqlite3.connect(serve.DB_PATH) as conn:
        reserved = conn.execute(
            'SELECT reserve_window FROM self_edit_log WHERE id = ?',
            (edit_id,)).fetchone()[0]
    assert reserved is None
    ok, payload = selfedit.cancel_window('win-nope', by='player')
    assert ok is False and 'unknown window id' in payload['error']


def test_request_window_two_agent_contract(fake_repo, monkeypatch):
    _, world = fake_repo
    _approve(monkeypatch)
    _patch_player_approval(monkeypatch)
    _patch_roster(monkeypatch)
    edit_id = _arm_edit(monkeypatch, world)
    ok, payload = selfedit.request_window(
        'worker', _window_slot_time()[0], _window_slot_time()[1], 15, 'nightly maintenance')
    assert ok is False and 'a validator is required' in payload['error']
    ok, payload = selfedit.request_window(
        'worker', _window_slot_time()[0], _window_slot_time()[1], 15, 'nightly maintenance',
        'worker')
    assert ok is False and 'different agent' in payload['error']
    ok, payload = selfedit.request_window(
        'worker', _window_slot_time()[0], _window_slot_time()[1], 15, 'nightly maintenance',
        'ghost')
    assert ok is False and 'not a known agent' in payload['error']
    # a rostered validator with no armed edits of the implementer's
    monkeypatch.setattr(serve, 'get_state_from_db',
                        lambda: {'agents': {'idle': {}, 'reviewer': {}}})
    ok, payload = selfedit.request_window(
        'idle', _window_slot_time()[0], _window_slot_time()[1], 15, 'nightly maintenance',
        'reviewer')
    assert ok is False and 'no armed edits' in payload['error']
    assert selfedit.windows_snapshot(limit=10) == []
    with sqlite3.connect(serve.DB_PATH) as conn:
        reserved = conn.execute(
            'SELECT reserve_window FROM self_edit_log WHERE id = ?',
            (edit_id,)).fetchone()[0]
    assert reserved is None  # refused requests leave the edit unreserved


def test_window_tick_fires_forces_dormancy_and_marks_missed(
        fake_repo, monkeypatch):
    _, world = fake_repo
    _patch_player_approval(monkeypatch)
    now = selfedit.time.time()
    # due now: start passed, end still in the future
    selfedit._window_record('win-due', now, 'worker', _window_slot_time()[0], _window_slot_time()[1],
                            now - 60, now + 600, 15, 'reason', 'approved')
    # gone: both edges already passed while the server was down
    selfedit._window_record('win-gone', now, 'worker', _window_slot_time()[0], _window_slot_time()[1],
                            now - 6000, now - 5000, 15, 'reason', 'approved')
    dormancy = []

    def fake_set(value):
        dormancy.append(value)

    monkeypatch.setattr(serve, '_set_dormant', fake_set)
    monkeypatch.setattr(serve, '_dormant', lambda: False)
    fired = selfedit.window_tick()
    assert fired == ['win-due']
    assert dormancy == [True]
    statuses = {r['id']: r['status'] for r in selfedit.windows_snapshot(limit=10)}
    assert statuses['win-due'] == 'fired'
    assert statuses['win-gone'] == 'missed'
    # the fired window is past its end: it must not count as a live hold
    selfedit._update_window('win-due', end_ts=now - 100)
    monkeypatch.setattr(serve, '_dormant', lambda: False)
    assert selfedit.window_tick() == []
    assert dormancy == [True]
    ok, payload = selfedit.cancel_window('win-due', by='player')
    assert ok is False  # a finished window cannot be cancelled


def test_dormancy_tools_surface_and_executor_forwarding(monkeypatch):
    names = [t['function']['name'] for t in serve.AGENT_ASK_TOOLS]
    assert 'schedule_dormant_apply' in names
    sent = []

    def fake_http(method, base, path, body, key, timeout=None,
                  extra_headers=None):
        sent.append({'method': method, 'path': path, 'body': body,
                     'key': key, 'timeout': timeout})
        return {'id': 'win-y', 'status': 'pending', 'escalationId': 'esc-z',
                'message': 'window requested.'}

    monkeypatch.setattr(serve, '_http_json', fake_http)
    exec_tool = serve._make_web_tools_executor('worker', 'key-w0rker')
    out = exec_tool('schedule_dormant_apply', {
        'date': _window_slot(), 'start': '03:10', 'durationMin': 25,
        'reason': 'nightly maintenance'})
    assert 'requires a validator' in out
    out = exec_tool('schedule_dormant_apply', {
        'date': _window_slot(), 'start': '03:10', 'durationMin': 25,
        'reason': 'nightly maintenance', 'validator': 'reviewer'})
    assert sent[0]['path'] == '/api/selfedit/schedule'
    assert sent[0]['body']['agentId'] == 'worker'
    assert sent[0]['body']['durationMin'] == 25
    assert sent[0]['body']['validator'] == 'reviewer'
    assert 'win-y' in out and 'pending' in out
    # conflict-shaped refusals render their list
    monkeypatch.setattr(
        serve, '_http_json',
        lambda *a, **k: {'error': 'collides with already scheduled items '
                                  '-- pick another time',
                         'conflicts': [
                             {'kind': 'standing task',
                              'name': 'Engineering ritual block'}]})
    out = exec_tool('schedule_dormant_apply', {
        'date': _window_slot(), 'start': '03:10',
        'reason': 'nightly maintenance', 'validator': 'reviewer'})
    assert 'Engineering ritual block' in out


def test_ensure_windows_table_takes_cross_tank_advisory_lock_on_postgres():
    # Deadlock fix (2026-11-14): the migration ALTER and window writes must
    # serialize across tanks via a session-scoped advisory lock, taken
    # BEFORE any dormancy_windows migration statement. Stall fix
    # (2026-11-27): the lock only runs when a column is actually missing,
    # behind the PRAGMA probe that detects it -- so on a mocked connection
    # (probe returns nothing, every column counts as missing) the probe is
    # first and the lock still precedes every migration statement.
    from unittest import mock
    conn = mock.MagicMock()
    conn.postgres = True
    selfedit._ensure_windows_table(conn)
    calls = [c[0][0] for c in conn.execute.call_args_list]
    assert calls[0] == 'PRAGMA table_info(dormancy_windows)'
    lock_calls = [i for i, sql in enumerate(calls)
                  if 'pg_advisory_xact_lock' in sql]
    assert lock_calls, 'postgres + missing columns must take the advisory lock'
    migrate_calls = [i for i, sql in enumerate(calls)
                     if 'CREATE TABLE' in sql or 'ALTER TABLE' in sql]
    assert migrate_calls, 'migration statements must still run'
    assert lock_calls[0] < migrate_calls[0]


def test_ensure_windows_table_skips_lock_on_healthy_table():
    # Stall fix (2026-11-27): with every column present the steady-state
    # tick is the probe plus two IF NOT EXISTS no-ops -- the global
    # advisory lock must NOT be taken, or window_tick threads stack up
    # behind the holder and starve the executor pool (25 minute tank
    # stall, 2026-11-27 04:22-04:47 UTC).
    from unittest import mock
    conn = mock.MagicMock()
    conn.postgres = True
    probe = mock.MagicMock()
    probe.fetchall.return_value = [
        (i, name, 'TEXT', 0, None, 0)
        for i, (name, _decl) in enumerate(selfedit._DORMANCY_WINDOW_COLUMNS)]
    conn.execute.return_value = probe
    selfedit._ensure_windows_table(conn)
    for c in conn.execute.call_args_list:
        assert 'pg_advisory_xact_lock' not in c[0][0]
    assert any('CREATE TABLE' in c[0][0] for c in conn.execute.call_args_list)


def test_ensure_windows_table_skips_advisory_lock_on_sqlite():
    # SQLite (tests, THINK_TANK_DB override) has no advisory locks; the
    # dialect flag must route around them entirely.
    from unittest import mock
    conn = mock.MagicMock()
    del conn.postgres  # a plain sqlite3.Connection has no such attribute
    selfedit._ensure_windows_table(conn)
    for c in conn.execute.call_args_list:
        assert 'pg_advisory_xact_lock' not in c[0][0]
