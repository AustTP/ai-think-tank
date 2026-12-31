# ---------------------------------------------------------------------------
# The instrument panel (operator, 2026-12-30). Goals 1/2/10 fail without
# measurement: operator attention spent, tank pushes demanding attention,
# agent routine churn, gate refusals, and accepted fixes vs rework. Every
# number here is DERIVED from action_log -- no new write paths, so the panel
# can never become the noise it measures. Day buckets are computed in
# Python and each day is one indexed aggregate query; reads are cached for
# five minutes.
_OPS_PANEL_CACHE = {'ts': 0.0, 'data': None}
_OPS_PANEL_CACHE_TTL_S = 300
_OPS_PANEL_WINDOW_DAYS = 30

# Actions the tank pushes AT the operator (attention demanded, not given).
_OPS_PANEL_PUSHES = ('telegram_sent', 'telegram_digest_only',
                     'telegram_digest_written')
# Agent routine churn: loop events and maintenance noise that consumed
# cycles without producing value.
_OPS_PANEL_ROUTINE = ('failed_work_sm_replan', 'repair_mint_dropped_sticky',
                      'card_dedup_blocked', 'ci_premise_stale_dropped',
                      'scheduled_item_failure_streak', 'issue_mirror_failed',
                      'issue_mirror_status_failed', 'work_item_abandoned',
                      'content_run_abandoned', 'content_restart_cleared',
                      'operator_veto_window_expired',
                      'state_lock_held_too_long')
# Gate refusals: the completion machinery refusing a card. These are the
# delivery-floor signal (JUNE-179), not noise: each one is the gate working.
_OPS_PANEL_GATES = ('task_completion_refused', 'quality_gate_reject',
                    'grade_artifact_mismatch', 'task_review_requeued')
# Accepted fixes: a change lane merged (the tank's own code) or a repo work
# order merged (external repos, two approvals + green CI).
_OPS_PANEL_FIXES = ('change_lane_merged', 'repo_work_merged')
_OPS_PANEL_DEFINITIONS = {
    'operator_actions': 'action_log rows with agent_id=player: the '
                        'operator\'s own deliberate interactions',
    'operator_pushes': 'telegram push rows: attention the tank demanded',
    'agent_routine': 'loop and maintenance churn events (replan, repair '
                     'drops, dedup blocks, mirror failures, lock stalls)',
    'gate_refusals': 'completion-gate refusals and quality rejections: the '
                     'delivery floor working (see JUNE-179)',
    'accepted_fixes': 'change_lane_merged + repo_work_merged',
    'rework': 'issue_status / issue_mirror_status rows whose details carry '
              "from='done'/'closed' and a new open state: a fix item or "
              'mirror that came back',
}


def _ops_panel_day_bucket(now_ts):
    """UTC day strings for the window, oldest first."""
    import datetime
    today = datetime.datetime.fromtimestamp(now_ts, datetime.timezone.utc)
    out = []
    for offset in range(_OPS_PANEL_WINDOW_DAYS - 1, -1, -1):
        day = today - datetime.timedelta(days=offset)
        out.append(day.strftime('%Y-%m-%d'))
    return out


def _ops_panel_bucket(ts, days, starts):
    """Index of the UTC day a log ts falls in, or None outside the window.
    `starts` holds each day's start epoch (aligned with `days`)."""
    for i in range(len(days) - 1, -1, -1):
        if ts >= starts[i]:
            return i
    return None


def _ops_panel_metrics(now_ts=None):
    """The 30-day series. One indexed GROUP BY query per day; results are
    bucketed in Python so no cross-database date functions are needed."""
    import time as _time
    now_ts = _time.time() if now_ts is None else now_ts
    cached = _OPS_PANEL_CACHE
    if cached['data'] is not None and now_ts - cached['ts'] < \
            _OPS_PANEL_CACHE_TTL_S:
        return cached['data']
    days = _ops_panel_day_bucket(now_ts)
    import datetime
    starts = []
    for day in days:
        d = datetime.datetime.strptime(day, '%Y-%m-%d').replace(
            tzinfo=datetime.timezone.utc)
        starts.append(d.timestamp())
    series = {name: {day: 0 for day in days}
              for name in _OPS_PANEL_DEFINITIONS}
    series.pop('rework')  # rework is a detail parse, not an action count
    day_actions = []
    with _db() as conn:
        for i, start in enumerate(starts):
            end = starts[i + 1] if i + 1 < len(starts) else now_ts + 1
            for row in conn.execute(
                    'SELECT action, agent_id, COUNT(*) FROM action_log '
                    'WHERE ts >= ? AND ts < ? GROUP BY action, agent_id',
                    (start, end)):
                day_actions.append((i, row[0], row[1], row[2]))
    for i, action, actor, count in day_actions:
        if actor == 'player':
            series['operator_actions'][days[i]] += count
            continue
        if action in _OPS_PANEL_PUSHES:
            series['operator_pushes'][days[i]] += count
        elif action in _OPS_PANEL_ROUTINE:
            series['agent_routine'][days[i]] += count
        elif action in _OPS_PANEL_GATES:
            series['gate_refusals'][days[i]] += count
        elif action in _OPS_PANEL_FIXES:
            series['accepted_fixes'][days[i]] += count
    data = {'window_days': _OPS_PANEL_WINDOW_DAYS, 'series': series,
            'definitions': _OPS_PANEL_DEFINITIONS}
    cached['ts'] = now_ts
    cached['data'] = data
    return data


def _ops_panel_rework(limit=20):
    """Recent rework events: a fix item or mirror that came back after a
    terminal state. Only rows logged with a `from` field qualify; older
    rows predate the field and are invisible by design (the panel never
    guesses)."""
    out = []
    with _db() as conn:
        for row in conn.execute(
                'SELECT ts, action, details FROM action_log '
                "WHERE action IN ('issue_status', 'issue_mirror_status') "
                'ORDER BY id DESC LIMIT 2000'):
            try:
                details = json.loads(row[2] or '{}')
            except Exception:
                continue
            came_from = str(details.get('from') or '')
            if came_from not in ('done', 'closed'):
                continue
            if str(details.get('status') or details.get('state') or '') \
                    != 'open':
                continue
            out.append({'ts': row[0], 'action': row[1],
                        'key': details.get('key'),
                        'number': details.get('number'),
                        'from': came_from})
            if len(out) >= limit:
                break
    return out


@app.get('/api/ops/panel')
async def ops_panel(request: Request):
    authed, _actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    import time as _time
    data = _ops_panel_metrics()
    out = dict(data)
    out['series'] = {k: dict(v) for k, v in data['series'].items()}
    out['series']['rework'] = None  # rework is listed as events below
    out['rework_events'] = _ops_panel_rework()
    out['totals'] = {
        name: sum(v.values())
        for name, v in data['series'].items()}
    out['generatedAt'] = _time.time()
    return JSONResponse(out)