"""Adaptive suppression: a repeatedly failing card pattern stops minting."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import sim  # noqa: E402


def _failed(tid, now, issue=None, title=None, status='failed'):
    task = {'id': tid, 'status': status, 'failedAt': now,
            'assignedTo': 'ada', 'title': title or ('Fix: ' + tid)}
    if issue:
        task['issueKey'] = issue
    return task


def test_two_failures_do_not_suppress():
    now = int(time.time() * 1000)
    state = {'tasks': {'task-1': _failed('task-1', now, issue='IRIS-1'),
                       'task-2': _failed('task-2', now - 1000, issue='IRIS-1')}}
    assert sim._card_pattern_suppressed(
        state, {'issueKey': 'IRIS-1', 'title': 'x'}, now) is None


def test_three_failures_suppress_the_issue():
    now = int(time.time() * 1000)
    state = {'tasks': {
        'task-1': _failed('task-1', now, issue='IRIS-1'),
        'task-2': _failed('task-2', now - 1000, issue='IRIS-1'),
        'task-3': _failed('task-3', now - 2000, issue='IRIS-1', status='blocked'),
    }}
    info = sim._card_pattern_suppressed(
        state, {'issueKey': 'IRIS-1', 'title': 'x'}, now)
    assert info is not None
    assert info['key'] == 'issue:IRIS-1'
    assert info['failures'] == 3


def test_new_issue_key_is_not_suppressed():
    now = int(time.time() * 1000)
    state = {'tasks': {
        'task-1': _failed('task-1', now, issue='IRIS-1'),
        'task-2': _failed('task-2', now, issue='IRIS-1'),
        'task-3': _failed('task-3', now, issue='IRIS-1'),
    }}
    assert sim._card_pattern_suppressed(
        state, {'issueKey': 'IRIS-2', 'title': 'x'}, now) is None


def test_title_fallback_strips_fix_prefixes():
    now = int(time.time() * 1000)
    state = {'tasks': {
        'task-1': _failed('task-1', now, title='Fix: Fix: Act on mail'),
        'task-2': _failed('task-2', now, title='Fix: Act on mail'),
        'task-3': _failed('task-3', now, title='Act on mail (retry 2)'),
    }}
    info = sim._card_pattern_suppressed(
        state, {'title': 'Fix: Act on mail'}, now)
    assert info is not None
    assert info['key'] == 'title:Act on mail'


def test_stop_card_pattern_alerts_once_per_window(monkeypatch):
    # Digest-only (operator direction 2026-11-09): the suppression is the
    # loop stopper working, so it must NOT ping Telegram immediately. It
    # logs one telegram_digest_only row per pattern per window, which the
    # 30-min digest scan reads (action in telegram_sent/digest_only).
    import serve
    calls = []
    logs = []
    monkeypatch.setattr(serve, 'send_player_telegram_sync',
                        lambda subject, body: calls.append((subject, body)) or True)
    monkeypatch.setattr(sim, '_log_governance', lambda *a, **k: None)
    monkeypatch.setattr(sim, '_append_mailbox', lambda *a, **k: None)
    monkeypatch.setattr(serve, 'log_action',
                        lambda *a, **k: logs.append(a))
    now = int(time.time() * 1000)
    state = {'tasks': {
        'task-1': {'id': 'task-1', 'status': 'failed', 'failedAt': now,
                   'assignedTo': 'ada', 'issueKey': 'IRIS-1',
                   'title': 'Reset cards'},
    }, 'agents': {'ada': {}}}
    info = {'key': 'issue:IRIS-1', 'failures': 3, 'taskIds': ['task-1']}
    sim._stop_card_pattern(state, state['tasks']['task-1'], info, 'ada')
    sim._stop_card_pattern(
        state, {'id': 'task-2', 'assignedTo': 'ada', 'issueKey': 'IRIS-1',
                'title': 'Reset cards again'}, info, 'ada')
    assert calls == [], 'suppression must not ping Telegram directly'
    rows = [c for c in logs
            if c[1] == 'telegram_digest_only' and 'issue:IRIS-1' in str(c[2])]
    assert len(rows) == 1, 'one digest-only log row per pattern per window'


def test_transient_transport_failures_do_not_count():
    # Provider timeouts and model-call dropouts are the transport-recovery
    # machinery's job, not card-contract defects: they must not freeze a
    # card pattern (prog-2's piece titles froze on restart churn + provider
    # timeouts, stranding the whole program).
    now = int(time.time() * 1000)
    state = {'tasks': {
        'task-1': _failed('task-1', now, issue='IRIS-1'),
        'task-2': _failed('task-2', now - 1000, issue='IRIS-1'),
        'task-3': {**_failed('task-3', now - 2000, issue='IRIS-1'),
                   'failNote': 'Model connection failed; retry scheduled.'},
    }}
    assert sim._card_pattern_suppressed(
        state, {'issueKey': 'IRIS-1', 'title': 'x'}, now) is None
    # a genuine contract failure beside transients still counts
    state['tasks']['task-3']['failNote'] = 'no reportPath or task note'
    info = sim._card_pattern_suppressed(
        state, {'issueKey': 'IRIS-1', 'title': 'x'}, now)
    assert info is not None and info['failures'] == 3


def test_failure_ledger_cannot_be_split_across_namespaces():
    # 2026-12-01 (the DEV-205 [AUDIT] scan pump): the issue-linked copies and
    # the re-planned unlinked copies logged their failures under DIFFERENT
    # keys -- 'issue:DEV-205' vs 'title:<root>' -- so neither namespace alone
    # reached the 3-failure limit and the pump minted for hours. An
    # issueKey-carrying card must ALSO count under its title root: the union
    # suppresses regardless of which namespace the failures landed in.
    now = int(time.time() * 1000)
    root = '[AUDIT] Hourly village scan: read the failure surface'
    state = {'tasks': {
        # two failures under the issue key
        'task-a': _failed('task-a', now, issue='DEV-205', title=root),
        'task-b': _failed('task-b', now - 1000, issue='DEV-205', title=root),
        # one failure under the bare title root (unlinked copy)
        'task-c': _failed('task-c', now - 2000, title=root),
    }}
    info = sim._card_pattern_suppressed(
        state, {'issueKey': 'DEV-205', 'title': root}, now)
    assert info is not None, 'union across key namespaces must suppress'
    assert info['failures'] == 3
    assert info['key'] == 'issue:DEV-205'
    # and the mirror direction: a title-rooted query sees the issue failures
    info2 = sim._card_pattern_suppressed(state, {'title': root}, now)
    assert info2 is not None and info2['failures'] == 3


def test_distinct_roots_do_not_cross_count():
    # The union must not over-block unrelated patterns: a card whose title
    # root differs counts separately.
    now = int(time.time() * 1000)
    state = {'tasks': {
        'task-a': _failed('task-a', now, issue='DEV-205', title='alpha'),
        'task-b': _failed('task-b', now - 1000, title='beta'),
    }}
    assert sim._card_pattern_suppressed(
        state, {'issueKey': 'DEV-205', 'title': 'alpha'}, now) is None
    assert sim._card_pattern_suppressed(state, {'title': 'beta'}, now) is None


def test_failure_ledger_records_and_matches_the_key_union():
    # 2026-12-01 follow-up: the DEV-205 split survived in the LEDGER path.
    # Archived failures recorded only their PRIMARY key, so an issue-linked
    # failure landed as 'issue:X' and a later unlinked copy of the same root
    # (keyset {'title:R'}) missed it -- the durable counter re-split the
    # namespaces the live-row scan no longer splits. Ledger entries must
    # record the full key union and match by intersection.
    now = int(time.time() * 1000)
    root = '[AUDIT] Hourly village scan: read the failure surface'
    task = {'id': 'task-a', 'status': 'failed', 'failedAt': now,
            'assignedTo': 'ada', 'title': root, 'issueKey': 'DEV-205'}
    state = {'tasks': {}, '_repairFailureLog': []}
    for i in range(3):
        sim._record_repair_failure(
            state, {**task, 'id': f'task-a{i}'}, now - i)
    entry = state['_repairFailureLog'][0]
    assert entry['keys'] == ['issue:DEV-205', 'title:' + root], entry
    assert entry['key'] == 'issue:DEV-205'
    # An unlinked copy of the same root sees the archived issue failures.
    info = sim._card_pattern_suppressed(
        state, {'issueKey': 'DEV-205', 'title': root}, now + 1)
    assert info is not None and info['failures'] == 3
    # And the mirror: an issue-keyed query still counts them.
    info2 = sim._card_pattern_suppressed(state, {'title': root}, now + 1)
    assert info2 is not None and info2['failures'] == 3


def test_legacy_ledger_entries_match_by_intersection():
    # Pre-union entries carry only the primary 'key'; they must still count
    # when a queried card's keyset contains it.
    now = int(time.time() * 1000)
    state = {'tasks': {}, '_repairFailureLog': [
        {'key': 'issue:DEV-205', 'root': 'whatever',
         'taskId': f'task-old-{i}', 'ts': now - 1000 - i}
        for i in range(3)
    ]}
    info = sim._card_pattern_suppressed(
        state, {'issueKey': 'DEV-205', 'title': 'alpha'}, now)
    assert info is not None and info['failures'] == 3
