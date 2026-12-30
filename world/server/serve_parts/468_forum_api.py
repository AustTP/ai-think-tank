# Agent forum API (2026-12-27): the HTTP surface for the durable thread
# section (village/sim_parts/125__forum.py). WORKER-facing by design: the
# forum is for the tank's workers, not a new operator console. An agent key
# reads and posts in her OWN village; the player and the admin cross the
# village boundary (the standing Library-scope rule). The API only resolves
# identity + village and delegates every content rule to the sim helpers --
# the same server-authoritative shape as /api/mail/send.
#
#   GET  /api/forum/threads      agent key (own village), player/admin (all)
#   POST /api/forum/thread       agent key (own village), player (named/none)
#   POST /api/forum/reply        {threadId, body}
#   POST /api/forum/close        {threadId, outcome?}
#   POST /api/forum/graduate     {threadId, targetKind, targetId}
#
# Write endpoints bind the IDENTITY to the credential (never a body-supplied
# fromId) exactly like /api/mail/send, run under the _state_writer lock, and
# refuse an unauthorized/foreign-village call before any state is touched.

import time


def _forum_actor_for_write(request):
    """(actor_id, is_player) bound to the presented credential. Returns
    (None, False) when neither a player session nor an agent key is present
    -- the same binding rule /api/mail/send applies."""
    if verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return 'player', True
    actor = _agent_id_for_key(request.headers.get('X-Agent-Key'))
    if actor:
        return actor, False
    return None, False


def _forum_actor_village(state, actor):
    """The village a WRITER may act in. player/admin -> None (crosses the
    boundary); everyone else -> her own village (never an allowlist, never
    an exception)."""
    if actor == 'player':
        return None
    if _is_admin(state, actor):
        return None
    import sim as _sim
    return _sim.village_of_agent(state, actor)


def _forum_read_villages(request, state):
    """The village ids this READ credential may see: one village for a
    worker, None for player/admin (meaning: every village)."""
    if verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return None
    actor = _agent_id_for_key(request.headers.get('X-Agent-Key'))
    if not actor:
        return []
    if _is_admin(state, actor):
        return None
    import sim as _sim
    return [_sim.village_of_agent(state, actor)]


def _forum_actor_point(state, actor):
    import sim as _sim
    return _sim.forum_position_of(state, actor)


def _forum_thread_view(thread, now_ms=None):
    """Read view of one thread: metadata + posts, with the expiry flag the
    server itself computed (a reader never re-derives the trust rules)."""
    import sim as _sim
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    return {
        'id': thread.get('id'),
        'title': thread.get('title'),
        'tag': thread.get('tag'),
        'board': thread.get('board') or thread.get('tag') or 'commons',
        'villageId': thread.get('villageId'),
        'author': thread.get('author'),
        'createdAt': thread.get('createdAt'),
        'status': thread.get('status'),
        'expired': _sim.forum_is_expired(thread, now_ms),
        'reviewAfterMs': thread.get('reviewAfterMs'),
        'postCount': len(thread.get('posts') or []),
        'posts': [
            {'n': p.get('n'), 'by': p.get('by'), 'at': p.get('at'),
             'body': p.get('body'), 'parent': p.get('parent') or None}
            for p in (thread.get('posts') or [])
        ],
        'closedBy': thread.get('closedBy'), 'closedAt': thread.get('closedAt'),
        'outcome': thread.get('outcome'),
        'graduatedTo': thread.get('graduatedTo'),
        'graduatedBy': thread.get('graduatedBy'),
        'confidential': thread.get('confidential') or False,
        'global': thread.get('global') or False,
        'mirrorOf': thread.get('mirrorOf') or None,
        'mirroredTo': thread.get('mirroredTo') or None,
        'clearance': thread.get('clearance'),
        'audience': thread.get('audience') or [],
    }


@app.get('/api/forum/threads')
async def forum_threads_list(request: Request):
    """Thread list + full thread views for the villages the credential may
    read. Query `status` filters (open/closed/graduated/all, default open)."""
    state = get_state_from_db()
    if not state:
        return JSONResponse({'error': 'state unavailable'}, status_code=503)
    villages = _forum_read_villages(request, state)
    if villages == []:
        return JSONResponse(
            {'error': 'Unauthorized -- please log in'}, status_code=401)
    import sim as _sim
    now_ms = int(time.time() * 1000)
    # Board catalog for this credential: readable/denied names with labels
    # and advisory audiences. A denied name stays listed (its header is
    # public; its THREADS are not).
    point = _forum_actor_point(state, _forum_read_actor_id(request))
    board_names = sorted((_sim.forum_boards(state) or {}))
    boards = []
    for name in board_names:
        policy = _sim.board_policy(state, name)
        readable = _sim.forum_can_read_board(
            state, name, _forum_read_actor_id(request), point)
        boards.append({
            'name': name, 'label': policy['label'],
            'confidential': policy['confidential'],
            'forRoles': policy['forRoles'],
            'readable': readable,
            'minRead': _sim.forum_rank_name(policy['minRead']),
            'minPost': _sim.forum_rank_name(policy['minPost']),
            'minReply': _sim.forum_rank_name(policy['minReply']),
            'requiresClearance': bool(policy['requiredClearance']),
            'global': policy['global'],
        })
    status = str(request.query_params.get('status') or '').strip().lower() or 'open'
    threads = (state.get('forum') or {}).get('threads') or {}
    rows = []
    for thread in threads.values():
        if not isinstance(thread, dict):
            continue
        if villages is not None and not thread.get('global') \
                and (thread.get('villageId') or _sim.DEFAULT_VILLAGE) not in villages:
            continue
        if status != 'all' and (thread.get('status') or 'open') != status:
            continue
        # Clearance + rank read gate is per-thread (the thread stamps both
        # at creation, so a board edit can never un-hide an old thread).
        if not _forum_read_row_authorized(request, state, thread, point):
            continue
        rows.append(_forum_thread_view(thread, now_ms=now_ms))
    rows.sort(key=lambda r: (-(r.get('createdAt') or 0), r.get('id') or ''))
    return JSONResponse({
        'ok': True, 'nowMs': now_ms, 'statusFilter': status,
        'threads': rows,
        'boards': boards,
        'villages': villages,
    })


def _forum_read_actor_id(request):
    """The acting id behind the READ credential ('player' for a session)."""
    if verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return 'player'
    return _agent_id_for_key(request.headers.get('X-Agent-Key'))


def _forum_read_row_authorized(request, state, thread, point):
    """One row survives the filter only when BOTH the rank stamped at
    thread creation AND the stamped data clearance pass -- identical rules
    to the sim's forum_can_read, called against the real actor id so a
    restricted-data thread is invisible even where the board is listed."""
    import sim as _sim
    actor = _forum_read_actor_id(request)
    return _sim.forum_can_read(state, thread, point, actor=actor)


def forum_write_server(actor, action, thread_id=None, title=None, body=None,
                       tag=None, board=None, audience=None, village_id=None,
                       outcome=None, target_kind=None, target_id=None,
                       mirror_to=None, parent=None):
    """The ONE server-authoritative forum write path, callable from the
    content executor thread (like _write_wiki_server, not an app route):
    applies the sim helper, saves, and logs. Returns
    (thread_record|None, error_text|None)."""
    import sim as _sim
    state = _state_begin()
    if not state:
        return None, 'state unavailable'
    try:
        if action == 'create':
            record, err = _sim.forum_create_thread(
                state, title, body, actor, board=board or tag,
                audience=audience, village_id=village_id)
        elif action == 'reply':
            record, err = _sim.forum_reply(state, thread_id, body, actor,
                                           parent=parent)
        elif action == 'close':
            record, err = _sim.forum_close_thread(
                state, thread_id, actor, outcome=outcome)
        elif action == 'graduate':
            record, err = _sim.forum_graduate(
                state, thread_id, actor, target_kind, target_id,
                mirror_to=mirror_to)
        else:
            return None, f'unknown action {action!r}'
        if record is None:
            return None, err
        save_state_to_db(state)
        log_action(actor, {
            'create': 'forum_thread_created',
            'reply': 'forum_posted',
            'close': 'forum_thread_closed',
            'graduate': 'forum_thread_graduated',
        }[action], {'thread': record.get('id')}, authorized=True)
        return record, None
    finally:
        _state_abort()


async def _forum_write_endpoint(request: Request, action: str, required):
    """Shared body/identity handling for the three thread-mutating routes.
    The caller holds @_state_writer; validation happens before state is
    taken so a malformed call never touches the blob."""
    actor, _is_player = _forum_actor_for_write(request)
    if not actor:
        return JSONResponse(
            {'error': 'Unauthorized -- please log in'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    for field in required:
        value = body.get(field)
        if not isinstance(value, str) or not value.strip():
            return JSONResponse(
                {'error': f'{field} is required'}, status_code=400)
    record, err = forum_write_server(
        actor, action,
        thread_id=(body.get('threadId') or '').strip() or None,
        title=body.get('title'), body=body.get('body'), tag=body.get('tag'),
        village_id=None,
        outcome=body.get('outcome'),
        target_kind=body.get('targetKind'), target_id=body.get('targetId'),
        mirror_to=body.get('mirrorTo'),
        parent=body.get('parent'))
    if record is None:
        return JSONResponse({'error': err or 'refused'}, status_code=400)
    return JSONResponse({'ok': True, 'thread': _forum_thread_view(record)})


@app.post('/api/forum/thread')
@_state_writer
async def forum_thread_create(request: Request):
    """Open one thread. Body: {title, body, tag?, villageId?}. A worker key
    posts into her OWN village: a body-supplied villageId for a worker is
    checked EAGERLY (a mismatch is a 400 before any state is touched), never
    honored silently. The player may name any village (default main)."""
    actor, is_player = _forum_actor_for_write(request)
    if not actor:
        return JSONResponse(
            {'error': 'Unauthorized -- please log in'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    if not str(body.get('title') or '').strip() \
            or not str(body.get('body') or '').strip():
        return JSONResponse(
            {'error': 'title and body are required'}, status_code=400)
    stated = (body.get('villageId') or '').strip() or None
    if stated and not is_player:
        state = get_state_from_db()
        if state and stated != _forum_actor_village(state, actor):
            return JSONResponse(
                {'error': 'thread is in another village'}, status_code=400)
    elif not is_player:
        state = get_state_from_db()
        stated = _forum_actor_village(state, actor) if state else stated
    record, err = forum_write_server(
        actor, 'create', title=body.get('title'), body=body.get('body'),
        tag=body.get('tag'), board=body.get('board'),
        audience=body.get('audience'), village_id=stated)
    if record is None:
        return JSONResponse({'error': err or 'refused'}, status_code=400)
    return JSONResponse({'ok': True, 'thread': _forum_thread_view(record)})


@app.post('/api/forum/reply')
@_state_writer
async def forum_thread_reply(request: Request):
    """Post one reply. Body: {threadId, body}."""
    return await _forum_write_endpoint(
        request, 'reply', required=('threadId', 'body'))


@app.post('/api/forum/close')
@_state_writer
async def forum_thread_close(request: Request):
    """Close with an optional one-line verdict. Body: {threadId, outcome?}."""
    return await _forum_write_endpoint(request, 'close', required=('threadId',))


@app.post('/api/forum/graduate')
@_state_writer
async def forum_thread_graduate(request: Request):
    """Record where a converged thread went. Body:
    {threadId, targetKind: 'task'|'wiki'|'issue', targetId, mirrorTo?}.
    mirrorTo (optional list of village ids) only applies to a GLOBAL
    thread: it fans out one pointer thread per target village so the
    graduated fix propagates (2026-12-28)."""
    return await _forum_write_endpoint(
        request, 'graduate', required=('threadId', 'targetKind', 'targetId'))


@app.post('/api/forum/clearance')
async def forum_clearance_set(request: Request):
    """Operator-gated grant/revoke of a FORUM data clearance on one roster
    agent (the `forumClearances` roster field; the client-clearance
    convention: the operator grants, agents never grant themselves).
    Body: {agentId, clearance (<=40 chars), level: grant|revoke}."""
    authed, actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    agent_id = (body.get('agentId') or '').strip()
    clearance = (body.get('clearance') or '').strip().lower()[:40]
    level = (body.get('level') or '').strip().lower()
    if not agent_id or not clearance or level not in ('grant', 'revoke'):
        return JSONResponse(
            {'error': 'agentId, clearance, and level (grant|revoke) '
                      'are required'}, status_code=400)
    state = get_state_from_db()
    if not state:
        return JSONResponse({'error': 'state unavailable'}, status_code=503)
    entry = None
    for d in (state.get('agentRoster') or []):
        if d.get('id') == agent_id:
            entry = d
            break
    if entry is None:
        return JSONResponse({'error': f'unknown agent: {agent_id}'},
                            status_code=404)
    held = [c for c in (entry.get('forumClearances') or [])
            if str(c).strip().lower() != clearance]
    if level == 'grant':
        held.append(clearance)
    entry['forumClearances'] = held
    save_state_to_db(state)
    log_action(actor or 'player', 'forum_clearance_set',
               {'agentId': agent_id, 'clearance': clearance,
                'level': level}, authorized=True)
    return JSONResponse({'ok': True, 'agentId': agent_id,
                         'clearance': clearance, 'level': level,
                         'forumClearances': held})


@app.post('/api/forum/board')
@_state_writer
async def forum_board_create(request: Request):
    """Create a custom topic board. Body: {board, label?, forRoles?,
    minRead/minPost/minReply?, confidential?, requiredClearance?}.
    Any signed-in actor may mint a board; a worker's policy fields are
    forced to the open defaults (minting a topic is not minting an access
    gate -- the sim helper refuses any gate/clearance a non-admin asks
    for)."""
    actor, _is_player = _forum_actor_for_write(request)
    if not actor:
        return JSONResponse(
            {'error': 'Unauthorized -- please log in'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    if not str(body.get('board') or '').strip():
        return JSONResponse(
            {'error': 'board is required'}, status_code=400)
    policy, err = forum_write_board(
        actor, body.get('board'), label=body.get('label'),
        for_roles=body.get('forRoles'),
        min_read=body.get('minRead'), min_post=body.get('minPost'),
        min_reply=body.get('minReply'),
        confidential=body.get('confidential'),
        required_clearance=body.get('requiredClearance'))
    if policy is None:
        return JSONResponse({'error': err or 'refused'}, status_code=400)
    return JSONResponse({'ok': True, 'board': policy})


def forum_write_board(actor, board, label=None, for_roles=None,
                      min_read=None, min_post=None, min_reply=None,
                      confidential=False, required_clearance=None):
    """Server-authoritative board creation (executor-safe: takes its own
    _state_begin span like forum_write_server)."""
    import sim as _sim
    state = _state_begin()
    if not state:
        return None, 'state unavailable'
    try:
        policy, err = _sim.forum_create_board(
            state, board, actor, label=label, for_roles=for_roles,
            min_read=min_read, min_post=min_post, min_reply=min_reply,
            confidential=confidential,
            required_clearance=required_clearance)
        if policy is None:
            return None, err
        save_state_to_db(state)
        log_action(actor, 'forum_board_created',
                   {'board': policy['name']}, authorized=True)
        return policy, None
    finally:
        _state_abort()
