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


def _pipeline_failed(tid, now, title, note='blocked: request failed: timed out '
                                          'Existing workspace preserved.'):
    # The content pipeline auto-close marks its card 'done' plus
    # _pipelineFailedAt so the orphan sweep stops re-issuing it -- a
    # pipeline rejection, never a completion.
    return {'id': tid, 'status': 'done', '_pipelineFailedAt': now,
            'title': title, 'note': note}


def test_pipeline_failed_storm_suppresses_the_family():
    # Live 2026-12-02: 61 [BUG] re-mints auto-closed 'request failed: timed
    # out' in 7h. The old scan saw none of them (status 'done' + transient
    # note), so the family minted forever. Ten churned runs for one
    # title-root family inside the storm window must pause minting.
    now = int(time.time() * 1000)
    title = ('[BUG] Felix ([DELEGATE] Diagnose blocked audit spike report '
             'contract): # Blocked audit spike: task-37412 report contract')
    state = {'tasks': {
        f'task-{i}': _pipeline_failed(f'task-{i}', now - i * 60_000, title)
        for i in range(10)
    }}
    info = sim._card_pattern_suppressed(state, {'title': title}, now)
    assert info is not None, 'the storm tier must see pipeline-failed churn'
    assert info['storm'] is True
    assert info['failures'] == 10


def test_nine_churned_runs_do_not_storm_suppress():
    now = int(time.time() * 1000)
    title = '[BUG] dune ([DELEGATE] Weatherstation evidence gaps): # tail'
    state = {'tasks': {
        f'task-{i}': _pipeline_failed(f'task-{i}', now - i * 60_000, title)
        for i in range(9)
    }}
    assert sim._card_pattern_suppressed(state, {'title': title}, now) is None


def test_storm_churn_ages_out_of_the_window():
    now = int(time.time() * 1000)
    title = '[BUG] Gregory ([DELEGATE] Route repeated empty fix closures): # t'
    state = {'tasks': {
        # ten churned runs, but all older than the 6h storm window
        f'task-{i}': _pipeline_failed(
            f'task-{i}', now - 7 * 60 * 60_000 - i * 60_000, title)
        for i in range(10)
    }}
    assert sim._card_pattern_suppressed(state, {'title': title}, now) is None


def test_storm_suppressed_card_stays_transient():
    # The pause note must not convert a provider outage into the strict 24h
    # freeze: a storm-suppressed card carries a 'timed out' note and counts
    # toward the storm tier only.
    now = int(time.time() * 1000)
    state = {'tasks': {
        'task-1': _pipeline_failed('task-1', now, 'storm family title'),
    }, 'agents': {'ada': {}}}
    info = {'key': 'title:storm family title', 'failures': 10, 'storm': True,
            'taskIds': ['task-1']}
    sim._stop_card_pattern(state, state['tasks']['task-1'], info, 'ada')
    card = state['tasks']['task-1']
    assert sim._failure_is_transient(card), \
        'the storm pause note must read as transient'
    assert 'churned' in card['failNote']


def test_storm_stop_full_path(monkeypatch):
    # The storm tier has never fired in production (strict fires first on
    # non-transient failures), so its full stop path must be pinned by test:
    # pause failNote + do-not-mint nextAction on the card, digest-only alert
    # saying "Paused minting ... churned runs in 6h", no direct Telegram ping.
    import serve
    calls = []
    logs = []
    monkeypatch.setattr(serve, 'send_player_telegram_sync',
                        lambda subject, body: calls.append((subject, body)) or True)
    monkeypatch.setattr(sim, '_log_governance', lambda *a, **k: logs.append(('gov',) + a))
    monkeypatch.setattr(sim, '_append_mailbox', lambda *a, **k: None)
    monkeypatch.setattr(serve, 'log_action',
                        lambda *a, **k: logs.append(('log',) + a))
    now = int(time.time() * 1000)
    card = _pipeline_failed('task-1', now, 'storm family title')
    state = {'tasks': {'task-1': card}, 'agents': {'ada': {}}}
    info = {'key': 'title:storm family title', 'failures': 10, 'storm': True,
            'taskIds': ['task-1']}
    sim._stop_card_pattern(state, card, info, 'ada')
    assert card['status'] == 'blocked'
    assert card['blockedReason'] == 'pattern_suppressed'
    assert 'Pattern paused after 10 churned runs in 6h' in card['failNote']
    assert 'Do not mint a replacement' in card['nextAction']
    assert calls == [], 'storm suppression must not ping Telegram directly'
    rows = [c for c in logs if c[0] == 'log' and c[2] == 'telegram_digest_only']
    assert len(rows) == 1
    assert 'Paused minting cards' in str(rows[0][3])
    assert 'churned runs in 6h' in str(rows[0][3])
    gov = [c for c in logs if c[0] == 'gov'
           and c[3] == 'card_pattern_suppressed']
    assert len(gov) == 1
    assert gov[0][4].get('storm') is True, 'the governance row must mark storm'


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


def test_operator_freeze_lift_admits_minting(monkeypatch):
    """2026-12-19: CARD_PATTERN_FREEZE_LIFT lifts a strict freeze early when
    the operator has fixed the underlying contract defect (live: the work
    sandbox image lacked the repo's requirements, so every worker died on
    `import serve`; the fix shipped before the 24h window aged out)."""
    # Hermetic against the ambient env: the container carried
    # CARD_PATTERN_FREEZE_LIFT=Land one PR from the live incident, and
    # monkeypatch.context() restores TO that ambient value, re-arming the
    # valve inside the test. Clear it for the whole test first.
    monkeypatch.delenv('CARD_PATTERN_FREEZE_LIFT', raising=False)
    now = int(time.time() * 1000)
    state = {'tasks': {
        'task-1': _failed('task-1', now, title='Land one PR dropping Muse from rotation'),
        'task-2': _failed('task-2', now, title='Fix: Land one PR dropping Muse from rotation'),
        'task-3': _failed('task-3', now, title='Fix: Land one PR dropping Muse from rotation'),
    }}
    task = {'title': 'Fix: Land one PR dropping Muse from rotation'}
    with monkeypatch.context() as m:
        m.setenv('CARD_PATTERN_FREEZE_LIFT', 'Land one PR')
        assert sim._card_pattern_suppressed(state, task, now) is None
    # without the valve the same ledger still freezes the pattern
    info = sim._card_pattern_suppressed(state, task, now)
    assert info is not None and info['failures'] == 3
    # a valve naming a DIFFERENT pattern does not lift this one
    with monkeypatch.context() as m:
        m.setenv('CARD_PATTERN_FREEZE_LIFT', 'something else entirely')
        info = sim._card_pattern_suppressed(state, task, now)
        assert info is not None
    # issue-keyed freezes lift by key fragment too
    state_key = {'tasks': {
        'task-1': _failed('task-1', now, issue='IRIS-7'),
        'task-2': _failed('task-2', now, issue='IRIS-7'),
        'task-3': _failed('task-3', now, issue='IRIS-7'),
    }}
    with monkeypatch.context() as m:
        m.setenv('CARD_PATTERN_FREEZE_LIFT', 'iris-7')
        assert sim._card_pattern_suppressed(
            state_key, {'issueKey': 'IRIS-7', 'title': 'x'}, now) is None


def test_freeze_lift_with_unset_or_blank_valve_changes_nothing(monkeypatch):
    now = int(time.time() * 1000)
    state = {'tasks': {
        'task-1': _failed('task-1', now, title='Land one PR dropping Muse from rotation'),
        'task-2': _failed('task-2', now, title='Fix: Land one PR dropping Muse from rotation'),
        'task-3': _failed('task-3', now, title='Fix: Land one PR dropping Muse from rotation'),
    }}
    task = {'title': 'Fix: Land one PR dropping Muse from rotation'}
    monkeypatch.delenv('CARD_PATTERN_FREEZE_LIFT', raising=False)
    info = sim._card_pattern_suppressed(state, task, now)
    assert info is not None and info['failures'] == 3
    monkeypatch.setenv('CARD_PATTERN_FREEZE_LIFT', '   ')
    info = sim._card_pattern_suppressed(state, task, now)
    assert info is not None
