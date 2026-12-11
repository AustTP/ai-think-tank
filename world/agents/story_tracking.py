"""Durable story lineage, accountable scrum ownership and cost rollups."""
import math

LINKS = ('reviewOf', 'investigationOf', 'recoveryOf')
TERMINAL = frozenset(
    ('done', 'closed', 'rejected', 'cancelled', 'abandoned'))


def _frozen(task):
    """A terminal card's lineage keys (rootStoryId/scrumMasterId/requestId)
    and ownSpendUsd are historical facts: they stopped changing when the
    card went terminal. Re-stamping them costs the same as live cards, and
    refresh() runs per tick over ALL tasks -- 11,383 frozen cards at
    ~2s/tick was the py-spy storm behind the tick freezes (2026-12-11).
    Aggregate their stored keys; re-stamp only the rare legacy card whose
    keys were never written."""
    return (str(task.get('status') or '').lower() in TERMINAL
            and task.get('rootStoryId') is not None)


def budget(value):
    if isinstance(value, str):
        value = value.strip()
    if value is None or value == '':
        return None
    if isinstance(value, bool):
        raise ValueError('Budget must be a positive dollar amount or blank.')
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError('Budget must be a positive dollar amount or blank.') from None
    if not math.isfinite(number) or number <= 0:
        raise ValueError('Budget must be a positive dollar amount or blank.')
    return number


def root(state, task):
    seen = set()
    while task and task.get('id') not in seen:
        seen.add(task.get('id'))
        pid = next((task.get(k) for k in LINKS if task.get(k)), None)
        parent = (state.get('tasks') or {}).get(pid)
        if not parent:
            break
        task = parent
    return task or {}


def stamp(state, task, roster=None, backlog=None, teams=None):
    # Per-call index params (2026-12-11, profiled live): stamp() rebuilt a
    # 151-agent roster dict and linear-scanned backlogRequests/teams for
    # EVERY task, and costs()/refresh() call it for all 11,383 tasks --
    # the py-spy storm behind the 33s tick freezes (story_tracking.py:38
    # was ~45% of the executor threads' samples). Callers that stamp many
    # tasks pass the indices once; single-task callers keep the old shape.
    parent = root(state, task)
    request_id = parent.get('workOrderId') or parent.get('requestId') or task.get('workOrderId') or task.get('requestId') or (parent.get('reviewContract') or {}).get('parentWorkOrderId')
    if backlog is None:
        backlog = state.get('backlogRequests') or []
    if roster is None:
        roster = {r.get('id'): r for r in state.get('agentRoster') or []}
    if teams is None:
        teams = state.get('teams') or []
    request = next((r for r in backlog if r.get('id') == request_id), {})
    team_id = parent.get('teamId') or request.get('teamId') or roster.get(parent.get('assignedTo'), {}).get('director')
    team = next((t for t in teams if t.get('id') == team_id or t.get('directorId') == team_id), {})
    master = parent.get('scrumMasterId') or request.get('scrumMasterId') or team.get('scrumMasterId')
    if not master:
        master = next((t.get('scrumMasterId') for t in state.get('teams') or [] if t.get('scrumMasterId')), None)
    task.update(rootStoryId=parent.get('id') or task.get('rootStoryId'), scrumMasterId=master,
                requestId=request_id)
    if request_id:
        task['workOrderId'] = request_id
    if parent.get('workOrderStoryId'):
        task['workOrderStoryId'] = parent['workOrderStoryId']
    if parent.get('budgetUnlimited') is True:
        task.update(budgetUnlimited=True, budgetUsd=0.0)
    return task


def costs(state, ledger):
    stories, requests, masters = {}, {}, {}
    # Build the lookup indices ONCE for the whole pass (see stamp()).
    backlog = state.get('backlogRequests') or []
    roster = {r.get('id'): r for r in state.get('agentRoster') or []}
    teams = state.get('teams') or []
    for task in (state.get('tasks') or {}).values():
        if not _frozen(task):
            stamp(state, task, roster=roster, backlog=backlog, teams=teams)
        entry = ledger.get('__task__/' + task['id']) or {}
        used, calls = float(entry.get('used') or 0), int(entry.get('calls') or 0)
        task.update(ownSpendUsd=used, ownSpendCalls=calls)
        for mapping, key in ((stories, task['rootStoryId']), (requests, task.get('requestId')), (masters, task.get('scrumMasterId'))):
            if key:
                row = mapping.setdefault(key, {'used': 0.0, 'calls': 0})
                row['used'] += used
                row['calls'] += calls
    for request in state.get('backlogRequests') or []:
        entry = ledger.get('__task__/request/' + request['id']) or {}
        row = requests.setdefault(request['id'], {'used': 0.0, 'calls': 0})
        row['used'] += float(entry.get('used') or 0)
        row['calls'] += int(entry.get('calls') or 0)
        master = request.get('scrumMasterId')
        if master:
            owner = masters.setdefault(master, {'used': 0.0, 'calls': 0})
            owner['used'] += float(entry.get('used') or 0)
            owner['calls'] += int(entry.get('calls') or 0)
    return {'stories': stories, 'requests': requests, 'scrumMasters': masters}


def refresh(state, ledger):
    # Same once-per-call indices as costs() (see stamp()).
    backlog = state.get('backlogRequests') or []
    roster = {r.get('id'): r for r in state.get('agentRoster') or []}
    teams = state.get('teams') or []
    view = costs(state, ledger)
    for task in (state.get('tasks') or {}).values():
        if _frozen(task):
            continue
        task['storySpendUsd'] = view['stories'].get(task['rootStoryId'], {}).get('used', 0.0)
    state['storyCostTracking'] = view
    for item in state.get('workQueue') or []:
        stamp(state, item, roster=roster, backlog=backlog, teams=teams)
    return view


def _cap(value):
    try:
        return budget(value) if value else None
    except ValueError:
        return None


def exhausted(state, ledger, task_id):
    task = (state.get('tasks') or {}).get(task_id)
    request_id = task_id[len('request/'):] if task_id.startswith('request/') else None
    if task:
        stamp(state, task)
        request_id = task.get('requestId')
        parent = root(state, task)
        story_cap = _cap(parent.get('budgetUsd'))
        if story_cap is not None and costs(state, ledger)['stories'].get(parent.get('id'), {}).get('used', 0.0) >= story_cap:
            return True
    request = next((r for r in state.get('backlogRequests') or [] if r.get('id') == request_id), None)
    cap = request.get('requestBudgetUsd') if request else None
    if cap is None:
        return False
    return costs(state, ledger)['requests'].get(request_id, {}).get('used', 0.0) >= cap


def budget_status(state, ledger, task_id):
    task = (state.get('tasks') or {}).get(task_id)
    request_id = task_id[len('request/'):] if task_id.startswith('request/') else None
    if task:
        stamp(state, task)
        request_id = task.get('requestId')
    request = next((r for r in state.get('backlogRequests') or [] if r['id'] == request_id), {})
    choices = []
    if request.get('requestBudgetUsd') is not None:
        usage = costs(state, ledger)['requests'].get(request_id, {'used':0.0,'calls':0})
        choices.append({'scope':'request', 'id':request_id, 'budgetUsd':request['requestBudgetUsd'], **usage})
    if task:
        parent = root(state, task)
        cap = _cap(parent.get('budgetUsd'))
        if cap is not None:
            usage = costs(state, ledger)['stories'].get(parent.get('id'), {'used':0.0,'calls':0})
            choices.append({'scope':'story', 'id':parent.get('id'), 'budgetUsd':cap, **usage})
    if choices:
        return min(choices, key=lambda row:row['budgetUsd']-row['used'])
    if task and parent.get('budgetUnlimited') is True:
        usage = costs(state, ledger)['stories'].get(parent.get('id'), {'used':0.0,'calls':0})
        return {'scope':'unlimited', 'id':parent.get('id'), 'budgetUsd':None, **usage}
    entry = ledger.get('__task__/' + task_id) or {}
    return {'scope':'task', 'id':task_id, 'budgetUsd':(task or {}).get('budgetUsd'),
            'used':float(entry.get('used') or 0), 'calls':int(entry.get('calls') or 0)}


def closed(state, task_id):
    task = (state.get('tasks') or {}).get(task_id)
    return bool(task and (task.get('status') in ('cancelled','abandoned') or root(state,task).get('playerAcceptance')))
