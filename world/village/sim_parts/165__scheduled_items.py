"""Scheduled items engine (2026-11-07): owner-role recurring cards.

Counterpart to serve_parts/425_scheduled_items.py, which stores
state['scheduledItems'] ({title, ownerRole, cadence, deliverable, ...}).
Each sim pass this engine checks every enabled item: when its cadence is
due, it resolves the owner role to live agent(s), asks serve to land any
bound digest (the regional VP's Telegram alert scan reads a daily digest
file, so the card needs only read_library_file), and mints ONE directed
card per owner through queue_work -- so dedup, refinement, the assignment
lane, and the completion gate all apply unchanged. While the previous
instance is still open, queue_work's twin check skips the mint; when it
closes, the next due pass mints the next instance.

Operator direction (2026-11-07): the seeded standing item is each
regional VP's DAILY Telegram alert scan -- read the last 24h of alerts,
triage which were real issues the tank should have handled itself, and
file one issue per genuine problem for the owning director.
"""
import time

SCHEDULED_CADENCE_MS = {
    '30min': 30 * 60 * 1000,
    'hourly': 3600 * 1000,
    'daily': 24 * 3600 * 1000,
    'weekly': 7 * 24 * 3600 * 1000,
    'monthly': 30 * 24 * 3600 * 1000,
    'quarterly': 91 * 24 * 3600 * 1000,
}

# Failure breaker (OpenBot/Rakazo steal 2026-12-01): ten consecutive failed
# outcomes switch a scheduled item off rather than burn model spend forever.
# A "failed outcome" is a minted card that later refused completion, was
# abandoned after its attempt cap, or hit its budget ceiling -- the events
# the completion/refusal paths already log under the item's
# feature=scheduled:<id> marker. The streak counts those; skips (a quiet
# digest window, a role with no live holder) are not failures and reset
# nothing. A completed card resets the streak (the breaker's own contract,
# which shipped unimplemented -- until the feature marker survived the
# queue round trip in Dec 2026, refusals never even reached the sweep).
_SCHEDULED_FAILURE_LIMIT = 10
_SCHEDULED_FEATURE_PREFIX = 'scheduled:'
_SCHEDULED_TRACKED_ACTIONS = frozenset({
    'task_completion_refused', 'work_item_abandoned',
    'task_budget_exhausted', 'task_budget_stopped'})
# The success side of "consecutive": a feature-tagged completed card clears
# the item's streak, so a scan that fails 1-in-5 runs keeps working while an
# outage cluster (refusals with no completions between them) reaches the
# limit and switches the item off (ELI-5/6, 2026-12-16).
_SCHEDULED_COMPLETION_ACTION = 'task_completed'

# Operator-directed seed: created once on the first pass that sees NO
# scheduledItems key at all (the key's ABSENCE is the first-boot marker).
# After that the operator's list is authoritative -- deleting the seed in
# the UI keeps it deleted, because a present (even empty) list never
# re-seeds.
_SCHEDULED_SEED_ITEM = {
    'id': 'sch-rvp-telegram-digest',
    'title': ('[AUDIT] Daily Telegram alert review: triage the last 24h of '
              'alerts and file real issues'),
    'ownerRole': 'regional-vp',
    'cadence': 'daily',
    'deliverable': 'report',
    'taskType': 'report',
    'instructions': (
        'Read the Telegram alert digest in the Library (the source file '
        'is named in your task instructions; one file per scan, scans '
        'accumulate), then triage every alert class: '
        'which were REAL issues the tank should have handled itself (recurring '
        'failure classes, alerts that fired for conditions already resolved, '
        'alerts that should have routed to a director instead of the operator)? '
        'The digest also carries a "Internal tank signals" section -- '
        'governance events (pattern suppressions, repeat-failure freezes, cap '
        'closures, walk-churn storms, hollow grades, failed content threads, '
        'sweeps that could not run) that never paged the operator. Triage '
        'those the same way: file ONE issue per genuine problem for the owning '
        'director, with the action name and task id in the issue. '
        'Do not re-litigate one-off failures the tank '
        'already recovered from, and do not re-litigate alert classes already '
        'covered by an OPEN issue from a previous scan.\n\n'
        'Client isolation (2026-12-16): never read, search, quote, or '
        'summarize anything under library/clients/ -- client-engagement '
        'material never reaches the digest or the Telegram channel (your '
        'tools also refuse it; this rule covers indirect mentions).\n\n'
        'VALUE-ADD RECAP (operator directive, 2026-12-16): every digest '
        'carries a recap of what the daily ingest actually contributed. Read '
        "yesterday's ingest files -- "
        'library/ingested/sources/arxiv/<yesterday>/ and '
        "library/ingested/sources/reddit/<yesterday>/ (skip if absent). For "
        "each paper and post, ONE line: its value-add for the tank -- what "
        "it teaches, what it could change, or plainly 'no value add'. Close "
        'the section with one overall verdict line. Keep it honest: an '
        'empty or low-value day says so; no padding.\n\n'
        'Scan frequency: you own this decision. When alert volume stays '
        'quiet for a day, slow the scan (hourly/daily) with an api_call '
        'PATCH /api/schedules/item/sch-rvp-telegram-digest using your '
        'agent key (directors are operator-gated); if the gate refuses, '
        'retry with a clearer purpose, else file the request as an issue '
        'for the chief of staff. During an integration program or an '
        'alert fire, keep the scan fast.'),
    'enabled': True,
    'lastRunAtMs': 0,
}

# Operator direction (2026-11-20): the RVP is the village's LangSmith -- an
# HOURLY proactive hunt, not just the daily alert triage. Constitution rule 9
# names the regional VP the owner of the village surface (GET /api/ops/failures
# for machinery/systemic failures). This seed makes that scan a standing item:
# every hour the RVP reads the failure surface and routes each actionable
# pattern to the OWNING DIRECTOR as directed work (constitution: an issue the
# RVP noticed and did not route is the RVP's miss). Digest findings and scan
# findings must not duplicate: the scan instructions say to skip anything an
# open issue already covers.
_SCHEDULED_VILLAGE_SCAN_ITEM = {
    'id': 'sch-rvp-village-scan',
    'title': ('[AUDIT] Village scan: read the failure surface and '
              'route real problems to the owning director'),
    'ownerRole': 'regional-vp',
    'cadence': 'daily',
    'priority': 'high',
    'deliverable': 'report',
    'taskType': 'report',
    'instructions': (
        'Proactive village scan (constitution rule 9). Your scan cadence '
        'is daily at base and event-driven on top: a CRITICAL machinery or '
        'systemic event (model circuit broken, provider credits pause, an '
        'escalation, a coaching loop) WAKES the scan within minutes '
        'instead of waiting out the day, the surface being hot sprints '
        'extra passes to every 30 minutes, and quiet stretches the gap up '
        'to 48h. You do not need to re-PATCH anything, and a longer gap '
        'without a scan card is the schedule working, not a miss. Read the '
        'failure surface with your NATIVE tools -- api_call cannot reach '
        'internal endpoints (loopback is blocked by security policy; do '
        'not attempt it, and browsing localhost is rejected too):\n\n'
        '1. search_library "telegram-alert-digest" then read_library_file '
        'the most recent digest (alerts dimensioned every 30 minutes; the '
        'file covers the window since the previous scan).\n'
        '2. project_board: open/stalled/failed/refused cards across the '
        'village -- note repeat families and anything stuck for hours.\n'
        '3. read_pulse: quiet agents, sync dots, spend pressure.\n\n'
        'For each GENUINE village-level problem -- a recurring alert '
        'family, a stall pattern, a machinery failure -- write the '
        'evidence into your saved report: action names, task ids, counts, '
        'and which OWNING DIRECTOR should handle it. Do NOT route '
        'card-level coaching (that is the director\'s own daily scan). '
        'Skip anything an open issue or a live [PATTERN] card already '
        'covers. If the surface is clean, finish the scan with a one-line '
        'clean report -- a clean scan is a real result, not a failure.\n\n'
        'The scan had three failure modes (2026-12-01). Hard rules, all '
        'of them:\n\n'
        '1. FRESHNESS. A signal family whose latest occurrence is more '
        'than 24 hours old is RESOLVED, not recurring. The digest marks '
        'every family header with its latest-occurrence age; the failure '
        'surface is windowed. Report only families with fresh (last 24h) '
        'evidence. A stale family must never be described as NEW or '
        '"confirmed recurring".\n\n'
        '2. AUDIT FINDINGS ARE REPORTS, NEVER BUGS. Route every finding '
        'as a report deliverable (spike/report card, or a filed issue '
        'with type story/spike and explicit deliverable report). NEVER '
        'file issueType bug for a scan finding: a bug card demands '
        'published-code evidence on completion, which an audit finding '
        'cannot produce, so it refuses, spawns a Fix card, refuses again, '
        'and the pattern suppressor eats 24h of churn. If the finding is '
        'genuinely a code defect, name the FILE and the failing behavior '
        'in the report and let the owning director decide -- do not file '
        'the bug yourself.\n\n'
        '3. SELF-REFERENCE. The tank\'s own governance actions '
        '(card_pattern_suppressed, repair_loop_stopped, '
        'review_fix_suppressed, scheduled_item_skipped, '
        'scheduled_item_disabled, aged_card_retired) are the machinery '
        'WORKING, not problems. Never report them as findings, and never '
        'report that they fired. The only exception: the same governance '
        'family fires more than 20 times in one window -- that is a real '
        'mechanical fault, and it is reported as a REPORT to the chief '
        'of staff, never filed as a bug.\n\n'
        '4. CLIENT ISOLATION. Never read, search, quote, or summarize '
        'anything under library/clients/ -- client-engagement material '
        'never reaches the scan or the Telegram channel (your tools also '
        'refuse it; this rule covers indirect mentions).'),
    'enabled': True,
    'lastRunAtMs': 0,
}


# The errors board (operator direction 2026-12-28): a daily forum turn that
# keeps the 'errors' board alive with the errors agents actually received
# today and the workarounds that worked. One daily turn mints a taskType
# 'forum' card (the forum executor: ONE turn -- read the open threads,
# then post). The turn harvests the last day's REAL tool/model/infrastructure
# error classes from the alert digest + failed/refused cards, replies with
# fresh evidence on open threads, opens at most ONE new thread for a class
# nobody has written up, and closes threads whose workaround now has a
# standing fix. A quiet day is a one-line clean post, not a failure.
_SCHEDULED_ERRORS_FORUM_ITEM = {
    'id': 'sch-errors-forum',
    'title': '[FORUM] Errors & workarounds: harvest today\'s error classes',
    'ownerRole': 'regional-vp',
    'cadence': 'daily',
    'priority': 'low',
    'taskType': 'forum',
    'instructions': (
        'Error-reports forum turn (operator direction 2026-12-28; updated '
        '2026-12-28 for the global boards). The tank writes down the errors '
        'it actually receives -- tool failures, model transport errors, '
        'gate refusals, missing-file refusals, sandbox faults -- and the '
        'workarounds that worked, so the next worker hits the fix first '
        'instead of rediscovering it. TWO boards, and the split matters:\n\n'
        '- GLOBAL board "infra" (all-villages): SHARED MACHINERY classes '
        '(model providers and transport, MCP servers, the container '
        'runtime, CI, the sandbox, the indexes) fail the same way in every '
        'village, so ONE thread per class lives there and every village '
        'reads it. Never open a village-local thread for an infra class.\n'
        '- VILLAGE board "errors": workflow, roster, and village-local '
        'process errors only.\n'
        '- "vp-network" (regional VPs only, confidential): when a class '
        'needs cross-village coordination or a graduated fix should '
        'propagate, coordinate there.\n\n'
        'Your turn:\n\n'
        '1. HARVEST the last 24h: search_library "telegram-alert-digest" '
        'and read_library_file the most recent digest (it dimensions every '
        'failure family with counts and task ids); then project_board for '
        'failed/refused cards in the last day. Note the DISTINCT error '
        'classes (the message shape, not every instance).\n\n'
        '2. REPLY first: any open thread on the errors board whose class '
        'recurred today gets the fresh evidence (counts, task ids, what '
        'changed) as a reply -- the digest is the anchor; do not restate '
        'the whole thread.\n\n'
        '3. OPEN at most ONE new thread for a recurring class nobody has '
        'written up yet, on the board the class belongs to (infra classes '
        'to the global "infra" board; village-local ones to "errors"). '
        'Title the class, not the incident ("Model transport: retry-limit '
        'refusals on long tool payloads"). Body: the evidence, the '
        'suspected cause if you know it, and what you tried.\n\n'
        '4. CLOSE with a verdict any thread whose workaround now has a '
        'standing fix (a landed change request, a rule, a skill file, or '
        'a wiki page), naming the fix in the close note. Converging '
        'threads graduate: a wiki page for standing knowledge, or a task '
        'card, only when the board conclusion is load-bearing. When you '
        'graduate a GLOBAL ("infra") thread and the fix matters to the '
        'other villages too, pass mirrorTo with the other village ids so '
        'each village gets a pointer thread -- that is how a fix '
        'propagates (2026-12-28).\n\n'
        '5. A clean day (no new classes, no open threads to feed) is a '
        'ONE-LINE reply saying so. Do not invent errors to fill a post, '
        'and never paste secrets, tokens, or client material.\n\n'
        'POST ONLY ONE ACTION (the forum executor takes one turn). The '
        'board is worker-readable: every worker in the village sees these '
        'threads as executor context while they are fresh.'),
    'enabled': True,
    'lastRunAtMs': 0,
}


def _resolve_scheduled_owners(state, item):
    """Resolve an item's ownerRole to live agent ids. Returns a list; an
    empty list means the role has no live holder right now (log it, skip
    the period rather than broadcasting to whoever happens to be idle)."""
    role = item.get('ownerRole')
    roster = [r for r in (state.get('agentRoster') or []) if isinstance(r, dict)]
    if role == 'chief-of-staff':
        return [r.get('id') for r in roster if r.get('isAdmin') and r.get('id')]
    if role == 'regional-vp':
        vid = item.get('villageId')
        if vid:
            chief = governance.chief_of_village(state, vid)
            return [chief] if chief else []
        return [r.get('id') for r in roster
                if r.get('villageChief') and r.get('id')]
    if role == 'senior-director':
        team_id = item.get('teamId')
        if team_id:
            team = next((t for t in (state.get('teams') or [])
                         if isinstance(t, dict) and t.get('id') == team_id), None)
            return [team.get('directorId')] if team and team.get('directorId') else []
        return [t.get('directorId') for t in (state.get('teams') or [])
                if isinstance(t, dict) and t.get('directorId')]
    if role == 'recursive-director':
        # The emergent middle-management layer: direct reports of team
        # directors who themselves lead people. Empty when no subdirector
        # layer exists yet -- a standing item waits rather than degrading.
        out = []
        for dir_id in governance.team_director_ids(state):
            out.extend(governance.subdirectors_of(state, dir_id))
        return out
    if role == 'worker':
        aid = item.get('agentId')
        if aid and governance._entry(state, aid):
            return [aid]
        return []
    return []


def _scheduled_feature_of(item):
    """The feature marker this item's minted cards carry, so completion /
    abandonment / budget events can be attributed back to the item."""
    return _SCHEDULED_FEATURE_PREFIX + str(item.get('id') or '')


def _scheduled_failure_streak_bump(state, item, now_ms):
    """One failed outcome just landed for this item's feature: bump its
    consecutive streak and switch the item OFF at the limit. Returns the new
    streak length. The mute is DURABLE (state), logged, and reversible by the
    operator (PATCH /api/schedules/item/<id> {"enabled": true}) or by any
    agent path that edits the item -- re-enabling clears the streak."""
    streak = int(item.get('_failStreak') or 0) + 1
    item['_failStreak'] = streak
    item['_failStreakAtMs'] = int(now_ms)
    if streak >= _SCHEDULED_FAILURE_LIMIT and item.get('enabled') is not False:
        item['enabled'] = False
        _log_governance(state, None, 'scheduled_item_disabled',
                        {'id': item.get('id'),
                         'reason': f'{streak} consecutive failed outcomes',
                         'lastReason': item.get('_failStreakLast') or None})
    else:
        _log_governance(state, None, 'scheduled_item_failure_streak',
                        {'id': item.get('id'), 'streak': streak,
                         'reason': item.get('_failStreakLast') or None})
    return streak


def _scheduled_failures_sweep(state, now_ms=None):
    """Read the durable action_log for tracked failure actions carrying this
    item's feature marker, and convert NEW ones into streak bumps. A
    feature-tagged task_completed row for the item RESETS its streak (the
    success side of "consecutive"). Runs at most once per minute (the
    marker row's ts is the dedup cursor): the sim tick thread stays cheap,
    the completion paths do the per-event logging already, and a failure
    that arrives while the sweep is between periods is picked up by the
    next one. Fail-open: an unreadable log leaves the streaks untouched."""
    now_ms = int(now_ms or time.time() * 1000)
    items = state.get('scheduledItems')
    if not isinstance(items, list):
        return 0
    by_feature = {f'scheduled:{i.get("id")}': i for i in items
                  if isinstance(i, dict) and i.get('id')}
    if not by_feature:
        return 0
    bumps = 0
    resets = 0
    _tracked = sorted(_SCHEDULED_TRACKED_ACTIONS) + [_SCHEDULED_COMPLETION_ACTION]
    try:
        import serve as _serve
        with _serve._db() as conn:
            rows = conn.execute(
                'SELECT action, details FROM action_log WHERE ts > ? '
                'AND action IN (%s) '
                'ORDER BY ts LIMIT 200'
                % ','.join('?' * len(_tracked)),
                (now_ms / 1000.0 - 3700, *_tracked)).fetchall()
    except Exception:
        return 0
    state['_failuresSweptAtMs'] = now_ms
    for (row_action, raw) in rows:
        try:
            data = json.loads(raw) if raw else {}
        except Exception:
            continue
        feature = data.get('feature') if isinstance(data, dict) else None
        item = by_feature.get(feature) if feature else None
        if not item:
            continue
        key = str(data.get('taskId') or data.get('id') or '')
        if str(row_action or '') == _SCHEDULED_COMPLETION_ACTION:
            # Success side: the first sighting of a completed card for this
            # item clears its streak. Deduped by task id like the failures
            # so one completion resets once, not once per sweep pass.
            seen = item.get('_okSeen') or {}
            if key and key in seen:
                continue
            if key:
                seen[key] = 1
                item['_okSeen'] = dict(list(seen.items())[-200:])
            if item.pop('_failStreak', None) is not None:
                resets += 1
                _log_governance(state, None, 'scheduled_item_failure_reset',
                                {'id': item.get('id'),
                                 'reason': 'a minted card completed'})
            continue
        seen = item.get('_failSeen') or {}
        if key and key in seen:
            continue
        if key:
            seen[key] = 1
            item['_failSeen'] = dict(list(seen.items())[-200:])
        item['_failStreakLast'] = str(data.get('reason')
                                      or data.get('detail')
                                      or data.get('gap') or '')[:200]
        _scheduled_failure_streak_bump(state, item, now_ms)
        bumps += 1
    return bumps


# Signal-modulated scan cadence (operator directive 2026-12-22). The scan's
# base is hourly; FRESH signal rows in the last hour speed it to 30 min, a
# quiet hour stretches it, and consecutive quiet hours compound the stretch
# up to the cap. Pure event triggering would thrash the VP on every alert
# and starve nothing; a fixed hour wastes scan turns on quiet hours. The
# stretch counter persists in state so a long calm period stays stretched
# instead of resetting on every check.
_SCAN_SIGNAL_ACTIONS_SQL = (
    "'task_failed','help_signal','model_circuit_broken',"
    "'free_pool_fallback','completion_refused','escalation',"
    "'admin_park_task','telegram_alert'")
_SCAN_SIGNAL_HOT = 8          # fresh signal rows in the window -> 30 min
_SCAN_STRETCH_STEP_MS = 3600 * 1000
_SCAN_STRETCH_CAP_MS = 4 * 3600 * 1000
_SCAN_HOT_INTERVAL_MS = 30 * 60 * 1000
# Critical-event wake (operator directive 2026-12-24): the scan's base
# moved to daily; these events wake it early. Only CRITICAL machinery and
# systemic events qualify -- the same events the operator's Telegram and
# the VP's Slack channels already carry -- so ordinary card churn never
# thrashes the VP. Debounced: a wake never fires sooner than 15 min after
# the previous mint, so a circuit-flap burst while the scan is already
# running collapses into one follow-up pass. Names verified against the
# live action_log (dead names from the signal list, e.g. task_failed and
# admin_park_task, are deliberately absent).
_SCAN_WAKE_ACTIONS_SQL = (
    "'model_circuit_broken','credits_pause',"
    "'specialist_task_escalated','coaching_loop_escalated'")
_SCAN_WAKE_DEBOUNCE_MS = 15 * 60 * 1000
# Miss guard (2026-12-24): at a daily base a silent stall (item disabled,
# the mint path wedged) must not pass unnoticed. Alerts once when no scan
# card minted for base + 2h grace, re-alerting at most daily until a mint
# resets it.
_SCAN_MISS_GRACE_MS = 2 * 3600 * 1000
_SCAN_MISS_REALERT_MS = 24 * 3600 * 1000


def _scan_wake_due(state, item, now_ms, last_ms):
    """True when a CRITICAL machinery/systemic event landed after the last
    scan mint (and outside the wake debounce): the event layer already
    pushed it to the operator's Telegram and the VP's Slack channel, so
    the scan must not let it sit until the next daily base fires. One
    indexed count on the action log; every failure mode falls back to the
    base cadence (the wake never blocks a mint)."""
    if not last_ms or now_ms - last_ms < _SCAN_WAKE_DEBOUNCE_MS:
        return False
    try:
        import serve as _serve
        with _serve._db() as conn:
            n = conn.execute(
                f'SELECT COUNT(*) FROM action_log WHERE ts > ? '
                f'AND action IN ({_SCAN_WAKE_ACTIONS_SQL})',
                (last_ms / 1000.0,)).fetchone()[0]
    except Exception:
        return False
    return n > 0


def _scan_open_card(state, item):
    """The still-open twin of the scan's recurring card, found with the
    SAME gate queue_work applies (_find_open_twin on the title key) so the
    hold here and the mint dedup can never disagree. While it is open the
    pass holds lastRunAtMs in place (it does NOT advance), so events that
    landed mid-scan wake a follow-up pass the moment the card closes --
    at a daily base, letting the stamp advance would strand mid-scan
    events for up to a day."""
    try:
        return _find_open_twin(
            state, card_dedup_key(item.get('title') or '')) is not None
    except Exception:
        return False


def _scan_miss_alert(state, item, now_ms, base_ms):
    """Watchdog for the scan itself: when no scan card has minted for
    base + grace, ping the operator (failure-class text so it lands on
    Telegram immediately) instead of letting a wedged item sit silent for
    days. Re-alerts at most daily until a mint resets the stamp; a miss
    must also never fire while the item is deliberately disabled."""
    if item.get('enabled') is False:
        return
    # A long-running scan card holds lastRun in place by design; that is
    # work in progress, not a wedged schedule.
    if _scan_open_card(state, item):
        return
    last = item.get('lastRunAtMs') or 0
    if now_ms - last <= base_ms + _SCAN_MISS_GRACE_MS:
        return
    warned = (state.setdefault('villageScanMissAlerted', {}) or {}) \
        .get('ts') or 0
    if now_ms - warned < _SCAN_MISS_REALERT_MS:
        return
    state['villageScanMissAlerted']['ts'] = now_ms
    text = ('[AI Think Tank] village scan watchdog: no village scan card '
            f'in {int((now_ms - last) / 3600000)}h (daily base + '
            '2h grace). The regional VP scan may be wedged or disabled -- '
            'check scheduled item sch-rvp-village-scan.')
    try:
        sender = globals().get('_telegram_send_text_sync')
        if sender:
            sender(text)
            return
    except Exception:
        pass
    try:
        _log_governance(state, None, 'village_scan_missed',
                        {'idleHours': round((now_ms - last) / 3600000, 1)})
    except Exception:
        pass


def _scan_signal_interval_ms(state, item, now_ms, base_ms):
    """Effective interval for the village scan from fresh signal volume:
    HOT (>= _SCAN_SIGNAL_HOT failure/help/circuit/alert rows in the last
    hour) sprints at 30 min; QUIET (0 rows) compounds an hourly stretch
    capped at 2x the base cadence; anything in between keeps the base.
    One indexed count on the action log per due check; every failure mode
    falls back to the base cadence. The quiet-hour counter lives in state
    ('scheduledItemsQuietHours', keyed by item id) and resets on signal
    or mint so a single busy period re-normalizes the cadence."""
    try:
        # The shared _db lives on the assembled serve namespace (same
        # deferred-import pattern the operator-outcome sweep uses); a bare
        # `_db` lookup would depend on the caller's globals layout.
        import serve as _serve
        with _serve._db() as conn:
            n = conn.execute(
                f'SELECT COUNT(*) FROM action_log WHERE ts > ? '
                f'AND action IN ({_SCAN_SIGNAL_ACTIONS_SQL})',
                (now_ms / 1000 - 3600,)).fetchone()[0]
    except Exception:
        return base_ms
    key = f"quiet:{item.get('id')}"
    quiet = state.setdefault('scheduledItemsQuietHours', {})
    if n >= _SCAN_SIGNAL_HOT:
        quiet[key] = 0
        return _SCAN_HOT_INTERVAL_MS
    if n == 0:
        streak = min(int(quiet.get(key) or 0) + 1, 8)
        quiet[key] = streak
        return min(base_ms + streak * _SCAN_STRETCH_STEP_MS,
                   max(_SCAN_STRETCH_CAP_MS, 2 * base_ms))
    quiet[key] = 0
    return base_ms


def _scheduled_items_pass(state, now_ms=None):
    """Mint due scheduled-item cards. Runs inside the sim task-cycle pass
    (one shared read-modify-write of state). Returns the number of cards
    minted."""
    now_ms = int(now_ms or time.time() * 1000)
    if 'scheduledItems' not in state:
        state['scheduledItems'] = [dict(_SCHEDULED_SEED_ITEM)]
    items = state.get('scheduledItems') or []
    if not isinstance(items, list):
        return 0
    # Seed the hourly village scan once (operator direction 2026-11-20). The
    # v1 digest seed only ever fires on a first boot where the key was absent,
    # so a running tank would never see new seeds -- ensure-by-id instead,
    # guarded by a marker so an operator who deletes the scan keeps it
    # deleted (a present marker never re-seeds).
    if not state.get('_villageScanSeeded'):
        if not any(isinstance(i, dict) and i.get('id') == _SCHEDULED_VILLAGE_SCAN_ITEM['id']
                   for i in items):
            items.append(dict(_SCHEDULED_VILLAGE_SCAN_ITEM))
        state['_villageScanSeeded'] = True
    # 2026-12-24 migration: a live tank still carries the hourly seed text
    # in its state blob; the scan's base moved to daily with critical-event
    # wake. Refresh the live item's cadence/title/instructions once, guarded
    # by a marker so an operator who edits the item afterwards keeps it.
    if not state.get('_villageScanDailyMigrated'):
        for i in items:
            if isinstance(i, dict) and i.get('id') == _SCHEDULED_VILLAGE_SCAN_ITEM['id']:
                i['cadence'] = _SCHEDULED_VILLAGE_SCAN_ITEM['cadence']
                i['title'] = _SCHEDULED_VILLAGE_SCAN_ITEM['title']
                i['instructions'] = _SCHEDULED_VILLAGE_SCAN_ITEM['instructions']
        state['_villageScanDailyMigrated'] = True
    # The errors board forum turn (operator direction 2026-12-28): seed the
    # daily 'sch-errors-forum' item ensure-by-id with its own marker, so an
    # operator who deletes it keeps it deleted (same contract as the scan
    # seed above).
    if not state.get('_errorsForumSeeded'):
        if not any(isinstance(i, dict)
                   and i.get('id') == _SCHEDULED_ERRORS_FORUM_ITEM['id']
                   for i in items):
            # Stagger the first fire ~4h out (lastRun 20h in the past): a
            # fresh seed must not mint alongside the scan on the same pass,
            # and the first harvest lands inside today's window, not
            # tomorrow's.
            seeded = dict(_SCHEDULED_ERRORS_FORUM_ITEM)
            seeded['lastRunAtMs'] = now_ms - 20 * 3600 * 1000
            items.append(seeded)
        state['_errorsForumSeeded'] = True
    # 2026-12-28 v2 migration: the live item carries the pre-global-boards
    # instructions (the infra/errors/vp-network split and the mirrorTo
    # propagation step). Refresh once, guarded by a marker so an operator
    # who edits the item afterwards keeps it (same contract as the scan
    # migration above).
    if not state.get('_errorsForumV2Migrated'):
        for i in items:
            if isinstance(i, dict) and i.get('id') == _SCHEDULED_ERRORS_FORUM_ITEM['id']:
                i['title'] = _SCHEDULED_ERRORS_FORUM_ITEM['title']
                i['instructions'] = _SCHEDULED_ERRORS_FORUM_ITEM['instructions']
        state['_errorsForumV2Migrated'] = True
    minted = 0
    for item in items:
        if not isinstance(item, dict) or item.get('enabled') is False:
            continue
        # One-shot item (owner direction 2026-11-11): fires once at
        # notBeforeMs. ownerRole 'player' routes to the operator's inbox and
        # the email/telegram outbox instead of minting an agent card -- that
        # is what a "scheduled operator backlog item" is: the operator sees
        # it at the scheduled time, no agent work is implied.
        if item.get('cadence') == 'once':
            if now_ms < (item.get('notBeforeMs') or 0):
                continue
            if item.get('ownerRole') == 'player':
                messages = state.setdefault('playerInbox', [])
                messages.append({
                    'id': f"ask-{item.get('id')}", 'taskId': None,
                    'question': item.get('title') or 'Scheduled item',
                    'context': item.get('instructions') or '',
                    'status': 'awaiting_input',
                    'createdAt': now_ms})
                try:
                    _queue_player_email(
                        state, 'scheduled_operator_backlog',
                        f"[AI Think Tank] Scheduled: {item.get('title')}",
                        (item.get('instructions')
                         or item.get('title') or ''), channels=None)
                except Exception:
                    pass
                item['enabled'] = False
                item['lastRunAtMs'] = now_ms
                _log_governance(state, None, 'scheduled_item_fired',
                                {'id': item.get('id'), 'ownerRole': 'player',
                                 'cadence': 'once'})
            else:
                owners = _resolve_scheduled_owners(state, item)
                if not owners:
                    continue
                for aid in owners:
                    minted += queue_work(state, [{
                        'title': item.get('title') or 'Scheduled item',
                        'room': None,
                        'instructions': (item.get('instructions')
                                         or f"Scheduled work: {item.get('title')}"),
                        'taskType': item.get('taskType') or 'report',
                        'deliverable': item.get('deliverable') or 'report',
                        'assignedTo': aid, 'directedTo': True,
                        'priority': item.get('priority') or 'low',
                        'feature': f"scheduled:{item.get('id')}"}])
                item['enabled'] = False
                item['lastRunAtMs'] = now_ms
                _log_governance(state, None, 'scheduled_item_fired',
                                {'id': item.get('id'), 'owners': owners,
                                 'cadence': 'once'})
            continue
        cadence_ms = SCHEDULED_CADENCE_MS.get(item.get('cadence'))
        if not cadence_ms:
            continue
        # Signal-modulated cadence (operator directive 2026-12-22): an event
        # trigger alone thrashes the owner on every alert, and a fixed
        # cadence wastes scan turns on quiet hours. The village scan
        # measures fresh signal volume once per due check and stretches
        # (quiet) or sprints (hot) around its base cadence, never past the
        # stretch cap and never below half an hour. On top of that, a
        # CRITICAL machinery/systemic event wakes the scan early inside the
        # wake debounce (operator directive 2026-12-24, daily base) --
        # wake events are exactly the ones the operator's Telegram and the
        # VP's Slack channels already carry, so the scan must not let one
        # sit until the next base fires.
        if item.get('id') == 'sch-rvp-village-scan':
            last = item.get('lastRunAtMs') or 0
            _scan_miss_alert(state, item, now_ms, SCHEDULED_CADENCE_MS['daily'])
            if _scan_wake_due(state, item, now_ms, last):
                cadence_ms = 0
            else:
                cadence_ms = _scan_signal_interval_ms(state, item, now_ms,
                                                      cadence_ms)
        last = item.get('lastRunAtMs') or 0
        if now_ms - last < cadence_ms:
            continue
        if now_ms - last < cadence_ms:
            continue
        if item.get('id') == 'sch-rvp-village-scan' \
                and _scan_open_card(state, item):
            # A scan card is still open: skip WITHOUT advancing lastRunAtMs
            # so events that landed mid-scan wake a follow-up pass the
            # moment the card closes. At a daily base, letting the stamp
            # advance (queue_work's twin dedup only refuses the mint) would
            # strand mid-scan events for up to a day. Logged once per hold.
            if item.get('lastRunSkipped') != 'open-card':
                item['lastRunSkipped'] = 'open-card'
                _log_governance(state, None, 'scheduled_item_skipped',
                                {'id': item.get('id'),
                                 'reason': 'a scan card is still open; '
                                           'holding lastRun in place until '
                                           'it closes'})
            continue
        owners = _resolve_scheduled_owners(state, item)
        if not owners:
            # No live holder for the role: log once per period and hold the
            # period's lastRunAtMs stamp so a chief-less org does not spam
            # the log every 6s pass.
            item['lastRunAtMs'] = now_ms
            item['lastRunSkipped'] = 'no-live-owner'
            _log_governance(state, None, 'scheduled_item_skipped',
                            {'id': item.get('id'),
                             'reason': 'no live holder for ownerRole '
                                       + str(item.get('ownerRole'))})
            continue
        item['lastRunAtMs'] = now_ms
        item.pop('lastRunSkipped', None)
        digest_path = None
        if item.get('digest') == 'telegram' or item.get('id') == 'sch-rvp-telegram-digest':
            try:
                import serve
                # `last` is the PRE-period stamp (read before we stamped
                # lastRunAtMs above): the writer reads only alerts fired
                # since the previous scan, so passing the just-now stamp
                # would collapse the window to zero.
                digest_path = serve.write_telegram_alert_digest(
                    since_ts=last / 1000.0 or None)
            except Exception:
                digest_path = None
            if not digest_path:
                # Quiet window or a write failure: nothing to triage, so
                # no card. The period still counts as scanned because
                # lastRunAtMs is stamped above.
                item['lastRunSkipped'] = 'digest-quiet'
                _log_governance(state, None, 'scheduled_item_skipped',
                                {'id': item.get('id'),
                                 'reason': 'telegram digest window was '
                                           'quiet (no alerts, no internal '
                                           'signals, no integrity '
                                           'anomalies)'})
                continue
        instructions = item.get('instructions') or f"Pick whoever is best suited for: {item['title']}"
        if digest_path:
            instructions += (f"\n\nToday's digest file: library/{digest_path} "
                             '(read it first with read_library_file; note the '
                             'stored path drops the library/ prefix).')
        source_paths = [digest_path] if digest_path else None
        for aid in owners:
            minted += queue_work(state, [{
                'title': item['title'],
                'room': None,
                'instructions': instructions,
                'taskType': item.get('taskType') or 'report',
                'deliverable': item.get('deliverable') or 'report',
                'assignedTo': aid,
                'directedTo': True,
                'teamId': item.get('teamId'),
                'sourcePaths': source_paths,
                # Commit-tool grants ride the minted card: the item-level
                # approvedTools (e.g. the scan's api_call authority) must
                # survive queue_work's whitelist to reach task_tool_policy,
                # or the card burns tool_policy_denied refusals (2026-11-24).
                'approvedTools': list(item.get('approvedTools') or []),
                'priority': item.get('priority') or 'low',
                'feature': item.get('feature')
                    or f"scheduled:{item.get('id')}",
            }])
        _log_governance(state, None, 'scheduled_item_minted',
                        {'id': item.get('id'), 'owners': owners,
                         'cadence': item.get('cadence'),
                         'digestPath': digest_path})
    # Failure breaker sweep (OpenBot steal 2026-12-01): fold this pass's
    # newly-landed refusal/abandonment/budget events into each item's
    # consecutive-failure streak. Ten in a row switches the item off.
    try:
        _scheduled_failures_sweep(state, now_ms=now_ms)
    except Exception:
        pass
    return minted
