"""Scheduled items (2026-11-07): team-owned recurring cards.

The org could only schedule two ways before this: the player's one-offs
(`assignedTo` accepts just "player") and player-managed recurring research
topics. Nobody else could OWN a recurring item -- the chief of staff, a
regional VP, a senior director, or a worker could not carry a standing
duty like "quarterly review of the technical agreements", and teams could
not self-schedule. This module adds state['scheduledItems']: an owner
role + cadence + deliverable contract the engine turns into a directed
card each period (165__scheduled_items.py), reusing queue_work so dedup,
refinement pins, and the completion gate all apply unchanged.

The first standing item is the operator-directed regional VP daily scan:
every day each village's RVP reads the last 24h of Telegram alerts
(`write_telegram_alert_digest` lands them in the Library first, so the
card needs only read_library_file) and triages which alerts were real
issues that a director should address.
"""
from __future__ import annotations

import datetime
import json
import os
import time

from fastapi import Request
from fastapi.responses import JSONResponse

OWNER_ROLES = ('chief-of-staff', 'regional-vp', 'senior-director',
               'recursive-director', 'worker')
CADENCES = ('30min', 'hourly', 'daily', 'weekly', 'monthly', 'quarterly')
_CADENCE_MS = {
    '30min': 30 * 60 * 1000,
    'hourly': 3600 * 1000,
    'daily': 24 * 3600 * 1000,
    'weekly': 7 * 24 * 3600 * 1000,
    'monthly': 30 * 24 * 3600 * 1000,
    'quarterly': 91 * 24 * 3600 * 1000,
}


def telegram_digest_path(day=None):
    """Library path (no `library/` prefix) for one day's alert digest."""
    day = day or datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d')
    return f'analysis/telegram-alert-digest-{day}.md'


def telegram_digest_scan_path(now=None):
    """Library path for ONE scan's digest. Per-scan files, not a rolling
    daily file: a 30-minute scan overwriting the day's 24h digest destroyed
    the record (the RVP's second scan read a 0-alert 0.25h window where the
    24h triage source used to be). Scans accumulate; nothing is lost."""
    dt = datetime.datetime.fromtimestamp(
        now if now is not None else time.time(), datetime.timezone.utc)
    return (f'analysis/telegram-alert-digest-{dt.strftime("%Y-%m-%d")}'
            f'-{dt.strftime("%H%M")}.md')


def _staging_usage():
    """(bytes, files) across world/.selfedit_staging -- the selfedit
    hygiene loops' own scratch. Surfaced by the digest so the VP sees when
    it balloons instead of discovering it at a full disk."""
    root = os.path.join(config.ROOT, '.selfedit_staging')
    total = files = 0
    try:
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                try:
                    total += os.path.getsize(os.path.join(dirpath, name))
                    files += 1
                except OSError:
                    pass
    except OSError:
        return 0, 0
    return total, files


# Participation-inequality metric (operator direction 2026-12-02, from the
# s3 swarm paper, arXiv 2611.08615): a team-rewarded swarm drove messaging
# Gini from 0.30 to 0.04 while an individually-rewarded one went silent in
# 85% of teams -- communication inequality is the LEADING indicator of an
# incentive misdesign, and the tank had no instrument for it. Contribution
# actions are the work a peer did for OTHERS (shipped cards, filed issues,
# helper credits, proactive claims); alerts are system-sent, so they carry
# no agent attribution and are excluded.
_PARTICIPATION_ACTIONS = ('task_completed', 'worker_filed_issue',
                          'helper_credit', 'card_claimed')


def _pod_shop_lines(now):
    """Pod-shop scoreboard (a16z 2027 item 7): per-agent spend vs output for
    the last 24h, pure action_log SQL. Some AI-native firms now flex token
    spend the way a pod shop flexes balance sheet; the operator should see
    who converts spend into closed work and who burns it on blocked or
    refused calls. Routine plumbing like the participation block: it never
    makes a quiet window noisy on its own."""
    cutoff = now - 24 * 3600
    try:
        with _db() as conn:
            done = dict(conn.execute(
                "SELECT agent_id, COUNT(*) FROM action_log WHERE action = "
                "'task_completed' AND agent_id IS NOT NULL AND ts >= ? "
                'GROUP BY agent_id', (cutoff,)).fetchall())
            spend = dict(conn.execute(
                "SELECT agent_id, SUM(COALESCE((details::jsonb->>'cost')::float, 0)) "
                "FROM action_log WHERE action = 'chat' AND agent_id IS NOT NULL "
                'AND ts >= ? GROUP BY agent_id', (cutoff,)).fetchall())
            blocked = dict(conn.execute(
                "SELECT agent_id, COUNT(*) FROM action_log WHERE action IN "
                "('tool_policy_denied', 'task_completion_refused') AND "
                'agent_id IS NOT NULL AND ts >= ? GROUP BY agent_id',
                (cutoff,)).fetchall())
    except Exception:
        return []

    def _num(v, default=0.0):
        # A mocked or legacy cursor may hand back strings or None for what
        # the real backend returns as numbers (same degradation contract as
        # _participation_lines: parse defensively, never crash the scan).
        try:
            return float(v)
        except (TypeError, ValueError):
            return default

    done = {a: int(_num(n)) for a, n in (done or {}).items()}
    spend = {a: _num(v) for a, v in (spend or {}).items()}
    blocked = {a: int(_num(n)) for a, n in (blocked or {}).items()}
    ids = set(done) | set(spend) | set(blocked)
    ids -= {'system', 'player', 'admin'}
    if not ids:
        return []
    total_spend = sum(spend.values())
    rows = []
    for aid in ids:
        spend_usd = float(spend.get(aid) or 0.0)
        n_done = int(done.get(aid) or 0)
        n_blocked = int(blocked.get(aid) or 0)
        cost_per = (spend_usd / n_done) if n_done else None
        rows.append({'agent': aid, 'done': n_done, 'spend': spend_usd,
                     'blocked': n_blocked, 'costPer': cost_per})
    rows.sort(key=lambda r: -r['spend'])
    lines = []
    for r in rows[:8]:
        line = '- %s: %d done, $%.4f chat spend' % (
            r['agent'], r['done'], r['spend'])
        if r['costPer'] is not None:
            line += ' ($%.4f/closed card)' % r['costPer']
        if r['blocked']:
            line += ', %d blocked/refused' % r['blocked']
        lines.append(line)
    share = (max(rows, key=lambda r: r['spend']) if rows else None)
    if share and total_spend > 0 and share['spend'] / total_spend >= 0.5:
        lines.append('- CONCENTRATION: %s is %.0f%% of the window\'s chat '
                     'spend ($%.4f of $%.4f) -- worth a look before the '
                     'budget latch fires' % (
                         share['agent'], 100.0 * share['spend'] / total_spend,
                         share['spend'], total_spend))
    return lines


def _gini(values):
    """Gini coefficient of a list of non-negative counts: 0 = perfectly
    equal, 1 = one agent does everything. Standard sorted-pairs formula."""
    counts = sorted(float(v) for v in values if v is not None)
    n = len(counts)
    total = sum(counts)
    if n < 2 or total <= 0:
        return 0.0
    weighted = sum((i + 1) * v for i, v in enumerate(counts))
    return max(0.0, min(1.0, (2.0 * weighted) / (n * total) - (n + 1.0) / n))


def _participation_lines(now):
    """Digest lines for the last 24h of per-agent contributions. A fixed 24h
    window (not the scan window) keeps the number comparable across scans
    instead of swinging with a 30-min slice. The section is routine trend
    plumbing like the selfedit integrity block: it never makes a quiet
    window noisy on its own -- only the concentration flag names a concern,
    and the RVP triages it on the scans that are already running."""
    cutoff = now - 24 * 3600
    counts = {}
    try:
        with _db() as conn:
            marks = ','.join('?' * len(_PARTICIPATION_ACTIONS))
            rows = conn.execute(
                'SELECT agent_id, COUNT(*) FROM action_log '
                f'WHERE action IN ({marks}) AND agent_id IS NOT NULL '
                'AND agent_id NOT IN (?, ?) AND ts >= ? GROUP BY agent_id',
                (*_PARTICIPATION_ACTIONS, 'system', 'player', cutoff)).fetchall()
        # Row parsing stays inside the guard: a mocked or legacy cursor that
        # returns alert-shaped rows must degrade to "no metric", never crash
        # the scan.
        for agent, n in rows:
            if agent and n:
                counts[str(agent)] = int(n)
    except Exception:
        return []
    if not counts:
        return []
    n_agents = len(counts)
    total = sum(counts.values())
    gini = _gini(counts.values())
    ranked = sorted(counts.items(), key=lambda kv: -kv[1])
    top_n = max(1, max(1, n_agents) // 5)  # top 20%
    top_agents = ranked[:top_n]
    top_share = sum(v for _a, v in top_agents) / float(total)
    lines = [
        '- 24h contributions: %d actions across %d agents '
        '(task_completed/worker_filed_issue/helper_credit/card_claimed)'
        % (total, n_agents),
        '- Gini: %.2f (0 = everyone shares equally; top 20%% of agents '
        'carried %.0f%% of the work)' % (gini, top_share * 100.0),
    ]
    for agent, n in ranked[:3]:
        lines.append('-   %s: %d' % (agent, n))
    if n_agents >= 6 and gini >= 0.5:
        lines.append(
            '- CONCENTRATION: contribution is heavily unequal (Gini %.2f) '
            '-- an incentive-design signal, not an incident. Rationale: '
            'library/analysis/2026-12-02-s3-swarm-self-organization.md'
            % gini)
    return lines


# Fast/Slow pre-triage for the digest's internal-signal section (prototype
# shipped 2026-12-28, from the DeepSeek-harness panel's "integrate the
# Fast/Slow Path event filtering" verdict): deterministic code rules the
# routine scatter out of the model's triage BEFORE any model call, and the
# slow path sees CANDIDATES ONLY. A routine class is promoted back to the
# slow path when any of its rows sits within _DIGEST_PROMOTION_WINDOW_S of a
# failure-signature row: reroutes that track failures are exactly the
# funding storm the pivot exists to avoid, and the volume itself is the
# signal then. Operator-additive via 059 agent rules (the same overlay the
# internal-signal action list uses): internalSignalRoutineActions adds
# routine classes, internalSignalCandidateActions forces the slow path even
# for a listed routine class. Never touches the Telegram-alert section.
_DIGEST_FASTPATH_ROUTINE = frozenset({'provider_pivot'})
_DIGEST_FAILURE_SIGNATURES = frozenset({
    'credits_pause_started', 'model_circuit_broken',
    'jev_model_auto_failover'})
_DIGEST_PROMOTION_WINDOW_S = 120


def write_telegram_alert_digest(now=None, since_ts=None):
    """Land the last 24h of outbound Telegram alerts into the Library so the
    regional VP's daily scan card can read them with read_library_file.
    Returns the stored path, or None when the window was COMPLETELY quiet --
    no Telegram alerts AND no internal tank signals (owner direction
    2026-11-20: a 30-min cadence minted 28+ 'Total alerts: 0' digests a day
    during quiet hours; a quiet digest is not a result, it is churn the VP
    must open and discard. A quiet window skips the file and the mint --
    the loop's own skip log line proves the scan ran)."""
    now = now or time.time()
    # Incremental scan window: a scheduled item stamps lastRunAtMs each
    # period, so a high-frequency scan (30min) reads only what fired SINCE
    # the last scan instead of re-reading the same 24h. First run: 24h.
    cutoff = max(since_ts or 0, now - 24 * 3600) if since_ts else now - 24 * 3600
    rows = []
    try:
        with _db() as conn:
            rows = conn.execute(
                'SELECT ts, details FROM action_log '
                "WHERE action IN ('telegram_sent', 'telegram_digest_only') "
                'AND ts >= ? ORDER BY ts ASC',
                (cutoff,)).fetchall()
    except Exception:
        pass
    by_class = {}
    for ts, details_raw in rows:
        try:
            d = json.loads(details_raw) if isinstance(details_raw, str) else details_raw
        except Exception:
            d = {}
        preview = str(d.get('preview') or '')
        # Class by the alert headline inside the preview: the same sender
        # formats every message as "[AI Think Tank] <headline>\n\n...".
        headline = preview.split(']', 1)[-1].split('\n', 1)[0].strip() \
            if preview.startswith('[AI Think Tank]') else (preview[:60] or '(no preview)')
        by_class.setdefault(headline, []).append(
            (int(ts), preview.split('\n', 3)[-1][:220]))
    # Internal tank signals (owner direction 2026-11-11): governance events
    # that never ping the operator's Telegram are invisible to this scan, so
    # the VP cannot triage them. Surface the curated set from action_log
    # directly -- these are exactly the anomalies a live operator session
    # monitors (pattern suppressions, repeat-failure freezes, cap closures,
    # walk-churn storms, hollow grades, content-thread failures, sweeps that
    # could not run).
    _INTERNAL_SIGNAL_ACTIONS = (
        'card_pattern_suppressed', 'repair_loop_stopped',
        'operator_veto_window_expired', 'task_auto_closed',
        'task_requeued_unreachable', 'task_parked_unreachable',
        'grade_artifact_mismatch', 'scheduled_item_skipped',
        'operator_quality_blocks_cancelled',
        # 2026-11-17 gap fill: the overnight stall (replan-capped churn, free
        # pool flaps, JEV model failovers, provider pivots, work drops, and
        # the Telegram bridge going dark) produced ZERO digest alerts while it
        # happened -- none of these actions were in this list.
        'queued_card_replan_capped', 'failed_work_dropped',
        'failed_work_sm_replan', 'aged_card_retired',
        'capped_card_retired',
        # 2026-12-11 zombie census (owner direction): the accumulation itself
        # must surface, not just the individual stall events.
        'zombie_census', 'task_parked_gate_refused',
        'free_pool_fallback', 'model_circuit_broken',
        'jev_model_auto_failover', 'provider_pivot',
        'work_item_abandoned', 'credits_pause_started',
        'telegram_poll_failed', 'telegram_poll_recovered',
        # 2026-11-21 noul steal: a spike finding whose triage verdict came
        # back below the confidence floor is NOT filed as a backlog card --
        # it escalates here instead of guessing, and the VP's triage decides
        # whether it was real.
        'finding_triage_unsure')
    internal_rows = []
    try:
        # Agent-rules overlay (059_agent_rules): new action kinds can be
        # surfaced here additively without a code change.
        actions = tuple(_INTERNAL_SIGNAL_ACTIONS) + tuple(
            _agent_rules_table('internalSignalActions') or ())
        with _db() as conn:
            marks = ','.join('?' * len(actions))
            internal_rows = conn.execute(
                'SELECT ts, action, details FROM action_log '
                f'WHERE action IN ({marks}) AND ts >= ? ORDER BY ts ASC',
                (*actions, cutoff)).fetchall()
    except Exception:
        internal_rows = []
    internal_by_class = {}
    for row in internal_rows:
        if len(row) < 3:
            continue  # a legacy or mocked cursor: skip, never crash the scan
        ts, action, details_raw = row[0], row[1], row[2]
        try:
            d = json.loads(details_raw) if isinstance(details_raw, str) else details_raw
        except Exception:
            d = {}
        # A quiet-window scheduled skip is the digest machinery working as
        # designed (owner direction 2026-11-20: nothing to triage means no
        # file and no card) -- it is not a signal. Treating it as one turned
        # 78 normal quiet skips into a "recurring problem" the hourly scan
        # re-reported every hour, spawning the [AUDIT] bug-churn loop of
        # 2026-12-01. Only OTHER skip reasons (no live holder, breaker
        # disable) reach the triage feed.
        if action == 'scheduled_item_skipped' and 'quiet' in str(d.get('reason') or '').lower():
            continue
        tail = ''
        if action == 'task_requeued_unreachable':
            tail = f"{d.get('agent')} could not reach {d.get('room')}"
        elif action in ('card_pattern_suppressed', 'repair_loop_stopped'):
            tail = str(d.get('taskId') or '')
        elif action == 'finding_triage_unsure':
            tail = f"{d.get('headline') or ''} ({d.get('choice')} @ {d.get('confidence')})"
        elif action in ('scheduled_item_skipped', 'scheduled_item_disabled'):
            tail = f"{d.get('id') or ''}: {d.get('reason') or ''}"
        elif action == 'zombie_census':
            tail = (f"parked={d.get('parked')} stuckReview="
                    f"{d.get('stuckReview')} agedOpen={d.get('agedOpen')}")
        else:
            tail = str(d.get('title') or d.get('taskId') or d.get('path') or '')
        internal_by_class.setdefault(action, []).append(
            (int(ts), tail[:160]))
    # --- Fast/Slow pre-triage (see _DIGEST_FASTPATH_ROUTINE above) ---
    _failure_ts = sorted(
        _ts for _action, _rows in internal_by_class.items()
        if _action in _DIGEST_FAILURE_SIGNATURES
        for _ts, _tail in _rows)
    try:
        _routine = set(_DIGEST_FASTPATH_ROUTINE) | set(
            _agent_rules_table('internalSignalRoutineActions') or [])
        _routine = _routine - set(
            _agent_rules_table('internalSignalCandidateActions') or ())
    except Exception:
        _routine = set(_DIGEST_FASTPATH_ROUTINE)
    _fastpath_summary = {}
    for _action, _rows in list(internal_by_class.items()):
        if _action not in _routine:
            continue
        _promoted = any(
            any(abs(_ts - _f) <= _DIGEST_PROMOTION_WINDOW_S
                for _f in _failure_ts)
            for _ts, _tail in _rows)
        _fastpath_summary[_action] = {
            'count': len(_rows),
            'latestAgeH': max(
                0.0, (now - max(_ts for _ts, _tail in _rows)) / 3600.0),
            'promoted': _promoted,
        }
        if not _promoted:
            # Fully routine: the class collapses to one Fast-path summary
            # line and never reaches the model's triage sections.
            del internal_by_class[_action]
    day = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d')
    window_h = max(0.25, round((now - cutoff) / 3600.0, 2))
    lines = [
        f'# Telegram alert digest, last {window_h}h (UTC {day})',
        '',
        f'Source: action_log rows action=telegram_sent since UTC '
        f'{datetime.datetime.fromtimestamp(cutoff, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M")}. '
        f'Total alerts: {len(rows)}.',
        '',
        'Your job (operator direction, 2026-11-07): triage which of these were',
        'REAL issues the tank should have handled itself -- recurring failure',
        'classes, alerts that fired while the condition was already resolved,',
        'alerts that should have gone to a director instead of the operator --',
        'and file one issue per genuine problem for the owning director. Do',
        'not re-litigate one-off failures the tank already recovered from.',
        '',
    ]
    for headline in sorted(by_class, key=lambda h: -len(by_class[h])):
        occurrences = by_class[headline]
        lines.append(f'## {headline} (x{len(occurrences)})')
        for ts, tail in occurrences[:6]:
            stamp = datetime.datetime.fromtimestamp(
                ts, datetime.timezone.utc).strftime('%H:%M')
            lines.append(f'- {stamp} UTC: {tail}'.rstrip())
        if len(occurrences) > 6:
            lines.append(f'- ... {len(occurrences) - 6} more')
        lines.append('')
    if _fastpath_summary:
        lines.append('## Fast-path pre-triage (deterministic rules, before '
                     'any model call)')
        lines.append('')
        for _action in sorted(_fastpath_summary):
            _info = _fastpath_summary[_action]
            if _info['promoted']:
                _note = ('promoted: a row sat within 2min of failure '
                         'evidence (credits pause / circuit breaker / JEV '
                         'failover) -- triage it below')
            else:
                _note = 'routine by rule; no occurrences sampled'
            lines.append(
                f'- {_action}: x{_info["count"]}, latest '
                f'{_info["latestAgeH"]:.1f}h ago -- {_note}')
        lines.append('')
        lines.append('(the internal-signal classes below are CANDIDATES '
                     'ONLY -- the fast path already ruled the routine '
                     'scatter above out of your triage)')
        lines.append('')
    lines.append('## Internal tank signals (these never pinged the operator;')
    lines.append('triage them the same way -- which were REAL issues the tank')
    lines.append('should have handled itself?)')
    lines.append('')
    for action in sorted(internal_by_class, key=lambda a: -len(internal_by_class[a])):
        occurrences = internal_by_class[action]
        # Freshness evidence (2026-12-01): the scan agent kept re-reporting
        # "confirmed recurring" families whose newest occurrence was hours
        # old. Every family header now names the age of its LATEST occurrence
        # so a stale family is visibly resolved, not recurring.
        latest_age_h = max(0.0, (now - max(ts for ts, _tail in occurrences)) / 3600.0)
        lines.append(f'### {action} (x{len(occurrences)}, latest '
                     f'{latest_age_h:.1f}h ago)')
        for ts, tail in occurrences[:6]:
            stamp = datetime.datetime.fromtimestamp(
                ts, datetime.timezone.utc).strftime('%H:%M')
            lines.append(f'- {stamp} UTC: {tail}'.rstrip())
        if len(occurrences) > 6:
            lines.append(f'- ... {len(occurrences) - 6} more')
        lines.append('')
    # Selfedit integrity reconciliation (owner direction 2026-11-14): the
    # normalized-deviation review found deviations this scan could not see
    # -- windows that processed without their approval chain, rollbacks
    # whose candidate copy failed to land, crash counts, and staging
    # scratch growth. Fold the checks in so the VP's triage sees them next
    # to the alerts instead of nowhere.
    integrity_lines = []
    try:
        week_cutoff = now - 7 * 24 * 3600
        with _db() as conn:
            counts = dict(conn.execute(
                'SELECT action, COUNT(*) FROM action_log WHERE action IN '
                "(?, ?, ?) AND ts >= ? GROUP BY action",
                ('self_edit_rolled_back', 'self_edit_rollback_failed',
                 'selfedit_crashed', week_cutoff)).fetchall())
            unescalated = conn.execute(
                'SELECT id, status, created FROM dormancy_windows '
                "WHERE status IN ('approved', 'fired') "
                "AND COALESCE(escalation_id, '') = '' "
                "AND COALESCE(validator, '') = '' "
                'ORDER BY created DESC LIMIT 5').fetchall()
        stage_bytes, stage_files = _staging_usage()
        integrity_lines.append(
            '- 7d trend: rollbacks=%s, rollback_failures=%s, '
            'selfedit_crashed=%s' % (
                counts.get('self_edit_rolled_back', 0),
                counts.get('self_edit_rollback_failed', 0),
                counts.get('selfedit_crashed', 0)))
        if counts.get('self_edit_rollback_failed'):
            integrity_lines.append(
                '- INVARIANT BREACH: a rollback ran but its candidate copy '
                'did not land -- recover it from .selfedit_backups/*.cand '
                'before the scratch is pruned')
        for wid, status, created in unescalated:
            stamp = datetime.datetime.fromtimestamp(
                created, datetime.timezone.utc).strftime('%Y-%m-%d %H:%M')
            integrity_lines.append(
                f'- window {wid} ({status}, created {stamp} UTC) processed '
                'with NO escalation_id and NO validator -- expected only '
                'when the operator explicitly waived the notice gate; '
                'otherwise the approval chain silently did not run')
        integrity_lines.append(
            '- .selfedit_staging: %.0f MB in %d files (hygiene loops own '
            'this scratch; growth past a few GB means a prune pass is '
            'failing)' % (stage_bytes / (1024 * 1024), stage_files))
    except Exception:
        integrity_lines = []
    participation_lines = _participation_lines(now)
    # Quiet-window skip (owner direction 2026-11-20): nothing to triage
    # means no file and no card. The selfedit trend/invariant lines are
    # routine plumbing, so they do NOT make a window noisy on their own --
    # only an actual invariant finding does.
    anomalies = [ln for ln in integrity_lines
                 if 'INVARIANT BREACH' in ln or 'NO escalation_id' in ln]
    if not rows and not internal_rows and not anomalies:
        log_action('system', 'telegram_digest_quiet',
                   {'cutoff': cutoff, 'windowH': window_h}, authorized=True)
        return None
    if integrity_lines:
        lines.append('## Selfedit integrity (7d trend + invariants)')
        lines.append('')
        lines.extend(integrity_lines)
        lines.append('')
    if participation_lines:
        lines.append('## Participation inequality (24h trend, operator '
                     'direction 2026-12-02)')
        lines.append('')
        lines.extend(participation_lines)
        lines.append('')
    pod_shop_lines = _pod_shop_lines(now)
    if pod_shop_lines:
        lines.append('## Pod-shop scoreboard (24h spend vs output)')
        lines.append('')
        lines.extend(pod_shop_lines)
        lines.append('')
    # Readout grade (2026-12-28, the RealSim-method steal): continuous
    # health counters appended to every digest, with a roll-up CSV so the
    # bands are re-fitted from real data after 7d. Best-effort: a readout
    # failure must never break the digest, and the readout does NOT make a
    # quiet window noisy (same rule as the integrity plumbing).
    try:
        readout_lines, readout_rows = readout_grade_section(
            now, cutoff, len(rows), internal_rows)
    except Exception:
        readout_lines, readout_rows = [], []
    if readout_lines:
        lines.append('## Readout grade (continuous counters)')
        lines.append('')
        lines.extend(readout_lines)
        lines.append('')
    # Attention ledger (2026-12-17): the digest file is one scan's view that
    # the VP triages by hand; a digest_attention action row makes the
    # concentration flags queryable over time (trend lines, the morning
    # report, "how often did this fire" -- none of which a per-scan file
    # answers). One row per flag, so a flagged scan costs two rows.
    for ln in (participation_lines + pod_shop_lines):
        if 'CONCENTRATION' in ln:
            log_action('system', 'digest_attention', {'line': ln[:300]},
                       authorized=True)
    if readout_rows:
        # Before the digest file write, deliberately: the roll-up is the
        # band-fitting deliverable and must land even if the digest write
        # fails, and append-mode side files must never interleave with the
        # digest text in callers that capture one write per path.
        try:
            append_readout_rollup(readout_rows, now)
        except Exception:
            pass  # the roll-up is a deliverable, never a dependency
    rel = telegram_digest_scan_path(now)
    target = _safe_library_path(rel)
    if not target:
        return None
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, 'w') as f:
        f.write('\n'.join(lines))
    log_action('system', 'telegram_digest_written',
               {'path': rel, 'alerts': len(rows), 'classes': len(by_class),
                'internalSignals': len(internal_rows),
                'internalClasses': len(internal_by_class)},
               authorized=True)
    return rel


def _validate_scheduled_item(body):
    """Shared validation for the create/edit endpoints. Returns (item, error)."""
    title = str(body.get('title') or '').strip()
    if not title:
        return None, 'title is required'
    owner_role = str(body.get('ownerRole') or '').strip()
    if owner_role not in OWNER_ROLES:
        return None, f'ownerRole must be one of {", ".join(OWNER_ROLES)}'
    cadence = str(body.get('cadence') or '').strip()
    if cadence not in CADENCES:
        return None, f'cadence must be one of {", ".join(CADENCES)}'
    deliverable = str(body.get('deliverable') or 'report').strip()
    if deliverable not in ('code', 'report', 'note', 'meeting', 'supervision', 'review'):
        return None, 'deliverable must be a valid deliverable'
    priority = str(body.get('priority') or 'normal').strip().lower()
    if priority not in ('low', 'normal', 'high', 'urgent'):
        return None, 'priority must be a valid priority'
    item = {
        'title': title,
        'ownerRole': owner_role,
        'cadence': cadence,
        'priority': priority,
        'deliverable': deliverable,
        'instructions': str(body.get('instructions') or '').strip() or None,
        'villageId': (str(body.get('villageId') or '').strip() or None),
        'teamId': (str(body.get('teamId') or '').strip() or None),
        'agentId': (str(body.get('agentId') or '').strip() or None),
        'feature': (str(body.get('feature') or '').strip() or None),
        # Commit-tool grants on the minted cards (2026-11-24): a scheduled
        # item whose instructions direct api_call (the hourly village scan
        # reads /api/ops/* through the RVP's scan authority) needs the card
        # to carry the grant, or every mint burns tool_policy_denied refusals
        # and a telegram alert before finishing via library tools alone.
        'approvedTools': [str(t).strip() for t in (body.get('approvedTools') or [])
                          if isinstance(t, str) and str(t).strip()],
    }
    return item, None


@app.post('/api/intent/schedule-recurring')
@_state_writer
async def intent_schedule_recurring(request: Request):
    """Schedule a team-owned recurring card: {title, ownerRole, cadence,
    deliverable?, instructions?, villageId?/teamId?/agentId?, feature?}.
    The engine (165__scheduled_items.py) resolves the owner role to live
    agent(s) each period and mints a directed card -- so the org's standing
    duties (RVP daily alert scan, quarterly agreement reviews) live in the
    same queue, gates, and dedup as every other card."""
    authed, _actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    body = await request.json()
    item, err = _validate_scheduled_item(body if isinstance(body, dict) else {})
    if err:
        return JSONResponse({'error': err}, status_code=400)
    state = _state_begin()
    if not state:
        return JSONResponse({'error': 'state unavailable'}, status_code=503)
    items = state.setdefault('scheduledItems', [])
    if not isinstance(items, list):
        state['scheduledItems'] = items = []
    seq = int(state.get('scheduledItemSeq') or 0) + 1
    state['scheduledItemSeq'] = seq
    item.update({'id': f'sch-{seq}', 'enabled': True, 'lastRunAtMs': 0})
    items.append(item)
    save_state_to_db(state)
    log_action('player', 'scheduled_item_created',
               {'id': item['id'], 'title': item['title'][:120],
                'ownerRole': item['ownerRole'], 'cadence': item['cadence']},
               authorized=True)
    return JSONResponse({'ok': True, 'item': item})


@app.patch('/api/schedules/item/{item_id}')
@_state_writer
async def patch_scheduled_item(item_id: str, request: Request):
    """Edit or toggle one scheduled item. Accepts any subset of {enabled,
    title, ownerRole, cadence, deliverable, instructions, villageId, teamId,
    agentId}."""
    authed, _actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    body = await request.json()
    state = _state_begin()
    if not state:
        return JSONResponse({'error': 'state unavailable'}, status_code=503)
    item = next((i for i in (state.get('scheduledItems') or [])
                 if isinstance(i, dict) and i.get('id') == item_id), None)
    if not item:
        return JSONResponse({'error': 'unknown scheduled item'}, status_code=404)
    body = body if isinstance(body, dict) else {}
    if 'enabled' in body:
        item['enabled'] = bool(body['enabled'])
    merged = {k: item.get(k) for k in ('title', 'ownerRole', 'cadence',
                                       'priority', 'deliverable', 'instructions',
                                       'villageId', 'teamId', 'agentId',
                                       'approvedTools')}
    for k in ('title', 'ownerRole', 'cadence', 'priority', 'deliverable',
              'instructions', 'villageId', 'teamId', 'agentId',
              'approvedTools'):
        if k in body:
            merged[k] = body[k]
    validated, err = _validate_scheduled_item(merged)
    if err:
        return JSONResponse({'error': err}, status_code=400)
    item.update(validated)
    save_state_to_db(state)
    log_action('player', 'scheduled_item_edited', {'id': item_id}, authorized=True)
    return JSONResponse({'ok': True, 'item': item})


@app.delete('/api/schedules/item/{item_id}')
@_state_writer
async def delete_scheduled_item(item_id: str, request: Request):
    """Remove one scheduled item."""
    authed, _actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    state = _state_begin()
    if not state:
        return JSONResponse({'error': 'state unavailable'}, status_code=503)
    items = state.get('scheduledItems') or []
    kept = [i for i in items
            if not (isinstance(i, dict) and i.get('id') == item_id)]
    if len(kept) == len(items):
        return JSONResponse({'error': 'unknown scheduled item'}, status_code=404)
    state['scheduledItems'] = kept
    save_state_to_db(state)
    log_action('player', 'scheduled_item_deleted', {'id': item_id}, authorized=True)
    return JSONResponse({'ok': True})
