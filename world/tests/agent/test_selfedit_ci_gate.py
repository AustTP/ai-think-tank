"""CI gate for change requests (2026-11-07 operator direction).

A pushed window is not successful until the repo's CI run on the pushed
sha is green: a red CI reverts the push (main never sits red), an
unverifiable CI is recorded as such after the wait window. gh and git are
faked -- no network, no real repository.
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import selfedit  # noqa: E402
import serve  # noqa: E402

from _selfedit_support import (  # noqa: E402,F1
    fake_repo, _approve, _patch_player_approval, _patch_roster, _arm_edit,
    _notify_log, _fake_test_gate, _window_slot,
    _window_slot_time)


def _fire_requested_window(window_id):
    now = selfedit.time.time()
    selfedit._update_window(window_id, status='approved',
                            start_ts=now - 60, end_ts=now + 600)
    fired = selfedit.window_tick()
    assert window_id in fired


def _pushed_window(monkeypatch, fake_repo, implementer='worker',
                   validator='reviewer'):
    """Book a window, apply it behind a green gate, and validate it so the
    push path runs -- with git faked all the way through. Returns the id."""
    _, world = fake_repo
    _approve(monkeypatch)
    _patch_player_approval(monkeypatch)
    _patch_roster(monkeypatch)
    edit_id = _arm_edit(monkeypatch, world, agent=implementer)
    ok, payload = selfedit.request_window(
        implementer, _window_slot_time()[0], _window_slot_time()[1], 15,
        'ship the tuning change',
        validator)
    assert ok is True, payload
    window_id = payload['id']
    assert selfedit.resolve_window_escalation(payload['escalationId'], True)
    _fire_requested_window(window_id)
    monkeypatch.setattr(serve, '_set_dormant', lambda v: None)
    monkeypatch.setattr(serve, '_dormant', lambda: True)
    _fake_test_gate(monkeypatch, [(True, 'ALL GREEN')])
    monkeypatch.setattr(selfedit, '_git_run',
                        lambda args: (0, 'abcdef123456\n', '')
                        if args[0] == 'rev-parse' else (0, '', ''))
    monkeypatch.setattr(selfedit, '_gh_pr_open',
                        lambda branch, title, body: (
                            True, {'number': 42,
                                   'url': 'https://github.com/x/y/pull/42'}))
    applied = selfedit.apply_pass()
    assert applied == 1
    selfedit.validate_window(validator, window_id, True, 'looks right')
    return window_id


def test_pushed_window_awaits_ci(fake_repo, monkeypatch):
    wid = _pushed_window(monkeypatch, fake_repo)
    assert selfedit._window_field(wid, 'push_status') == 'awaiting_ci'
    assert selfedit._window_field(wid, 'pr_number') == 42


def test_green_gate_merges_the_pull_request(fake_repo, monkeypatch):
    wid = _pushed_window(monkeypatch, fake_repo)
    monkeypatch.setattr(selfedit, '_gh_pr_state', lambda n: {
        'state': 'OPEN',
        'statusCheckRollup': [{'name': 'gate', 'status': 'COMPLETED',
                               'conclusion': 'SUCCESS'}]})
    monkeypatch.setattr(selfedit, '_gh_pr_merge_squash',
                        lambda n, subject, body: True)
    selfedit._ci_sweep_pushed_windows()
    assert selfedit._window_field(wid, 'push_status') == 'pushed'
    assert 'merged' in (selfedit._window_field(wid, 'push_note') or '')


def test_red_gate_closes_the_pr_and_rolls_back(fake_repo, monkeypatch):
    wid = _pushed_window(monkeypatch, fake_repo)
    closes = []
    monkeypatch.setattr(selfedit, '_gh_pr_state', lambda n: {
        'state': 'OPEN',
        'statusCheckRollup': [{'name': 'gate', 'status': 'COMPLETED',
                               'conclusion': 'FAILURE'}]})
    monkeypatch.setattr(
        selfedit, '_gh_pr_close',
        lambda n, comment: closes.append((n, comment)) or True)
    selfedit._ci_sweep_pushed_windows()
    assert selfedit._window_field(wid, 'push_status') == 'failed'
    assert selfedit._window_field(wid, 'push_category') == 'unsuccessful'
    assert 'gate FAILED' in (selfedit._window_field(wid, 'push_note') or '')
    assert closes and closes[0][0] == 42


def test_unverifiable_pr_fails_closed_after_the_wait_window(
        fake_repo, monkeypatch):
    wid = _pushed_window(monkeypatch, fake_repo)
    closes = []
    monkeypatch.setattr(selfedit, '_gh_pr_state', lambda n: None)
    monkeypatch.setattr(
        selfedit, '_gh_pr_close',
        lambda n, comment: closes.append((n, comment)) or True)
    selfedit._update_window(
        wid, pushed_at=selfedit.time.time() - selfedit._PR_WAIT_TIMEOUT_S - 1)
    selfedit._ci_sweep_pushed_windows()
    assert selfedit._window_field(wid, 'push_status') == 'failed'
    assert selfedit._window_field(wid, 'push_category') == 'unsuccessful'
    assert 'unverified' in (selfedit._window_field(wid, 'push_note') or '')
    assert closes and closes[0][0] == 42


def test_pending_gate_keeps_waiting(fake_repo, monkeypatch):
    wid = _pushed_window(monkeypatch, fake_repo)
    monkeypatch.setattr(selfedit, '_gh_pr_state', lambda n: {
        'state': 'OPEN',
        'statusCheckRollup': [{'name': 'gate', 'status': 'IN_PROGRESS',
                               'conclusion': None}]})
    selfedit._ci_sweep_pushed_windows()
    assert selfedit._window_field(wid, 'push_status') == 'awaiting_ci'


def test_legacy_sha_push_still_sweeps_green(fake_repo, monkeypatch):
    """A window pushed before the PR contract (in flight at the switch)
    resolves against the pushed sha with the old contract."""
    wid = _pushed_window(monkeypatch, fake_repo)
    selfedit._update_window(wid, pr_number=None, pr_url=None)
    monkeypatch.setattr(selfedit, '_gh_run_json', lambda sha: [
        {'databaseId': 1, 'status': 'completed', 'conclusion': 'success'}])
    selfedit._ci_sweep_pushed_windows()
    assert selfedit._window_field(wid, 'push_status') == 'pushed'
    assert 'CI green' in (selfedit._window_field(wid, 'push_note') or '')


def test_legacy_sha_red_ci_reverts_the_push(fake_repo, monkeypatch):
    wid = _pushed_window(monkeypatch, fake_repo)
    selfedit._update_window(wid, pr_number=None, pr_url=None)
    calls = []
    monkeypatch.setattr(selfedit, '_gh_run_json', lambda sha: [
        {'databaseId': 1, 'status': 'completed', 'conclusion': 'failure'}])

    def fake_git(args):
        calls.append(args)
        return (0, '', '')

    monkeypatch.setattr(selfedit, '_git_run', fake_git)
    selfedit._ci_sweep_pushed_windows()
    assert selfedit._window_field(wid, 'push_status') == 'failed'
    assert selfedit._window_field(wid, 'push_category') == 'unsuccessful'
    assert 'CI failed' in (selfedit._window_field(wid, 'push_note') or '')
    assert calls[0][:2] == ['revert', '--no-edit'], calls
    assert calls[-1][:2] == ['push', 'origin'], calls
