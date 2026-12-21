# Slack team-channel bridge (operator, 2026-12-21).
#
# The operator scenario: every team gets its own Slack channel; each card
# becomes a THREAD in its team's channel; the operator (and team members)
# mark cards done / cancelled / duplicate by replying in the thread with the
# keyword, and the bridge applies the status to the live card.
#
# The Slack app A0CUMV3665P is already created; the operator completes the
# workspace install and puts the Bot User OAuth Token (xoxb-...) in .env as
# SLACK_BOT_TOKEN. Without that token the whole bridge is dormant (one
# print, no errors) -- a missing Slack setup must never touch the tank.
#
# v1 design decisions (operator-approved scope):
#   * Web-API POLLING, not Socket Mode: the app-level (xapp) token only
#     serves Socket Mode, and the Events-API subscription setup is one more
#     click surface a non-technical operator must maintain. Polling every
#     SLACK_BRIDGE_INTERVAL_S (default 120s) is simpler and restart-safe.
#   * Bridge bookkeeping (channel ids, thread roots, poll cursors) lives in
#     the `settings` table, NOT the state blob: the sim saves the state blob
#     every tick, and a background loop writing into it would race the sim's
#     saves. settings is a plain KV the sim never touches.
#   * Status changes apply through the OPERATOR endpoints on the loopback
#     (self-calls with a bridge-minted player session), so every guard,
#     ledger (operatorOutcomes), history event, and audit row the operator's
#     own clicks produce is produced identically by a Slack command.
#   * A human reply is trusted; bot/user app messages never count. v1 has
#     no per-user allowlist -- the workspace has exactly one human. Tighten
#     with SLACK_ALLOWED_USER_IDS (comma-separated) when more humans join.
#   * Trigger actions mirrored into threads: task_assigned (opens the
#     thread), task_completed, task_card_cancel, task_card_done, quality
#     gate rejects, review requeues, work-item abandonments, and
#     specialist_task_escalated (the operator taste signal).

import json as _slack_json
import time as _slack_time
import time as _time
import urllib.request as _slack_urllib
import re as _slack_re

_SLACK_BRIDGE_INTERVAL_S = int(_load_env().get('SLACK_BRIDGE_INTERVAL_S') or 120)
_SLACK_MIRROR_ACTIONS = (
    'task_assigned', 'task_completed', 'task_card_cancel', 'task_card_done',
    'quality_gate_reject', 'task_review_requeued', 'work_item_abandoned',
    'specialist_task_escalated', 'task_parked_gate_refused',
)
_SLACK_TEXT_LIMIT = 2900
_SLACK_THREAD_CAP = 500


def _slack_api(method, payload=None, token=None):
    """One Slack Web API call. Returns the parsed response dict; network
    failures return {'ok': False, 'error': ...} -- the sweep fails open and
    retries on the next tick, never throws."""
    token = token or _load_env().get('SLACK_BOT_TOKEN')
    if not token:
        return {'ok': False, 'error': 'no_token'}
    data = _slack_json.dumps(payload or {}).encode()
    req = _slack_urllib.Request(
        f'https://slack.com/api/{method}', data=data, method='POST',
        headers={'Content-Type': 'application/json; charset=utf-8',
                 'Authorization': f'Bearer {token}'})
    try:
        with _slack_urllib.urlopen(req, timeout=20) as resp:
            return _slack_json.loads(resp.read().decode('utf-8', 'replace'))  # nosec B310 -- fixed slack.com host
    except Exception as exc:
        return {'ok': False, 'error': f'request failed: {exc}'}


def _slack_setting(key, default=None):
    try:
        return _get_setting(key, default)
    except Exception:
        return default


def _slack_set_setting(key, value):
    try:
        _set_setting(key, _slack_json.dumps(value))
    except Exception:
        pass


def _slack_bridge_book():
    """The bridge's bookkeeping: channels map, threads map, cursors."""
    book = _slack_setting('slack_bridge_book') or {}
    if not isinstance(book, dict):
        book = {}
    book.setdefault('channels', {})
    book.setdefault('threads', {})
    book.setdefault('seen_action_ts', _slack_time.time() - 3600)
    book.setdefault('replied_ts', {})
    return book


def _slack_team_channel_name(team_id):
    """Slack channel names: lowercase letters/digits/hyphen/underscore, <=21
    chars, must start with a letter or digit."""
    name = _slack_re.sub(r'[^a-z0-9-_]+', '-', str(team_id or '').lower()).strip('-')
    return f'team-{name or "unknown"}'[:21]


def _slack_invite_users(book):
    """Workspace user ids the bridge invites into every channel it creates,
    so the operator's sidebar shows the team channels the moment they come
    into being (operator question 2026-12-21: bot-created public channels
    do not auto-appear). Configured via SLACK_INVITE_USERS (comma-
    separated); when unset, auto-detect: the workspace's non-bot human
    member, cached in the book. No humans found -> nobody to invite."""
    if 'invite_users' in book:
        return book['invite_users']
    users = None
    configured = _load_env().get('SLACK_INVITE_USERS', '')
    if configured.strip():
        users = [u.strip() for u in configured.split(',') if u.strip()]
    else:
        listing = _slack_api('users.list', {'limit': 200})
        humans = [m['id'] for m in (listing.get('members') or [])
                  if not m.get('is_bot') and not m.get('deleted')
                  and not m.get('is_app_user')]
        # Exactly one human = the operator; two or more = ambiguous, invite
        # them all so nobody's sidebar misses a team (opt-out: set
        # SLACK_INVITE_USERS to a single id).
        users = humans or None
    # Cache ONLY a configured list. A failed auto-detect (the bot token
    # lacking users:read, live 2026-12-21) must retry on a later sweep:
    # the operator adds the scope and the very next channel creation
    # invites without a restart.
    if configured.strip():
        book['invite_users'] = users
        _slack_set_setting('slack_bridge_book', book)
    return users


def _slack_ensure_channel(book, team_id):
    """One channel per team id, created once and cached in the book. A
    name_taken answer is resolved by searching conversations.list (the
    channel may pre-exist from an earlier bridge run)."""
    if team_id in book['channels']:
        return book['channels'][team_id]
    name = _slack_team_channel_name(team_id)
    resp = _slack_api('conversations.create', {'name': name})
    if not resp.get('ok') and resp.get('error') == 'name_taken':
        listing = _slack_api('conversations.list',
                             {'types': 'public_channel', 'limit': 200})
        for ch in listing.get('channels') or []:
            if ch.get('name') == name and not ch.get('is_archived'):
                resp = {'ok': True, 'channel': ch}
                break
    if resp.get('ok'):
        ch = resp['channel']
        book['channels'][team_id] = {'id': ch['id'], 'name': name}
        invitees = _slack_invite_users(book)
        if invitees:
            invite = _slack_api('conversations.invite',
                                {'channel': ch['id'], 'users': ','.join(invitees)})
            if not invite.get('ok'):
                # A failed invite never blocks the channel: the operator can
                # always Browse channels -> Join. Log it so the failure is
                # visible rather than silent.
                try:
                    log_action('system', 'slack_invite_failed',
                               {'teamId': team_id, 'channelId': ch['id'],
                                'error': invite.get('error')}, authorized=True)
                except Exception:
                    pass
        _slack_set_setting('slack_bridge_book', book)
        try:
            log_action('system', 'slack_channel_created',
                       {'teamId': team_id, 'channelId': ch['id'], 'name': name},
                       authorized=True)
        except Exception:
            pass
        return book['channels'][team_id]
    return None


def _slack_task_ref(task_id):
    """(teamId, title) for a card, read through the same state reader the
    rest of the tank uses. Unknown/archived cards return (None, None)."""
    try:
        state = get_state_from_db() or {}
    except Exception:
        return None, None
    task = (state.get('tasks') or {}).get(task_id)
    if not task and isinstance(state.get('tasks'), dict):
        for parent in state['tasks'].values():
            nested = (parent.get('tasks') or {}).get(task_id) \
                if isinstance(parent.get('tasks'), dict) else None
            if nested:
                task = nested
                break
    if not isinstance(task, dict):
        return None, None
    return task.get('teamId'), (task.get('title') or '')[:160]


def _slack_post_card_update(book, task_id, action, detail, agent_id):
    team_id, title = _slack_task_ref(task_id)
    if not team_id:
        return
    ch = _slack_ensure_channel(book, team_id)
    if not ch:
        return
    thread = book['threads'].get(task_id)
    text = f'`{task_id}` *{title or "(untitled)"}* -- {action}' \
           + (f': {detail}' if detail else '')
    payload = {'channel': ch['id'], 'text': text[:_SLACK_TEXT_LIMIT]}
    if thread:
        payload['thread_ts'] = thread['ts']
    resp = _slack_api('chat.postMessage', payload)
    if resp.get('ok') and not thread:
        book['threads'][task_id] = {'channelId': ch['id'], 'ts': resp['ts'],
                                    'title': title, 'teamId': team_id,
                                    'openedAt': _slack_time.time()}
        # Cap the thread map so the settings row cannot grow without bound.
        if len(book['threads']) > _SLACK_THREAD_CAP:
            oldest = sorted(book['threads'].items(),
                            key=lambda kv: kv[1].get('openedAt') or 0)
            for key, _v in oldest[:len(book['threads']) - _SLACK_THREAD_CAP]:
                book['threads'].pop(key, None)
        _slack_set_setting('slack_bridge_book', book)


_SLACK_ACTION_TEXT = {
    'task_assigned': 'card opened -- thread for status commands',
    'task_completed': 'completed',
    'task_card_cancel': 'cancelled',
    'task_card_done': 'marked DONE',
    'quality_gate_reject': 'quality gate sent it back',
    'task_review_requeued': 'review sent it back for rework',
    'work_item_abandoned': 'abandoned after repeated failed assignments',
    'specialist_task_escalated': 'escalated to the configured model tiers',
    'task_parked_gate_refused': 'park: gate refused (deliverable gap)',
}

_SLACK_COMMANDS = (
    ('done', 'done'), ('cancel', 'cancelled'), ('duplicate', 'duplicate'),
)


def _slack_apply_command(task_id, command, user):
    """Apply a Slack status command through the operator endpoints on the
    loopback, so every guard/ledger the operator's own clicks produce is
    produced identically. `done` rides this part's own endpoint; cancel and
    duplicate ride /api/tasks/<id>/cancel."""
    from serve import create_session as _mk_session, SESSION_COOKIE_NAME as _ck
    sid = _mk_session()
    base = SELF_BASE_URL
    if command == 'done':
        path = f'/api/tasks/{task_id}/done'
        body = {'source': 'slack', 'by': user}
    else:
        path = f'/api/tasks/{task_id}/cancel'
        body = {'reason': f'Slack command by {user}'
               + (' (marked duplicate)' if command == 'duplicate' else ''),
                'source': 'slack'}
    data = _slack_json.dumps(body).encode()
    req = _slack_urllib.Request(
        base + path, data=data, method='POST',
        headers={'Content-Type': 'application/json'})
    # urllib does not do cookies natively here; add the header manually.
    req.add_header('Cookie', f'{_ck}={sid}')
    try:
        with _slack_urllib.urlopen(req, timeout=30) as resp:  # nosec B310 -- fixed SELF_BASE_URL loopback
            out = _slack_json.loads(resp.read().decode('utf-8', 'replace') or '{}')
    except Exception as exc:
        out = {'ok': False, 'error': f'loopback failed: {exc}'}
    try:
        log_action('system', 'slack_command_applied',
                   {'taskId': task_id, 'command': command, 'user': user,
                    'result': out.get('ok', out.get('error'))}, authorized=True)
    except Exception:
        pass
    return out


def _slack_poll_thread_commands(book):
    """Read each tracked thread's replies newer than the last poll and apply
    the first recognized command keyword from a HUMAN reply."""
    token = _load_env().get('SLACK_BOT_TOKEN')
    if not token:
        return
    now = _slack_time.time()
    for task_id, thread in list(book['threads'].items()):
        cursor_key = f"replies:{task_id}"
        since = book['replied_ts'].get(cursor_key) or (now - 86400)
        resp = _slack_api('conversations.replies',
                          {'channel': thread['channelId'],
                           'ts': thread['ts'], 'oldest': since,
                           'limit': 50}, token=token)
        if not resp.get('ok'):
            continue
        latest = since
        applied = False
        for msg in resp.get('messages') or []:
            ts = float(msg.get('ts') or 0)
            if ts > latest:
                latest = ts
            if msg.get('subtype') or msg.get('bot_id') or msg.get('app_id'):
                continue  # bot/user-app messages never command the tank
            text = (msg.get('text') or '').lower()
            user = msg.get('user') or 'unknown'
            for keyword, command in _SLACK_COMMANDS:
                if _slack_re.search(rf'\b{keyword}', text):
                    out = _slack_apply_command(task_id, command, user)
                    if out.get('ok'):
                        applied = True
                        break
            if applied:
                break
        if latest:
            book['replied_ts'][cursor_key] = latest
    if book['replied_ts']:
        _slack_set_setting('slack_bridge_book', book)


async def _slack_bridge_loop():
    """Org-exclusive (parent-only) sweep: mirror card lifecycle into team
    channels and apply thread commands. Dormant without SLACK_BOT_TOKEN."""
    if _load_env().get('SLACK_BOT_TOKEN', '').strip():
        pass
    else:
        print('[slack] SLACK_BOT_TOKEN absent -- bridge dormant (operator '
              'finishes the app install, then restarts the tank)', flush=True)
        return
    probe = _slack_api('auth.test')
    if not probe.get('ok'):
        print(f'[slack] auth.test failed ({probe.get("error")}) -- bridge dormant', flush=True)
        return
    print(f'[slack] bridge live: bot {probe.get("user")} in app {probe.get("team")}', flush=True)
    while True:
        await asyncio.sleep(_SLACK_BRIDGE_INTERVAL_S)
        try:
            await asyncio.to_thread(_slack_bridge_tick)
        except Exception as exc:
            print(f'[slack] sweep error (fails open): {exc}', flush=True)


def _slack_bridge_tick():
    book = _slack_bridge_book()
    seen = book['seen_action_ts']
    placeholders = ','.join('?' for _ in _SLACK_MIRROR_ACTIONS)
    try:
        with _db() as conn:
            rows = conn.execute(
                f'SELECT ts, action, agent_id, details FROM action_log '  # nosec B608 -- placeholders are parameterized '?'
                f'WHERE action IN ({placeholders}) AND ts > ? ORDER BY ts ASC LIMIT 200',
                tuple(_SLACK_MIRROR_ACTIONS) + (seen,)).fetchall()
    except Exception as exc:
        print(f'[slack] action_log read failed (fails open): {exc}', flush=True)
        rows = []
    for ts, action, agent_id, details_json in rows:
        seen = max(seen, ts)
        tid = None
        try:
            blob = _slack_json.loads(details_json) if details_json else {}
            for key in ('taskId', 'task'):
                if isinstance(blob.get(key), str):
                    tid = blob[key]
                    break
        except Exception:
            tid = None
        if not tid:
            continue
        _slack_post_card_update(book, tid, action,
                                _SLACK_ACTION_TEXT.get(action, action), agent_id)
    book['seen_action_ts'] = seen + 0.001
    _slack_set_setting('slack_bridge_book', book)
    _slack_poll_thread_commands(book)


@app.post('/api/tasks/{task_id}/done')
@_state_writer
async def mark_task_done(task_id: str, request: Request):
    """Mark a card DONE from the operator's session or a Slack command. The
    operator's own close decisions are the tank's most authentic taste
    signal before a revenue surface exists, so a `done` rides the same
    operator-outcome ledger a cancel does (operator, 2026-12-21)."""
    authed, actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    reason = ((body.get('reason') or '') or 'operator marked done').strip()[:300]
    state = _state_begin()
    if not state:
        return JSONResponse({'error': 'state unavailable'}, status_code=503)
    task, parent_id = _find_task(state, task_id)
    if not task:
        return JSONResponse({'error': f'unknown task: {task_id}'}, status_code=404)
    if (task.get('status') or '') in _CARD_TERMINAL:
        return JSONResponse(
            {'error': f'task {task_id} is already terminal ({task.get("status")})'},
            status_code=409)
    now_ms = int(_time.time() * 1000)
    task.update(status='done', deliveryState='delivered', closedAt=now_ms,
                operatorClosedBy=actor, note=reason)
    for sweep in ('_contentInFlight', '_peerRepairPending'):
        task.pop(sweep, None)
    _append_card_event(task, 'operator_done', reason, actor)
    try:
        from sim import card_dedup_key as _dedup_key
        root = _dedup_key(task.get('title')) or (task.get('title') or '')[:80]
    except Exception:
        root = (task.get('title') or '')[:80]
    outcomes = state.setdefault('operatorOutcomes', [])
    outcomes.append({'atMs': now_ms, 'taskId': task_id,
                     'title': (task.get('title') or '')[:160],
                     'titleRoot': root, 'issueKey': task.get('issueKey') or '',
                     'teamId': task.get('teamId') or '',
                     'taskType': task.get('taskType') or 'task',
                     'room': task.get('room') or '',
                     'kind': 'done', 'reason': reason[:300]})
    if len(outcomes) > 200:
        del outcomes[:-200]
    save_state_to_db(state)
    log_action('player', 'task_card_done', {'taskId': task_id, 'reason': reason,
                                            'parentTaskId': parent_id,
                                            'source': body.get('source') or 'player'},
               authorized=True)
    return JSONResponse({'ok': True, 'taskId': task_id, 'status': 'done',
                         'parentTaskId': parent_id, 'reason': reason})
