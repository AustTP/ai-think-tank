# Readout-grade step (operator, 2026-12-28): continuous health counters
# appended to the hourly alert digest, from the RealSim thread review's
# method steal (library/reviews/x-thread-realsim-47289.md section 3 and the
# probe design library/analysis/observatory-readout-grade-task-47305.md):
# define what a healthy day looks like in observable counters and grade
# against those continuously, instead of discovering failures in post-hoc
# scans. The design probe's three hard rules are honored here:
#
#   - Ride the EXISTING digest pass (no new scheduler, no scheduled item:
#     scheduled items are themselves one of the graded counters, and a
#     grader sharing a scheduler with the graded machinery confounds the
#     readout).
#   - Bands are FIRST-CUT, fitted from one day of digests (the probe's
#     measured distributions); every row names its fit basis, and the
#     roll-up CSV exists so the bands are re-fitted from 7d of real data
#     instead of judgement. The CSV is the deliverable, not the verdicts.
#   - Dedup before scoring: repeated auto-closes of the same title are ONE
#     signal, not N (the probe caught three copies of the same stuck-review
#     title counting as three health signals); distinct outcomes, not raw
#     event rows.

import datetime
import json
import os

_READOUT_ROLLUP_REL = 'analysis/readout-rollup.csv'

# First-cut bands. Each entry: (green predicate text for the line, red
# threshold). Values are PER-HOUR rates where the probe normalized them;
# zombie counters are reported, not banded (gray) until history exists.
_READOUT_COUNTERS = (
    # (key, label, band_text, red_fn, amber_fn) -- value is float/hour or
    # raw count; green = not red and not amber.
    ('alerts_per_hour', 'alert volume /h',
     'green 4-8, alarm >20 (digest fault convention)',
     lambda v: v > 20, lambda v: v < 4),
    ('repair_refusal_per_hour', 'repair/refusal events /h',
     'green <5, alarm >20',
     lambda v: v > 20, lambda v: v >= 5),
    ('triage_unsure_per_hour', 'finding_triage_unsure /h',
     'green <3, alarm >10 (repeat-attempt signal)',
     lambda v: v > 10, lambda v: v >= 3),
    ('auto_closed_distinct_per_hour', 'task_auto_closed distinct /h',
     'green <3, alarm >10 (deduped by title+task)',
     lambda v: v > 10, lambda v: v >= 3),
    ('grade_mismatch', 'grade_artifact_mismatch in window',
     'green 0, alarm >=3 (same-window repeats)',
     lambda v: v >= 3, lambda v: v >= 1),
)


def _readout_verdict(value, red_fn, amber_fn):
    try:
        if red_fn(value):
            return 'RED'
        if amber_fn(value):
            return 'amber'
        return 'green'
    except Exception:
        return 'gray'


def readout_grade_counters(now, cutoff, alerts_count, internal_rows):
    """Extract the readout counters from the raw internal-signal rows the
    digest pass already fetched (ts, action, details) plus the alert-row
    count. Returns a list of (key, label, value, verdict, band_text) in
    _READOUT_COUNTERS order, then the gray/collect counters. Never raises
    on malformed rows."""
    window_h = max(0.25, (now - cutoff) / 3600.0)
    counts = {}
    nonquiet = {'n': 0}
    auto_closed_seen = set()
    zombie = None
    skip_reasons = set()
    for row in (internal_rows or []):
        if len(row) < 3:
            continue
        action, details_raw = row[1], row[2]
        try:
            d = json.loads(details_raw) if isinstance(details_raw, str) \
                else (details_raw or {})
        except Exception:
            d = {}
        if not isinstance(d, dict):
            d = {}
        counts[action] = counts.get(action, 0) + 1
        if action == 'task_auto_closed':
            # Dedup: the same stuck title re-closed back-to-back is ONE
            # signal (the probe's task-47231 finding).
            auto_closed_seen.add(
                (str(d.get('taskId') or ''), str(d.get('title') or '')))
        elif action == 'scheduled_item_skipped':
            reason = str(d.get('reason') or '').lower()
            if 'quiet' not in reason:
                # A quiet-window skip is the machinery working (the digest's
                # own rule); every OTHER reason is a readout counter.
                skip_reasons.add(f"{d.get('id') or ''}: {reason or '?'}")
                nonquiet['n'] += 1
        elif action == 'zombie_census':
            zombie = d
    hour_rate = (lambda n: round(n / window_h, 2))
    counters = []
    values = {
        'alerts_per_hour': hour_rate(alerts_count),
        # Pass 17 (lydia, task-48326 F3): the counter's own recorded
        # definition (analysis/observatory-readout-grade-task-47305.md,
        # counter #2) is 'repair_loop_stopped + card_pattern_suppressed +
        # task_completion_refused per window', but the code omitted the
        # refusal term -- a 09:15 refusal sat inside a window that graded
        # 0.0. Count it. The refusal itself is the loop stopper WORKING;
        # the /h rate stays a volume signal, not a failure alarm.
        'repair_refusal_per_hour': hour_rate(
            counts.get('repair_loop_stopped', 0)
            + counts.get('card_pattern_suppressed', 0)
            + counts.get('task_completion_refused', 0)),
        'triage_unsure_per_hour': hour_rate(
            counts.get('finding_triage_unsure', 0)),
        'auto_closed_distinct_per_hour': hour_rate(len(auto_closed_seen)),
        'grade_mismatch': counts.get('grade_artifact_mismatch', 0),
    }
    for key, label, band_text, red_fn, amber_fn in _READOUT_COUNTERS:
        value = values[key]
        counters.append((key, label, value,
                         _readout_verdict(value, red_fn, amber_fn),
                         band_text))
    # Scheduled skips: two-axis (count + reason distinctness); banded per
    # the probe: green 0-2 with ONE known reason, red >4 or >=2 reasons.
    n_skips = nonquiet['n']
    if n_skips <= 2 and len(skip_reasons) <= 1:
        skip_verdict = 'green'
    elif n_skips > 4 or len(skip_reasons) >= 2:
        skip_verdict = 'RED'
    else:
        skip_verdict = 'amber'
    counters.append(('scheduled_skips_nonquiet', 'scheduled skips (real reasons)',
                     n_skips, skip_verdict,
                     'green <=2 one reason, red >4 or >=2 reasons'))
    # Zombie census: latest row's values, collect-only until bands exist.
    if zombie:
        counters.append((
            'zombie_census', 'zombies parked/stuckReview/agedOpen',
            f"{zombie.get('parked')}/{zombie.get('stuckReview')}/"
            f"{zombie.get('agedOpen')}", 'gray',
            'collect-only: refit from roll-up history'))
    else:
        counters.append(('zombie_census', 'zombies parked/stuckReview/agedOpen',
                         'none in window', 'gray',
                         'collect-only: refit from roll-up history'))
    return counters


def readout_grade_section(now, cutoff, alerts_count, internal_rows):
    """Returns (lines, rollup_rows): the digest section and the CSV rows
    (utc_ts, window_hours, counter, value, verdict) for the roll-up."""
    counters = readout_grade_counters(now, cutoff, alerts_count, internal_rows)
    window_h = max(0.25, (now - cutoff) / 3600.0)
    lines = [
        'Counters graded continuously (RealSim-method steal; bands are',
        'FIRST-CUT from one day of digests -- refit from the roll-up CSV',
        'after 7d. Deduped and machinery-skip-filtered per the probe design).',
        '']
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%SZ')
    rollup_rows = []
    for key, label, value, verdict, band_text in counters:
        lines.append(f'- {label}: {value} [{verdict}] -- {band_text}')
        rollup_rows.append((stamp, round(window_h, 2), key, value, verdict))
    return lines, rollup_rows


def append_readout_rollup(rollup_rows, now=None):
    """Append one CSV row per counter to analysis/readout-rollup.csv
    (header written once). The CSV is the band-fitting deliverable; a
    failed append must never break the digest, so the caller wraps this in
    try/except."""
    if not rollup_rows:
        return None
    target = _safe_library_path(_READOUT_ROLLUP_REL)
    if not target:
        return None
    os.makedirs(os.path.dirname(target), exist_ok=True)
    header = 'utc_ts,window_hours,counter,value,verdict'
    needs_header = not os.path.exists(target)
    with open(target, 'a') as f:
        if needs_header:
            f.write(header + '\n')
        for stamp, window_h, key, value, verdict in rollup_rows:
            f.write(f'{stamp},{window_h},{key},{value},{verdict}\n')
    log_action('system', 'readout_rollup_appended',
               {'rows': len(rollup_rows), 'path': _READOUT_ROLLUP_REL},
               authorized=True)
    return target
