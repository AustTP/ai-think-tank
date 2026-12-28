
import json

# Tool-trajectory audit (2026-12-28, JEV-as-auditor directive): the tool
# dispatch loop already keeps the mechanical gates -- an unknown-tool error
# back to the model, a policy refusal on unapproved commit-tier calls -- and
# logs each refusal to the action log. This sweep is the POST-HOC auditor,
# not a dispatcher: every 15 minutes it folds new action_log rows
# (tool_unknown / tool_policy_denied) into bounded per-(action, tool) counts,
# and a pattern past the threshold mints ONE count-free audit card -- the
# reviewer decides capability gap vs intended behavior from the cited tasks.
# It never sits in the tool-call path: no gate, no latency, no second
# hallucination source in the loop.
_TOOL_PATTERN_WINDOW_MS = 7 * 24 * 3600 * 1000
_TOOL_PATTERN_THRESHOLD = 3
_TOOL_PATTERN_SWEEP_MS = 15 * 60 * 1000
_TOOL_PATTERN_COOLDOWN_MS = 14 * 24 * 3600 * 1000
_TOOL_PATTERN_READ_LIMIT = 1000
_TOOL_PATTERN_FLAG_MAX = 200


def _read_tool_event_rows(since_s):
    """One bounded read of tool-trajectory events newer than `since_s`
    (action_log ts is REAL seconds). Raises on DB error; the caller
    fail-opens and retries on the next sweep."""
    import serve as _serve
    with _serve._db() as conn:
        return conn.execute(
            'SELECT ts, action, details FROM action_log '
            'WHERE ts > ? AND action IN (?, ?) ORDER BY ts LIMIT ?',
            (since_s, 'tool_unknown', 'tool_policy_denied',
             _TOOL_PATTERN_READ_LIMIT)).fetchall()


def _tool_pattern_audit_step(state, now_ms):
    """Fold new tool-event rows into per-(action, tool) counts and mint one
    audit card per pattern past the threshold. Same cadence-gated, bounded,
    pure-state-mutation shape as _reject_pattern_step, with the 2026-11-20
    repeat-leak lessons applied: count-free title for twin dedup, cooldown
    armed at MINT. The DB read is fail-open -- an unreadable log window is
    retried on the next sweep (cursor stays put)."""
    if now_ms - (state.get('lastToolPatternSweep') or 0) < _TOOL_PATTERN_SWEEP_MS:
        return
    state['lastToolPatternSweep'] = now_ms
    counts = state.setdefault('_toolEventCounts', {})
    if not isinstance(counts, dict):
        counts = state['_toolEventCounts'] = {}
    # Age out keys whose last hit left the 7-day window.
    for stale in [k for k, v in counts.items()
                  if not isinstance(v, dict)
                  or now_ms - (v.get('lastAtMs') or 0) > _TOOL_PATTERN_WINDOW_MS]:
        del counts[stale]
    since_s = float(state.get('toolEventSince') or 0)
    if since_s <= 0:
        # Cold start: read at most the audit window, never a full backfill.
        since_s = (now_ms - _TOOL_PATTERN_WINDOW_MS) / 1000.0
    try:
        rows = _read_tool_event_rows(since_s)
    except Exception as e:
        print(f'[tool-pattern] log read failed: {e}', flush=True)
        return
    for ts, action, raw in rows:
        tool = None
        task_id = None
        try:
            data = json.loads(raw) if raw else None
            if isinstance(data, dict):
                tool = data.get('tool')
                task_id = data.get('taskId')
        except Exception:
            pass
        if not isinstance(tool, str) or not tool:
            continue
        c = counts.setdefault(repr((action, tool)),
                              {'kind': action, 'tool': tool, 'count': 0,
                               'lastAtMs': 0, 'tasks': []})
        c['count'] = int(c.get('count') or 0) + 1
        try:
            c['lastAtMs'] = max(int(c.get('lastAtMs') or 0),
                                int(float(ts) * 1000))
        except (TypeError, ValueError):
            pass
        if isinstance(task_id, str) and task_id:
            tasks = c.setdefault('tasks', [])
            if task_id not in tasks:
                tasks.append(task_id)
            del tasks[:-5]
    if rows:
        try:
            state['toolEventSince'] = max(float(r[0]) for r in rows)
        except (TypeError, ValueError):
            pass
    flagged = state.setdefault('_toolPatternAuditState', {})
    if not isinstance(flagged, dict):
        flagged = state['_toolPatternAuditState'] = {}
    for key, c in sorted(counts.items()):
        if not isinstance(c, dict) \
                or int(c.get('count') or 0) < _TOOL_PATTERN_THRESHOLD:
            continue
        st = flagged.get(key)
        if isinstance(st, dict) and (st.get('cooldownUntil') or 0) > now_ms:
            continue
        title = (f"[PATTERN] tool-trajectory: repeated {c['kind']} "
                 f"for {c['tool']} -- audit the calls")
        # A live audit card with the same title blocks a duplicate mint even
        # past an expired cooldown (mirror of the reject-pattern live check).
        if any(isinstance(x, dict) and x.get('title') == title
               and x.get('status') in ('queued', 'walking', 'working',
                                       'repairing', 'needs_review', 'blocked')
               for x in (state.get('tasks') or {}).values()):
            continue
        evidence = '\n'.join(f"- task {t}" for t in (c.get('tasks') or [])[-5:])
        card = {
            'title': title,
            'room': 'observatory',
            'taskType': 'task',
            'deliverable': 'note',
            'teamId': None,
            'priority': 2,
            'sizeEstimate': 'S',
            'instructions': (
                f"Tool-trajectory audit: the action log recorded "
                f"{c['count']} '{c['kind']}' events for tool '{c['tool']}' "
                f"in the last 7 days. Tasks involved:\n{evidence}\n"
                "1) Sample the cited tasks (task_trace / activity_log) and "
                "decide the root cause. "
                "2) EITHER this is a capability gap -- finish the card with "
                "a concrete note naming the missing tool or rule (what it "
                "should do, who needs it) so the operator can card it, OR "
                "the calls were wrong or probing -- finish with the specific "
                "correction ('use X instead of Y'). "
                "Never re-run the tool calls yourself; the verdict is the "
                "deliverable."),
        }
        try:
            queue_work(state, [card])
            flagged[key] = {'kind': c['kind'], 'tool': c['tool'],
                            'title': title, 'mintedAt': int(now_ms),
                            # Cooldown arms at MINT, not at harvest: a
                            # minted-but-unharvested audit cannot re-mint
                            # inside its window (2026-11-20 lessons).
                            'cooldownUntil': int(now_ms)
                            + _TOOL_PATTERN_COOLDOWN_MS}
            over = len(flagged) - _TOOL_PATTERN_FLAG_MAX
            if over > 0:
                for stale in sorted(
                        flagged,
                        key=lambda k: flagged[k].get('cooldownUntil') or 0)[:over]:
                    del flagged[stale]
            from serve import log_action
            log_action(None, 'tool_pattern_flagged',
                       {'kind': c['kind'], 'tool': c['tool'],
                        'hits': c['count'], 'title': title},
                       authorized=True)
        except Exception as e:
            print(f'[tool-pattern] mint failed: {e}', flush=True)
