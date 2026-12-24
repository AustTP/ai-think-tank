# Client-engagement clearances (operator, 2026-12-16).
#
# The tank may RENT agents to external clients. A client's material lives
# under library/clients/<client>/ (confidential to that engagement) and
# library/clients/<client>/restricted/ (a named allowlist inside the
# engagement -- Southwest-style restricted). Clearances are roster fields
# the operator grants per agent:
#   clientClearances: ['acme', 'globex']  -- staffed engagements
#   clientRestricted: ['acme']            -- the restricted-subtree allowlist
#
# Everything OUTSIDE clients/ stays internal, exactly as today: any tank
# agent reads it. Client namespaces are deny-by-default: an agent without
# the engagement's clearance cannot read, search-match, or write there, and
# the player/admin always crosses. One client = one namespace no matter how
# many agents it hires; one agent may hold several clearances (clients can
# hire the same strong agent), while artifacts and conversations stay
# single-engagement scoped per task (the completion gate refuses a client
# deliverable that cites ANOTHER client's material -- see
# _research_client_citation_leak in the sim's provenance gate).
import re

@app.post('/api/clients/clearance')
async def clients_clearance_set(request: Request):
    """Operator-gated grant/revoke of engagement clearances on one roster
    agent. Body: {"agentId": ..., "client": "acme",
    "level": "client"|"restricted"|"none"}. 'client' adds the engagement,
    'restricted' adds the engagement AND its restricted allowlist, 'none'
    revokes both for that client. The operator sees everything; agents never
    grant themselves."""
    authed, actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    agent_id = (body.get('agentId') or '').strip()
    client = (body.get('client') or '').strip().lower()
    level = (body.get('level') or '').strip().lower()
    if not agent_id or not client or level not in ('client', 'restricted', 'none'):
        return JSONResponse(
            {'error': 'agentId, client, and level (client|restricted|none) are required'},
            status_code=400)
    import re as _re
    if not _re.match(r'^[a-z0-9][a-z0-9_.-]*$', client):
        return JSONResponse({'error': 'invalid client name'}, status_code=400)
    state = get_state_from_db()
    if not state:
        return JSONResponse({'error': 'state unavailable'}, status_code=503)
    entry = None
    for d in (state.get('agentRoster') or []):
        if d.get('id') == agent_id:
            entry = d
            break
    if entry is None:
        return JSONResponse({'error': f'unknown agent: {agent_id}'}, status_code=404)
    clients = [c for c in (entry.get('clientClearances') or [])
               if str(c).strip() and str(c).strip().lower() != client]
    restricted = [c for c in (entry.get('clientRestricted') or [])
                  if str(c).strip() and str(c).strip().lower() != client]
    if level in ('client', 'restricted'):
        clients.append(client)
    if level == 'restricted':
        restricted.append(client)
    entry['clientClearances'] = clients
    entry['clientRestricted'] = restricted
    save_state_to_db(state)
    log_action(actor or 'player', 'client_clearance_set',
               {'agentId': agent_id, 'client': client, 'level': level},
               authorized=True)
    return JSONResponse({'ok': True, 'agentId': agent_id, 'client': client,
                         'level': level,
                         'clientClearances': clients,
                         'clientRestricted': restricted})


def _library_path_client(rel_path):
    """The (client, restricted) a Library-relative path belongs to, or None
    for internal tree paths. clients/<name>/... is that engagement's
    confidential tree; clients/<name>/restricted/... additionally lives in
    the named-subset subtree."""
    norm = (rel_path or '').strip().strip('/').split('/')
    if len(norm) >= 2 and norm[0] == 'clients' and norm[1]:
        restricted = len(norm) >= 3 and norm[2] == 'restricted'
        return norm[1].lower(), restricted
    return None


def _agent_client_clearances(state, agent_id):
    """(engagements, restricted_allowlist) for one agent, from the roster.
    Player/admin cross everything, so callers check that separately."""
    for d in ((state or {}).get('agentRoster') or []):
        if d.get('id') == agent_id:
            clients = {str(c).strip().lower()
                       for c in (d.get('clientClearances') or []) if str(c).strip()}
            restricted = {str(c).strip().lower()
                          for c in (d.get('clientRestricted') or []) if str(c).strip()}
            return clients, restricted
    return set(), set()


def _is_client_unrestricted(state, agent_id):
    """True when the caller crosses client boundaries outright: the player
    (operator) or an admin agent. Unknown state means no admin resolution,
    so only the literal player crosses."""
    if not agent_id or agent_id == 'player':
        return True
    return bool(state) and _is_admin(state, agent_id)


def _may_access_client_path(state, agent_id, rel_path):
    """Read-or-write permission for a client namespace path. Internal paths
    (no client) are always allowed -- today's behavior, unchanged. Restricted
    subtrees additionally require the named allowlist. Unknown state fails
    OPEN for internal paths only (they were always readable); a client path
    with no state to verify against is refused (deny-by-default)."""
    info = _library_path_client(rel_path)
    if not info:
        return True
    if not state:
        return False
    if _is_client_unrestricted(state, agent_id):
        return True
    client, restricted = info
    clients, restricted_allow = _agent_client_clearances(state, agent_id)
    if client not in clients:
        return False
    if restricted and client not in restricted_allow:
        return False
    return True


def _may_access_client_path_for(agent_id, rel_path):
    """The state-loading form the tools and endpoints call."""
    return _may_access_client_path(get_state_from_db(), agent_id, rel_path)


def _searcher_client_clearances(agent_id):
    """The search filter for one caller: None when the caller crosses client
    boundaries (player/admin/no scope data), else (engagements, restricted).
    _library_search_matches skips the client filter for None, mirroring the
    village scope's allowed=None convention."""
    state = get_state_from_db()
    if _is_client_unrestricted(state, agent_id):
        return None
    return _agent_client_clearances(state, agent_id)


_TASK_SCOPE_RE = re.compile(r'clients/([a-z0-9][a-z0-9_.-]*)/', re.IGNORECASE)


def _may_see_task(state, agent_id, task):
    """Card-level confidentiality (2026-12-16): a client-scoped task's
    title, criteria, paths, and notes are visible only to agents cleared
    for that engagement (player/admin cross). Internal tasks stay visible
    to everyone -- today's behavior, unchanged. A synthetic path reuses the
    path-based clearance logic for the scope name.

    Shared tenancy (2026-12-24): a card stamped `ownerCustomer` is a
    renter's work, and other renters' workers must not even see it exists
    (existence itself is the leak, same rule as the client scope). The
    owner's bound agents and the tank's own unbound staff see it; a card
    with no owner stays visible to everyone. The client-namespace scope
    below still applies on top."""
    if not isinstance(task, dict):
        return True
    owner = str(task.get('ownerCustomer') or '')
    collab = {str(c) for c in (task.get('collabCustomers') or [])
              if isinstance(c, str) and c.strip()}
    if owner or collab:
        try:
            from integrations.bank import _pilot_customer_for_agent
            bound = _pilot_customer_for_agent(agent_id)
        except Exception:
            bound = None
        # The tank's own unbound staff (None) see every renter's cards;
        # only a DIFFERENT renter's worker is excluded -- except on a
        # COLLAB card (2026-12-24), which names every participating
        # customer: their workers see it too (shared work is explicit).
        allowed = collab | {owner} if owner else collab
        if bound is not None and str(bound) not in allowed:
            return False
    scope = _task_client_scope(task)
    if not scope:
        return True
    return _may_access_client_path(state, agent_id, 'clients/%s/x.md' % scope)


def _may_see_task_for(agent_id, task):
    """The state-loading form the task-surface tools call."""
    return _may_see_task(get_state_from_db(), agent_id, task)


def _task_client_scope(task):
    """The engagement a task works on, derived from client-namespace
    references in the task's own fields (instructions, user story,
    acceptance criteria, summary/title, and the path fields). Returns the
    client name, or None for internal work. Two DIFFERENT clients
    referenced is ambiguous -- None, and the contamination gate catches the
    mixing at deliverable time. Deriving scope from the task itself (not a
    separate flag) means every surface that classifies client work --
    hybrid memory placement, meeting staffing, minutes location -- stays
    consistent with the paths the task actually names."""
    if not isinstance(task, dict):
        return None
    parts = []
    for key in ('instructions', 'userStory', 'acceptanceCriteria', 'summary',
                'title', 'reason', 'screen'):
        v = task.get(key)
        if isinstance(v, str):
            parts.append(v)
    for key in ('sourcePaths', 'sourceFiles'):
        v = task.get(key)
        if isinstance(v, (list, tuple)):
            parts.extend(str(p) for p in v)
        elif isinstance(v, str):
            parts.append(v)
    for key in ('reportPath', 'libraryPath'):
        v = task.get(key)
        if isinstance(v, str):
            parts.append(v)
    found = []
    for text in parts:
        for m in _TASK_SCOPE_RE.findall(text or ''):
            m = m.lower()
            if m not in found:
                found.append(m)
    if len(found) == 1:
        return found[0]
    return None
