def _agent_calendar_events(state, agent_id, now_ms=None):
    """Derived per-agent calendar (collaboration layer slice 2, operator
    2026-12-10, rules of record in library/skills/collaboration-layer.md).

    The tank is tick-based and agent busy-state is scattered across several
    structures (task pointer, active-sprint membership, on-call rotation,
    scheduled-item ownership). A STORED calendar would drift from all four;
    the on-call precedent is derived-not-stored (on_call_agent's docstring),
    so this calendar is derived the same way: every caller gets a fresh
    projection of what this agent is committed to RIGHT NOW.

    Events (all busy):
      kind 'task'      -- assigned card, walking or working
      kind 'ceremony'  -- active sprint membership (sprint ceremonies)
      kind 'oncall'    -- the team's current on-call slot
      kind 'scheduled' -- a scheduled item this agent owns
      kind 'meeting'   -- a queued taskType 'meeting' card she attends
    Each event: {kind, title, busy: True, sourceRef, mandatory?}.
    Pure: reads state, returns a list; nothing stored."""
    now_ms = int(now_ms or time.time() * 1000)
    events = []
    a = (state.get('agents') or {}).get(agent_id)
    if isinstance(a, dict):
        task = (state.get('tasks') or {}).get(a.get('task'))
        if task and task.get('status') in ('working', 'walking'):
            events.append({'kind': 'task', 'busy': True,
                           'title': task.get('title') or 'Assigned card',
                           'sourceRef': a.get('task'),
                           'mandatory': task.get('taskType') == 'meeting'
                           and bool(task.get('mandatory'))})
        if task and task.get('taskType') == 'meeting':
            events.append({'kind': 'meeting', 'busy': True,
                           'title': task.get('title') or 'Meeting',
                           'sourceRef': a.get('task')})
    team_id = a.get('teamId') if isinstance(a, dict) else None
    if not team_id:
        team_id = agent_id  # most directors' team id IS their agent id
    for s in (state.get('sprints') or {}).values():
        if s.get('status') == 'active' and team_id in (s.get('teamIds') or []):
            events.append({'kind': 'ceremony', 'busy': True,
                           'title': s.get('name') or 'Active sprint',
                           'sourceRef': s.get('id')})
            break
    if a and isinstance(a, dict):
        director = a.get('director') or team_id
        try:
            if on_call_agent(state, director, now_ms=now_ms) == agent_id:
                events.append({'kind': 'oncall', 'busy': True,
                               'title': 'On call', 'sourceRef': None})
        except Exception:
            pass
    for item in (state.get('scheduledItems') or []):
        if not isinstance(item, dict) or item.get('enabled') is False:
            continue
        try:
            owners = _resolve_scheduled_owners(state, item)
        except Exception:
            owners = []
        if agent_id in owners:
            events.append({'kind': 'scheduled', 'busy': True,
                           'title': item.get('title') or 'Scheduled item',
                           'sourceRef': item.get('id')})
    return events


def _agent_busy_kinds(state, agent_id, now_ms=None):
    """Set of busy kinds on this agent's calendar right now. Empty set =
    free. The meeting scheduler (slice 3) reasons on kinds, not a single
    boolean: ceremony-busy solo -> reschedule; oncall -> do not pull."""
    return {e.get('kind') for e in _agent_calendar_events(state, agent_id,
                                                          now_ms)
            if e.get('busy')}
