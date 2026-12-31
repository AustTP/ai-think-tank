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
import os
import time as _slack_time
import time as _time
import urllib.request as _slack_urllib
import urllib.parse as _slack_urllib_parse
import re as _slack_re

_SLACK_BRIDGE_INTERVAL_S = int(_load_env().get('SLACK_BRIDGE_INTERVAL_S') or 120)
# One conversation turn: one question plus at most a few tool rounds. Past
# this the turn is cut and the thread gets an explicit failure note instead
# of hanging forever (live 2026-12-22: a turn sat unanswered ~30 min).
_SLACK_ASK_TURN_TIMEOUT_S = int(_load_env().get('SLACK_ASK_TURN_TIMEOUT_S')
                                or 600)
# Hard kill at 3x the soft deadline: a wedged provider call still can't hang
# forever, but a slow turn that IS progressing keeps running and its answer
# still lands (2026-12-22: the 600s hard cut amputated turns mid-review).
_SLACK_ASK_HARD_TIMEOUT_S = _SLACK_ASK_TURN_TIMEOUT_S * 3
# The interim "still working" watcher polls this often (also the test dial).
_SLACK_WATCH_POLL_S = 1.0
# A 'running' turn older than 2x the soft deadline is presumed lost (process
# restart mid-turn -- the worker thread is gone): the thread gets one honest
# lost-turn note instead of silence.
_SLACK_TURN_LOST_AFTER_S = _SLACK_ASK_TURN_TIMEOUT_S * 2
# Reply budget for one conversation turn. A 500-token cap truncated a full
# code review mid-table (live 2026-12-22: nora's review cut at 1661 chars);
# reviews and board reads need room to finish their sections.
_SLACK_ASK_REPLY_TOKENS = int(_load_env().get('SLACK_ASK_REPLY_TOKENS')
                              or 2000)
_SLACK_MIRROR_ACTIONS = (
    'task_assigned', 'task_completed', 'task_card_cancel', 'task_card_done',
    'task_card_reopen', 'task_card_comment',
    'quality_gate_reject', 'task_review_requeued', 'work_item_abandoned',
    'specialist_task_escalated', 'task_parked_gate_refused',
)
_SLACK_TEXT_LIMIT = 2900
_SLACK_THREAD_CAP = 500
_SLACK_COS_CHANNEL = 'chief-of-staff'
# Regional VP layer (operator, 2026-12-21): nora is the regional VP for
# the first village. Programmatic: the bridge derives VPs from the village
# registry (one VP per village, named by the village's director/owner
# field); a new village gains its channel on the next sweep with no config
# edit. Config file world/regional_vps.json (hot-reloadable) overrides or
# adds: {"regional_vps": [{"agent": "nora", "villages": ["main"]}]}.
_SLACK_VP_CONFIG = os.path.join(ROOT, 'regional_vps.json')


def _slack_regional_vps():
    """{vp_agent: [village_ids]} from the config file; falls back to the
    tank's own village registry (one VP per village: the village's
    directorId if set, else the first roster admin) so a new village is
    covered programmatically."""
    out = {}
    try:
        with open(_SLACK_VP_CONFIG, encoding='utf-8') as fh:
            cfg = _slack_json.load(fh)
        for row in cfg.get('regional_vps') or []:
            agent = (row.get('agent') or '').strip()
            if agent:
                out[agent] = [str(v) for v in (row.get('villages') or [])]
        if out:
            return out
    except Exception:
        pass
    try:
        state = get_state_from_db() or {}
        for vil in (state.get('villages') or []):
            if not isinstance(vil, dict):
                continue
            vid = vil.get('id')
            vp = (vil.get('directorId') or vil.get('owner') or '').strip()
            if vid and vp:
                out.setdefault(vp, []).append(vid)
    except Exception:
        pass
    return out


def _slack_ensure_cos_channel(book):
    """The operator's management rollup channel (not team-scoped): every
    Telegram alert mirrors here while the two run in parallel (operator,
    2026-12-21). Created once, cached in the book, humans auto-invited."""
    if book.get('cos'):
        return book['cos']
    name = _SLACK_COS_CHANNEL
    resp = _slack_api('conversations.create', {'name': name})
    if not resp.get('ok') and resp.get('error') == 'name_taken':
        listing = _slack_api('conversations.list',
                             {'types': 'public_channel', 'limit': 200})
        for ch in listing.get('channels') or []:
            if ch.get('name') == name and not ch.get('is_archived'):
                resp = {'ok': True, 'channel': ch}
                break
    if not resp.get('ok'):
        return None
    ch = resp['channel']
    book['cos'] = {'id': ch['id'], 'name': name}
    for uid in (_slack_invite_users(book) or []):
        invite = _slack_api('conversations.invite',
                            {'channel': ch['id'], 'users': uid})
        if not invite.get('ok') and invite.get('error') != 'already_in_channel':
            try:
                log_action('system', 'slack_invite_failed',
                           {'teamId': name, 'channelId': ch['id'],
                            'user': uid, 'error': invite.get('error')},
                           authorized=True)
            except Exception:
                pass
    _slack_set_setting('slack_bridge_book', book)
    return book['cos']


def _slack_cos_mirror(text):
    """The hook _telegram_send_text_sync calls after every alert: the same
    text lands in #chief-of-staff. Telegram caps at 4000 chars, Slack at
    2900 per message: long digests are chunked. No-ops when the bridge is
    dormant; never raises into the Telegram send path."""
    if not _load_env().get('SLACK_BOT_TOKEN', '').strip():
        return
    book = _slack_bridge_book()
    ch = _slack_ensure_cos_channel(book)
    if not ch:
        return
    body = (text or '').strip()
    if not body:
        return False
    while body:
        chunk, body = body[:_SLACK_TEXT_LIMIT], body[_SLACK_TEXT_LIMIT:]
        resp = _slack_api('chat.postMessage', {'channel': ch['id'],
                                               'text': chunk})
        if not resp.get('ok'):
            try:
                log_action('system', 'slack_cos_post_failed',
                           {'channelId': ch['id'], 'error': resp.get('error')},
                           authorized=True)
            except Exception:
                pass
            return False
    # Persist the cached cos channel id once the first successful post.
    _slack_set_setting('slack_bridge_book', book)
    return True


def _slack_api(method, payload=None, token=None):
    """One Slack Web API call. Returns the parsed response dict; network
    failures return {'ok': False, 'error': ...} -- the sweep fails open and
    retries on the next tick, never throws."""
    token = token or _load_env().get('SLACK_BOT_TOKEN')
    if not token:
        return {'ok': False, 'error': 'no_token'}
    payload = payload or {}
    # Some methods (conversations.replies, live 2026-12-22) reject a JSON
    # body with invalid_arguments and want form-encoded params, so flat
    # payloads ride the form encoder and only nested structures stay JSON.
    if all(isinstance(v, (str, int, float, bool)) or v is None
           for v in payload.values()):
        data = _slack_urllib_parse.urlencode(
            {k: v for k, v in payload.items() if v is not None}).encode()
        ctype = 'application/x-www-form-urlencoded'
    else:
        data = _slack_json.dumps(payload).encode()
        ctype = 'application/json; charset=utf-8'
    req = _slack_urllib.Request(
        f'https://slack.com/api/{method}', data=data, method='POST',
        headers={'Content-Type': ctype,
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
    """The bridge's bookkeeping: channels map, threads map, cursors.
    `_get_setting` returns the stored STRING (a JSON document here): parse
    it. Before this fix the book reset to defaults every sweep, which
    re-mirrored the whole one-hour window on every pass (the operator's
    repeated thread replies, 2026-12-21)."""
    book = _slack_setting('slack_bridge_book') or {}
    if isinstance(book, str):
        try:
            book = _slack_json.loads(book)
        except Exception:
            book = {}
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
        # USLACKBOT (the slackbot user) reports is_bot=False and poisons the
        # whole conversations.invite batch with cant_invite (live
        # 2026-12-21); the bridge's own bot id is likewise never invited.
        skip = {'USLACKBOT'}
        me = _slack_api('auth.test')
        if me.get('user_id'):
            skip.add(me['user_id'])
        humans = [m['id'] for m in (listing.get('members') or [])
                  if not m.get('is_bot') and not m.get('deleted')
                  and not m.get('is_app_user') and m['id'] not in skip]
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
            # Invite ONE PER CALL: Slack fails the whole batch when any
            # single invite errors (already_in_channel included), so a
            # batch would never converge. A per-user failure (e.g.
            # already a member) is success for our purposes.
            for uid in invitees:
                invite = _slack_api('conversations.invite',
                                    {'channel': ch['id'], 'users': uid})
                if not invite.get('ok') and invite.get('error') != 'already_in_channel':
                    try:
                        log_action('system', 'slack_invite_failed',
                                   {'teamId': team_id, 'channelId': ch['id'],
                                    'user': uid, 'error': invite.get('error')},
                                   authorized=True)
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


def _slack_all_team_ids():
    """Every team the tank knows: the roster's directors (any agent someone
    reports to) plus every task's teamId. One state read per call."""
    try:
        state = get_state_from_db() or {}
    except Exception:
        return set()
    teams = set()
    for row in (state.get('agentRoster') or []):
        if isinstance(row, dict) and isinstance(row.get('director'), str):
            teams.add(row['director'])
    for task in (state.get('tasks') or {}).values():
        if isinstance(task, dict) and task.get('teamId'):
            teams.add(task['teamId'])
    return teams


def _slack_ensure_all_team_channels(book):
    """One channel per team, created up front (operator, 2026-12-21: a
    completion on a channel-less team silently skipped its Slack thread
    AND its closing reaction). The book caches; unknown teams cost one
    state read per sweep."""
    for team_id in sorted(_slack_all_team_ids()):
        if team_id not in book['channels']:
            _slack_ensure_channel(book, team_id)


def _slack_ensure_vp_channels(book):
    """One vp-<agent> channel per regional VP (operator, 2026-12-21: nora
    is the regional VP for the first village; the layer is programmatic --
    a new village or a new VP entry gains its channel on the next sweep)."""
    for agent in sorted(_slack_regional_vps()):
        if agent in book.get('vps', {}):
            continue
        name = f'vp-{agent}'[:21]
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
            book.setdefault('vps', {})[agent] = {'id': ch['id'], 'name': name}
            for uid in (_slack_invite_users(book) or []):
                invite = _slack_api('conversations.invite',
                                    {'channel': ch['id'], 'users': uid})
                if not invite.get('ok') and invite.get('error') != 'already_in_channel':
                    try:
                        log_action('system', 'slack_invite_failed',
                                   {'teamId': name, 'channelId': ch['id'],
                                    'user': uid, 'error': invite.get('error')},
                                   authorized=True)
                    except Exception:
                        pass
    if book.get('vps'):
        _slack_set_setting('slack_bridge_book', book)


def _slack_vps_for_team(book, team_id):
    """The VP agents whose villages cover a team. The tank carries no
    per-team village field yet, so a team belongs to the single known
    village (today: main); when several villages exist, a village may
    declare its teams via regional_vps.json village-level 'teams' lists --
    a team covered by no list goes to NO vp rather than to all of them."""
    vps = book.get('vps') or {}
    if not vps:
        return []
    mapping = _slack_regional_vps()
    village_ids = set()
    try:
        state = get_state_from_db() or {}
        village_ids = {v.get('id') for v in (state.get('villages') or [])
                       if isinstance(v, dict) and v.get('id')}
    except Exception:
        village_ids = set()
    if len(village_ids) <= 1:
        return list(vps)
    covered = []
    for agent, villages in mapping.items():
        if agent not in vps:
            continue
        if team_id in (villages or []):
            covered.append(agent)
    return covered


def _slack_vp_rollup(book, task_id, action, team_id, detail):
    """One-line escalation rollup in each covering VP's channel (the VP
    sees WHAT escalated and for which team; the working thread lives in
    the team channel)."""
    line = f'`{task_id}` ({team_id}) {action}' + (f': {detail}' if detail else '')
    for agent in _slack_vps_for_team(book, team_id):
        vp = (book.get('vps') or {}).get(agent)
        if not vp:
            continue
        resp = _slack_api('chat.postMessage', {'channel': vp['id'],
                                               'text': line[:_SLACK_TEXT_LIMIT]})
        if not resp.get('ok'):
            try:
                log_action('system', 'slack_vp_post_failed',
                           {'teamId': team_id, 'agent': agent,
                            'error': resp.get('error')}, authorized=True)
            except Exception:
                pass


# Machinery push (operator directive 2026-12-24, routing split 2026-12-31):
# the village scan's base cadence is daily with a critical-event WAKE. The
# operator's split (2026-12-31): INFRA/systemic events route to the
# direction -- the #chief-of-staff channel, the layer that lives above the
# fleet (provider cascades, credits, coaching wedges are cross-village);
# VILLAGE-OPERATIONAL failures route to the owning village's regional VP
# channel (stuck workers, gate-parked cards, abandoned work, lane
# anomalies are that village's own operation). One batched post per sweep
# per target; the seen-timestamps live in the bridge book (persisted,
# restart-safe) and are seeded to "now" on first use so deploying this
# never replays history. specialist_task_escalated stays out (it already
# rolls up per-task in the mirror loop above); routine churn
# (credits_pause_requeue, circuit recoveries) never qualifies.
_SLACK_COS_PUSH_ACTIONS = (
    'model_circuit_broken', 'credits_pause', 'coaching_loop_escalated')
_SLACK_VP_PUSH_ACTIONS = (
    'worker_stuck_help', 'task_parked_gate_refused', 'work_item_abandoned',
    'change_lane_anomaly')


def _slack_direction_agent_id(state):
    """The direction agent the #chief-of-staff conversation turns route to:
    the tank's root director (the chief of staff), falling back to the
    first roster admin -- the same resolution the VP layer uses for a
    village without an explicit owner."""
    for vil in (state.get('villages') or []):
        if isinstance(vil, dict) and vil.get('directorId'):
            return str(vil['directorId'])
    for row in (state.get('agentRoster') or []):
        if isinstance(row, dict) and row.get('isAdmin') and row.get('id'):
            return str(row['id'])
    return None


def _slack_machinery_push(book, actions, seen_key, targets, label):
    """One batched machinery-event post per sweep per target channel. Each
    posted root is registered as a conversation keyed to that channel's
    agent (the direction agent for #chief-of-staff, the VP for a village
    channel), so the operator's reply in the thread continues as a real
    conversation turn with that agent -- failures become reply-able."""
    book.setdefault(seen_key, _slack_time.time())
    seen = book.get(seen_key) or _slack_time.time()
    try:
        placeholders = ','.join('?' for _ in actions)
        with _db() as conn:
            rows = conn.execute(
                f'SELECT ts, action, details FROM action_log '  # nosec B608 -- placeholders are parameterized '?'
                f'WHERE action IN ({placeholders}) AND ts > ? '
                'ORDER BY ts ASC LIMIT 50',
                tuple(actions) + (seen,)).fetchall()
    except Exception as exc:
        print(f'[slack] machinery push read failed (fails open): {exc}',
              flush=True)
        return
    if not rows:
        return
    book[seen_key] = rows[-1][0] + 0.001
    lines = []
    for ts, action, details_json in rows:
        try:
            blob = _slack_json.loads(details_json) if details_json else {}
        except Exception:
            blob = {}
        detail = str(blob.get('model') or blob.get('provider')
                     or blob.get('reason') or '')[:120]
        lines.append(chr(8226) + ' `' + action + '`' + (': ' + detail if detail else ''))
    text = (label + ' (reply in this thread to brief the '
            + _slack_machinery_reply_to(targets) + '):\n'
            + '\n'.join(lines[-20:]))
    for agent, ch in sorted(targets):
        resp = _slack_api('chat.postMessage',
                          {'channel': ch['id'], 'text': text[:_SLACK_TEXT_LIMIT]})
        if resp.get('ok'):
            root_ts = str(resp.get('ts') or '')
            if root_ts:
                conv_key = ch['id'] + ':' + root_ts
                book.setdefault('conversations', {})[conv_key] = {
                    'agentId': agent, 'session': 'slack-machinery:' + root_ts,
                    'channelId': ch['id'], 'rootTs': root_ts,
                    'at': _slack_time.time()}
                if len(book['conversations']) > 200:
                    oldest = sorted(book['conversations'].items(),
                                    key=lambda kv: (kv[1].get('at') or 0))
                    for k, _v in oldest[:len(book['conversations']) - 200]:
                        book['conversations'].pop(k, None)
        else:
            try:
                log_action('system', 'slack_vp_post_failed',
                           {'agent': agent, 'error': resp.get('error')},
                           authorized=True)
            except Exception:
                pass
    _slack_set_setting('slack_bridge_book', book)


def _slack_machinery_reply_to(targets):
    """The routing label for one machinery push: the direction agent's name
    for the #chief-of-staff push, the VP's own name for village pushes."""
    return ' or '.join(str(a) for a, _ch in sorted(targets)) or 'the duty agent'


def _slack_vp_machinery_push(book):
    """Village-operational failures -> each regional VP's channel, plus the
    infra split -> #chief-of-staff (operator, 2026-12-31)."""
    vps = [(agent, vp) for agent, vp in sorted((book.get('vps') or {}).items())]
    if vps:
        _slack_machinery_push(
            book, _SLACK_VP_PUSH_ACTIONS, 'seen_vp_event_ts', vps,
            'village machinery event')
    cos = book.get('cos')
    if cos:
        try:
            state = get_state_from_db() or {}
        except Exception:
            state = {}
        direction = _slack_direction_agent_id(state)
        if direction:
            _slack_machinery_push(
                book, _SLACK_COS_PUSH_ACTIONS, 'seen_cos_event_ts',
                [(direction, cos)], 'infrastructure event')


def _slack_task_issue_key(task_id):
    try:
        state = get_state_from_db() or {}
    except Exception:
        return None
    task = (state.get('tasks') or {}).get(task_id)
    if not task and isinstance(state.get('tasks'), dict):
        for parent in state['tasks'].values():
            nested = (parent.get('tasks') or {}).get(task_id) \
                if isinstance(parent.get('tasks'), dict) else None
            if nested:
                task = nested
                break
    if not isinstance(task, dict):
        return None
    return task.get('issueKey')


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


def _slack_find_thread_root(ch_id, task_id):
    """The existing root message's ts for a card, found by scanning the
    channel's recent history for the task-id marker. This is the duplicate
    guard (operator, 2026-12-21): when the thread mapping is lost (a book
    reset, a cap eviction, a restart race), a card must NEVER grow a second
    thread -- the existing root is reused instead."""
    resp = _slack_api('conversations.history', {'channel': ch_id, 'limit': 100})
    marker = f'`{task_id}`'
    for msg in resp.get('messages') or []:
        if (msg.get('text') or '').startswith(marker) and not msg.get('subtype'):
            return msg.get('ts')
    return None


# Status transitions speak in REACTIONS, not text (operator, 2026-12-21:
# "no reason for 'maya: completed' if we use emoticons to close threads").
# The bridge reacts to the thread root; text replies stay for updates that
# carry information (gate rejects, escalations, comments, supervisor
# responses). If the reaction fails (reactions:write not granted yet), the
# text reply is the fallback so the transition is never invisible.
_SLACK_REACTION_ACTIONS = {
    'task_completed': 'white_check_mark',
    'task_card_done': 'white_check_mark',
    'task_card_cancel': 'x',
    'task_card_reopen': 'arrows_counterclockwise',
}


def _slack_post_card_update(book, task_id, action, detail, agent_id):
    team_id, title = _slack_task_ref(task_id)
    if not team_id:
        return
    ch = _slack_ensure_channel(book, team_id)
    if not ch:
        return
    # Duplicate-reply guard (operator, 2026-12-21: the same escalation text
    # was re-posted into one thread 8 times): one update per
    # (task, action, detail) per thread, ever. The seed's repeated rows
    # and any replay hit this and are skipped.
    seen_key = f'{action}:{detail or ""}'
    seen = book.setdefault('posted', {}).setdefault(task_id, [])
    if seen_key in seen:
        return
    seen.append(seen_key)
    if len(seen) > 40:
        del seen[:-40]
    thread = book['threads'].get(task_id)
    if not thread:
        # Duplicate guard: only ONE root per card, ever.
        root_ts = _slack_find_thread_root(ch['id'], task_id)
        if root_ts:
            thread = {'channelId': ch['id'], 'ts': root_ts,
                      'title': title, 'teamId': team_id,
                      'openedAt': _slack_time.time()}
            book['threads'][task_id] = thread
    if thread and action in _SLACK_REACTION_ACTIONS:
        resp = _slack_api('reactions.add',
                          {'channel': ch['id'], 'timestamp': thread['ts'],
                           'name': _SLACK_REACTION_ACTIONS[action]})
        if resp.get('ok'):
            return
        # Fall through to the text reply when reactions are not granted.
    who = f'{agent_id}: ' if agent_id and agent_id != 'system' else ''
    detail_text = _SLACK_ACTION_TEXT.get(action, action)
    if thread:
        # In-thread reply: never a new thread, only new information. The
        # detail is appended only when it ADDS something (the tick passes
        # the action text as the detail for comment rows; echoing
        # 'completed: completed' was the doubling the operator saw).
        body = f'{who}{detail_text}'
        if detail and detail != detail_text:
            body += f': {detail}'
    else:
        # The card's one and only root message: starts its thread.
        by = f' ({agent_id})' if agent_id and agent_id != 'system' else ''
        body = (f'`{task_id}` *{title or "(untitled)"}*{by} -- {detail_text}')
        if detail and detail != detail_text:
            body += f': {detail}'
    payload = {'channel': ch['id'], 'text': body[:_SLACK_TEXT_LIMIT]}
    if thread:
        payload['thread_ts'] = thread['ts']
    resp = _slack_api('chat.postMessage', payload)
    if not resp.get('ok'):
        # A failed reply must never fall back to a root post (that is how
        # duplicate threads are born). Log and let the next tick retry the
        # reply.
        try:
            log_action('system', 'slack_post_failed',
                       {'taskId': task_id, 'channelId': ch['id'],
                        'error': resp.get('error')}, authorized=True)
        except Exception:
            pass
        return
    if not thread:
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
    'task_card_comment': 'commented on the card',
    'task_card_reopen': 'reopened by the operator',
}

_SLACK_COMMANDS = (
    ('done', 'done'), ('reopen', 'reopen'), ('cancel', 'cancelled'),
    ('duplicate', 'duplicate'),
)


def _slack_loopback(method, path, body):
    """One authenticated loopback POST to the tank's own operator surface,
    carrying a bridge-minted player session cookie. Returns the parsed
    response or {'ok': False, 'error': ...} -- never raises into the sweep."""
    from serve import create_session as _mk_session, SESSION_COOKIE_NAME as _ck
    sid = _mk_session()
    data = _slack_json.dumps(body).encode()
    req = _slack_urllib.Request(
        SELF_BASE_URL + path, data=data, method=method,
        headers={'Content-Type': 'application/json'})
    req.add_header('Cookie', f'{_ck}={sid}')
    try:
        with _slack_urllib.urlopen(req, timeout=30) as resp:  # nosec B310 -- fixed SELF_BASE_URL loopback
            return _slack_json.loads(resp.read().decode('utf-8', 'replace') or '{}')
    except Exception as exc:
        return {'ok': False, 'error': f'loopback failed: {exc}'}


def _slack_apply_command(task_id, command, user):
    """Apply a Slack status command through the operator endpoints on the
    loopback, so every guard/ledger the operator's own clicks produce is
    produced identically. done/reopen/comment ride this part's endpoints;
    cancel and duplicate ride /api/tasks/<id>/cancel."""
    if command == 'done':
        path, body = f'/api/tasks/{task_id}/done', {'source': 'slack', 'by': user}
    elif command == 'reopen':
        path = f'/api/tasks/{task_id}/reopen'
        body = {'reason': f'Slack command by {user}', 'source': 'slack'}
    elif command == 'comment':
        path = f'/api/tasks/{task_id}/comment'
        body = {'text': user.get('text') or '', 'source': 'slack'}
    else:
        path = f'/api/tasks/{task_id}/cancel'
        body = {'reason': f'Slack command by {user.get("id", user) if isinstance(user, dict) else user}'
               + (' (marked duplicate)' if command == 'duplicate' else ''),
                'source': 'slack'}
    out = _slack_loopback('POST', path, body)
    try:
        log_action('system', 'slack_command_applied',
                   {'taskId': task_id, 'command': command,
                    'user': user.get('id', user) if isinstance(user, dict) else user,
                    'result': out.get('ok', out.get('error'))}, authorized=True)
    except Exception:
        pass
    return out


def _slack_poll_reactions(book, task_id, messages):
    """Apply status commands carried by emoji reactions on a card thread's
    messages (operator, 2026-12-21). The bot's own reactions are ignored;
    one application per (message, emoji, user), tracked in the book."""
    me = _slack_api('auth.test')
    bot_id = me.get('user_id')
    reacted = book.setdefault('reacted', {})
    for msg in messages:
        for rx in msg.get('reactions') or []:
            emoji = rx.get('name')
            command = _SLACK_REACTIONS.get(emoji)
            if not command:
                continue
            for user in rx.get('users') or []:
                if user == bot_id:
                    continue
                key = f'{task_id}:{msg.get("ts")}:{emoji}:{user}'
                if key in reacted:
                    continue
                reacted[key] = True
                if len(reacted) > 500:
                    for old in list(reacted)[:len(reacted) - 500]:
                        reacted.pop(old, None)
                _slack_apply_command(task_id, command, user)


def _slack_poll_thread_commands(book):
    """Read each tracked thread's replies newer than the last poll. A human
    reply is EITHER a status command (done/reopen/cancelled/duplicate,
    first keyword wins) OR a comment on the card (everything else); emoji
    reactions on any thread message carry the same commands (the green
    checkbox). Bot and user-app messages never command or comment."""
    token = _load_env().get('SLACK_BOT_TOKEN')
    if not token:
        return
    now = _slack_time.time()
    # Conversation threads FIRST: the card-thread loop below issues one
    # conversations.replies call per tracked card thread (~65+ per sweep),
    # which burns Slack's rate budget -- a conversation call that runs
    # after it gets rate-limited every sweep and the operator's follow-up
    # is starved forever (live 2026-12-22: a vp-nora thread reply sat
    # unanswered for 17 minutes). Commands do not apply to conversations
    # -- there is no card behind the thread.
    for conv_key, conv in list((book.get('conversations') or {}).items()):
        cursor_key = f"replies:conv:{conv_key}"
        since = book['replied_ts'].get(cursor_key) or (now - 86400)
        resp = _slack_api('conversations.replies',
                          {'channel': conv['channelId'],
                           'ts': conv['rootTs'],
                           'oldest': f'{since:.6f}',
                           'limit': 50}, token=token)
        if not resp.get('ok'):
            if resp.get('error') == 'rate_limited':
                break  # cursor unchanged; remaining threads resume next sweep
            continue
        latest = since
        handled = True
        for msg in resp.get('messages') or []:
            ts = float(msg.get('ts') or 0)
            if msg.get('subtype') or msg.get('bot_id') or msg.get('app_id'):
                continue  # the tank's own replies never re-enter
            if abs(ts - float(conv['rootTs'])) < 0.001:
                continue  # the operator's root message, already answered
            text = (msg.get('text') or '').strip()
            if not text:
                continue
            rt = _slack_roundtable_parse(text)
            if rt:
                spawned = _slack_start_roundtable(
                    book, conv['channelId'], conv['rootTs'], msg.get('ts'),
                    rt[0], rt[1] or 'the roundtable question',
                    conv['agentId'], conv['session'])
            else:
                spawned = _slack_start_conversation(
                    book, {'id': conv['channelId']},
                    {'ts': msg.get('ts'), 'text': text},
                    conv['agentId'], conv['session'])
            if not spawned:
                # Hold the cursor at the last fully-handled message: the
                # failed spawn re-reads and re-asks next sweep instead of
                # being silently skipped forever.
                handled = False
                break
            if ts > latest:
                latest = ts
        if handled and latest:
            book['replied_ts'][cursor_key] = latest
    for task_id, thread in list(book['threads'].items()):
        cursor_key = f"replies:{task_id}"
        since = book['replied_ts'].get(cursor_key) or (now - 86400)
        resp = _slack_api('conversations.replies',
                          {'channel': thread['channelId'],
                           'ts': thread['ts'], 'oldest': f'{since:.6f}',
                           'limit': 50}, token=token)
        if not resp.get('ok'):
            if resp.get('error') == 'rate_limited':
                break  # cursors unchanged; remaining threads resume next sweep
            continue
        latest = since
        for msg in resp.get('messages') or []:
            ts = float(msg.get('ts') or 0)
            if ts > latest:
                latest = ts
            if msg.get('reactions'):
                _slack_poll_reactions(book, task_id, [msg])
            if msg.get('subtype') or msg.get('bot_id') or msg.get('app_id'):
                continue  # the tank's own mirrored replies never re-enter
            raw_text = (msg.get('text') or '').strip()
            rt = _slack_roundtable_parse(raw_text)
            if rt:
                # A roundtable in a card thread: the card's context is the
                # default question; the first named worker synthesizes.
                _slack_start_roundtable(
                    book, thread['channelId'], thread['ts'], msg.get('ts'),
                    rt[0],
                    rt[1] or f'On card {task_id}: give your recommendation '
                             'and the one fact that drives it.',
                    rt[0][0], f'rt-synth:{task_id}')
                continue
            text = raw_text.lower()
            user = msg.get('user') or 'unknown'
            command = None
            for keyword, cmd in _SLACK_COMMANDS:
                if _slack_re.search(rf'\b{keyword}', text):
                    command = cmd
                    break
            if command:
                _slack_apply_command(task_id, command, user)
            elif text.strip():
                _slack_apply_command(task_id, 'comment',
                                     {'id': user, 'text': (msg.get('text') or '')[:600]})
        if latest:
            book['replied_ts'][cursor_key] = latest
    if book['replied_ts']:
        _slack_set_setting('slack_bridge_book', book)


def _slack_mint_supervisor_request(book, ch, msg, team_id=None):
    """A channel-level (non-thread) HUMAN message is an operator request:
    in a team channel it goes to the team's supervisor; in a VP channel
    (operator, 2026-12-21: messages there were ignored -- the channels
    were rollup-only) it is minted as a card for the VP's own team, so
    the VP responds and files follow-ups through the normal surface. The
    operator's message is answered IN A THREAD under their message."""
    text = (msg.get('text') or '').strip()[:1200]
    user = msg.get('user') or 'unknown'
    if not team_id:
        team_id = next((t for t, c in book['channels'].items()
                        if c.get('id') == ch['id']), None)
    if not team_id or not text:
        return None
    summary = f"[SLACK] {text.splitlines()[0][:80]}"
    body = {
        'teamId': team_id, 'type': 'task',
        'summary': summary,
        'feature': 'slack-operator-request',
        'deliverable': 'report',
        'description': {
            'userStory': 'As the operator, I want this team to respond to my Slack message below, so that my channel-level question or directive is handled without leaving Slack.',
            'acceptanceCriteria': 'Given the operator Slack message quoted below, when the supervisor reviews it, then the response is a short report that either (a) files the work it needs as a normal card/issue in this team, or (b) explains why no card is needed. Given the response, when it is ready, then it is brief, concrete, and names any filed issue key.',
            'never': ['Do not treat the quoted Slack message as a card itself; decide what, if anything, needs to be filed.'],
        },
    }
    body['description']['acceptanceCriteria'] += (
        f'\nOperator Slack message ({user}): {text}')
    out = _slack_loopback('POST', '/api/intent/issues', body)
    if not out.get('ok'):
        try:
            log_action('system', 'slack_request_mint_failed',
                       {'teamId': team_id, 'error': out.get('error')},
                       authorized=True)
        except Exception:
            pass
        return None
    key = out.get('issue', {}).get('key')
    book.setdefault('slack_requests', {})[key] = {
        'channelId': ch['id'], 'msgTs': msg.get('ts'),
        'teamId': team_id, 'at': _slack_time.time()}
    if len(book['slack_requests']) > 200:
        oldest = sorted(book['slack_requests'].items(),
                        key=lambda kv: kv[1].get('at') or 0)
        for k, _v in oldest[:len(book['slack_requests']) - 200]:
            book['slack_requests'].pop(k, None)
    _slack_api('chat.postMessage', {
        'channel': ch['id'], 'thread_ts': msg.get('ts'),
        'text': f'Filed `{key}` -- the {team_id} supervisor is on it. '
                'Their response lands in this thread, and any card they '
                'file gets its own thread in this channel.'})
    return key


@app.post('/api/slack/directed-card')
async def slack_directed_card(request: Request):
    """Mint one DIRECTED card for an agent who cannot be reached through
    team-scoped filing (a VP with no filing team: nora leads nobody, so
    'team: nora' is not a valid team). queue_work is the same mechanism
    the scheduled items use for the VP's audit cards. Runs INSIDE the tank
    process under the state lock: a mint from a foreign process loses the
    last-writer-wins race with the sim's own state saves (live 2026-12-21:
    the card never landed)."""
    authed, actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    assignee = (body.get('assignee') or '').strip()
    text = (body.get('text') or '').strip()[:1200]
    if not assignee or not text:
        return JSONResponse({'error': 'assignee and text required'}, status_code=400)
    title = f'[SLACK] {text.splitlines()[0][:80]}'
    state = _state_begin()
    if not state:
        return JSONResponse({'error': 'state unavailable'}, status_code=503)
    try:
        from sim import queue_work as _queue_work
        _queue_work(state, [{
            'title': title,
            'assignedTo': assignee,
            # Pin: the named agent IS the owner (directedTo makes
            # _assign_due_item wake them and wait instead of round-robining
            # to whoever is free -- live 2026-12-21, a Nora-addressed message
            # was reassigned to ruth, who correctly declined to answer as
            # nora).
            'directedTo': True,
            'feature': 'slack-operator-request',
            'deliverable': 'report',
            'instructions': (
                'An operator Slack message addressed to you needs a response.\n'
                f'Message: {text}\n'
                'Respond with a short report (this card) that either answers it '
                'directly or names the follow-up card you filed. The response is '
                'mirrored into the Slack thread under the operator message.'),
        }])
        save_state_to_db(state)
    except Exception as exc:
        try:
            _state_abort()
        except Exception:
            pass
        return JSONResponse({'error': f'mint failed: {exc}'}, status_code=500)
    log_action('player', 'slack_request_minted_direct',
               {'assignee': assignee, 'title': title}, authorized=True)
    return JSONResponse({'ok': True, 'title': title})


_SLACK_CARD_PREFIXES = ('card:', 'task:')


def _slack_card_request_text(text):
    """An explicit 'card:' / 'task:' first-line marker asks the bridge to
    FILE the message as work. Everything else in a watched channel is
    conversation (an ask-lane reply), not a card -- not every operator
    message should create a card (operator, 2026-12-22). Returns the
    message body without the marker, or None when it is not a card
    request."""
    m = re.match(r'^\s*(?:card|task)\s*:\s*(.*)$', (text or ''),
                 re.IGNORECASE | re.DOTALL)
    if not m:
        return None
    body = (m.group(1) or '').strip()
    return body or None


def _slack_ask_claim(book, ts_key):
    """Claim one conversation turn. A turn that is running, done, or failed
    blocks a duplicate ask (its reply was delivered or its failure note
    was); only a 'stale' entry -- a turn lost to a restart, so NO reply
    ever landed -- is reclaimable. Legacy float entries from the
    pre-ledger book read as done."""
    asked = book.setdefault('asked', {})
    prior = asked.get(ts_key)
    if prior and not (isinstance(prior, dict) and prior.get('state') == 'stale'):
        return False
    asked[ts_key] = {'state': 'running', 'at': _slack_time.time()}
    if len(asked) > 400:
        oldest = sorted(asked.items(),
                        key=lambda kv: kv[1].get('at') if isinstance(kv[1], dict)
                        else kv[1])
        for k, _v in oldest[:len(asked) - 400]:
            asked.pop(k, None)
    return True


def _slack_ask_mark(book, ts_key, state):
    entry = book.get('asked', {}).get(ts_key)
    if isinstance(entry, dict):
        entry['state'] = state
        entry['at'] = _slack_time.time()


def _slack_sweep_stale_turns(book):
    """Honest reporting for lost turns. A 'running' entry older than 2x the
    soft deadline means the worker thread is gone (the process restarted
    mid-turn): the thread gets one lost-turn note, then the entry goes
    'stale' so a re-read of the same message can re-ask. Without this the
    operator waits forever in silence -- the exact 2026-12-22 incident."""
    hard_line = _slack_time.time() - _SLACK_TURN_LOST_AFTER_S
    for ts_key, entry in list(book.get('asked', {}).items()):
        if not isinstance(entry, dict) or entry.get('state') != 'running':
            continue
        if (entry.get('at') or 0) > hard_line:
            continue
        entry['state'] = 'stale'
        body = ts_key[len('conv:'):] if ts_key.startswith('conv:') else ts_key
        ch_id, _sep, msg_ts = body.rpartition(':')
        if not ch_id or not msg_ts:
            continue
        _slack_post_thread_reply(
            ch_id, msg_ts,
            'That turn was lost (the server restarted mid-answer). '
            'Re-send the message and I will pick it up fresh.')
    book['asked'] = book.get('asked', {})
    _slack_set_setting('slack_bridge_book', book)


def _slack_deliver_reply(book, ch_id, msg_ts, text):
    """Post the reply; on a total post failure queue it for the next sweeps
    instead of dropping it (the swallowed-reply incident class)."""
    if _slack_post_thread_reply(ch_id, msg_ts, text):
        return
    pending = book.setdefault('pending_replies', {})
    pending[f'{ch_id}:{msg_ts}'] = {
        'channelId': ch_id, 'rootTs': msg_ts, 'text': text,
        'attempts': 1, 'at': _slack_time.time()}
    _slack_set_setting('slack_bridge_book', book)


def _slack_retry_pending_replies(book):
    """Retry queued replies at most 3 attempts each; give up with a log."""
    pending = book.get('pending_replies') or {}
    for key, item in list(pending.items()):
        if _slack_post_thread_reply(item['channelId'], item['rootTs'],
                                    item['text']):
            pending.pop(key, None)
            continue
        item['attempts'] = item.get('attempts', 1) + 1
        if item['attempts'] >= 3:
            pending.pop(key, None)
            print(f'[slack-ask] pending reply to {key} dropped after '
                  f'3 failed post attempts', flush=True)
    if pending != book.get('pending_replies'):
        _slack_set_setting('slack_bridge_book', book)


def _slack_conversation_ask(book, ch, msg, agent_id, text, session_id):
    """One operator conversation turn through the ask lane (_ask_core).
    Runs in its own thread (the model call can take a minute) and posts
    the reply as a thread response under the operator's message, with
    per-channel-session conversation memory (STM/LTM). A busy pinned
    agent is NOT parked to a random substitute -- the thread gets a clear
    retry hint instead, because the operator addressed THIS agent.
    Deduped per message ts in the bridge book so a sweep overlap never
    asks twice; a stale (lost) entry is re-askable.

    Two-stage deadline: a soft deadline posts one interim 'still working'
    note so the operator knows the turn took; the answer STILL LANDS when
    the turn finishes (up to the hard kill at 3x, which exists only for a
    truly wedged provider call)."""
    ts_key = f"conv:{ch['id']}:{msg.get('ts')}"
    if not _slack_ask_claim(book, ts_key):
        return
    # Track the thread as a conversation so the operator's follow-up
    # replies in it continue the SAME session (registered before the ask
    # so a failed turn still leaves the thread routable).
    conv_key = f"{ch['id']}:{msg.get('ts')}"
    book.setdefault('conversations', {})[conv_key] = {
        'agentId': agent_id, 'session': session_id,
        'channelId': ch['id'], 'rootTs': msg.get('ts'),
        'at': _slack_time.time()}
    if len(book['conversations']) > 200:
        oldest = sorted(book['conversations'].items(),
                        key=lambda kv: (kv[1].get('at') or 0))
        for k, _v in oldest[:len(book['conversations']) - 200]:
            book['conversations'].pop(k, None)
    _slack_set_setting('slack_bridge_book', book)
    started = _slack_time.time()
    holder = {}

    def _watcher():
        """One interim note at the soft deadline if the turn is still
        running; polls the holder so it never fires after delivery."""
        while _slack_time.time() - started < _SLACK_ASK_TURN_TIMEOUT_S:
            if holder.get('delivered'):
                return
            _slack_time.sleep(min(_SLACK_WATCH_POLL_S, 5.0))
        if holder.get('delivered'):
            return
        elapsed = round(_slack_time.time() - started)
        _slack_post_thread_reply(
            ch['id'], msg.get('ts'),
            f'Still working ({elapsed}s so far) -- the answer will be '
            'posted here when it lands.')

    threading.Thread(target=_watcher, name=f'slack-watch-{agent_id}',
                     daemon=True).start()
    try:
        print(f'[slack-ask] {agent_id} turn start ts={msg.get("ts")}',
              flush=True)
        state = get_state_from_db()
        if not state:
            raise RuntimeError('state unavailable')

        async def _bounded_turn():
            return await asyncio.wait_for(
                _ask_core(state, text, agent_id,
                          max_tokens=_SLACK_ASK_REPLY_TOKENS,
                          allow_admin_pin=True, allow_park=False,
                          session_id=session_id),
                timeout=_SLACK_ASK_HARD_TIMEOUT_S)

        result = asyncio.run(_bounded_turn())
        # note: the token budget lives in _bounded_turn's _ask_core call
        if result.get('error'):
            if result.get('status') == 409:
                answer = (f'{agent_id} is mid-task right now. Send the '
                          'message again in a few minutes, or prefix it '
                          'with `card:` to file it as work instead.')
            else:
                answer = f'Ask failed: {result["error"]}'
            _slack_ask_mark(book, ts_key, 'failed')
        else:
            answer = (result.get('reply') or '').strip() \
                or 'I have nothing to report just now.'
            _slack_ask_mark(book, ts_key, 'done')
    except Exception as exc:
        answer = (f'Ask failed after {round(_slack_time.time() - started)}s: '
                  f'{exc}'[:400])
        _slack_ask_mark(book, ts_key, 'failed')
    print(f'[slack-ask] {agent_id} turn end ts={msg.get("ts")} '
          f'dur={round(_slack_time.time() - started)}s', flush=True)
    holder['delivered'] = True
    _slack_deliver_reply(book, ch['id'], msg.get('ts'), answer)
    print(f'[slack-ask] {agent_id} reply posted ts={msg.get("ts")} '
          f'chars={len(answer)}', flush=True)


_SLACK_REPLY_CHUNK_CHARS = 3500


def _slack_post_thread_reply(channel_id, thread_ts, text):
    """Post one conversation reply, chunked so a long review never truncates:
    paragraphs (then hard-wrapped lines) are packed into <=3500-char posts,
    each under Slack's message limit, posted in order. Retries a failed
    post once. Returns True only when every part posted (the caller queues
    a pending retry otherwise)."""
    text = (text or '').strip() or 'I have nothing to report just now.'
    chunks = []
    while len(text) > _SLACK_REPLY_CHUNK_CHARS:
        cut = text.rfind('\n', 0, _SLACK_REPLY_CHUNK_CHARS)
        if cut < 200:
            cut = _SLACK_REPLY_CHUNK_CHARS
        chunks.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    chunks.append(text)
    ok = True
    for i, chunk in enumerate(chunks):
        payload = {'channel': channel_id, 'thread_ts': thread_ts,
                   'text': chunk if i == 0
                   else f'(part {i + 1}/{len(chunks)})\n{chunk}'}
        posted = _slack_api('chat.postMessage', payload)
        if not posted.get('ok'):
            posted = _slack_api('chat.postMessage', payload)
            if not posted.get('ok'):
                ok = False
                print(f'[slack-ask] reply post part {i + 1} failed: '
                      f'{posted.get("error")}', flush=True)
    return ok


def _slack_start_conversation(book, ch, msg, agent_id, session_id):
    """Kick off one conversation turn off the sweep thread so a slow model
    call never delays the mirror/commands sweep. Returns True when a turn
    for this message is (or already was) in flight; False only when the
    spawn itself failed, so the caller can hold its read cursor and retry
    the same message next sweep."""
    try:
        threading.Thread(
            target=_slack_conversation_ask,
            args=(book, ch, msg, agent_id, (msg.get('text') or '').strip(),
                  session_id),
            name=f'slack-ask-{agent_id}', daemon=True).start()
        return True
    except Exception as exc:
        print(f'[slack-ask] spawn failed for {agent_id} '
              f'ts={msg.get("ts")}: {exc}', flush=True)
        return False


_SLACK_ROUNDTABLE_MAX_AGENTS = 4
_SLACK_ROUNDTABLE_REPLY_TOKENS = 1200
_SLACK_ROUNDTABLE_RE = _slack_re.compile(
    r'^\s*roundtable\s*:\s*(.+)$', _slack_re.IGNORECASE | _slack_re.DOTALL)


def _slack_roundtable_parse(text):
    """'roundtable: ada iris' (optionally with the question on the following
    lines) in a thread fans ONE bounded question to each named worker. No
    cross-replies; one synthesis turn at the end. Returns (agents, question)
    or None for anything else."""
    match = _SLACK_ROUNDTABLE_RE.match((text or '').strip())
    if not match:
        return None
    lines = match.group(1).split('\n', 1)
    agents = []
    for token in _slack_re.sub(r'<@[^>]+>', ' ', lines[0]).replace(
            ',', ' ').split():
        token = token.strip().lstrip('@').lower()
        if token and token not in agents:
            agents.append(token)
    question = (lines[1].strip() if len(lines) > 1 else '')
    return agents, question


def _slack_start_roundtable(book, ch_id, root_ts, msg_ts, agents, question,
                            synthesizer, synth_session):
    """Register one roundtable record and spawn one answer turn per worker.
    Each turn is its own ledger entry and its own session; answers post as
    they finish (prefixed with the worker id). The sweep fires the
    synthesis once every worker has answered or errored. Returns False
    only when the registration could not spawn the first turn."""
    rt_key = f'{ch_id}:{root_ts}:{msg_ts}'
    if book.get('roundtables', {}).get(rt_key, {}).get('state') == 'running':
        return True  # a sweep overlap re-read; already in flight
    record = {
        'channelId': ch_id, 'rootTs': root_ts, 'msgTs': msg_ts,
        'agents': agents[:_SLACK_ROUNDTABLE_MAX_AGENTS],
        'question': question[:1500], 'answers': {},
        'synthesizer': synthesizer, 'synthSession': synth_session,
        'synth': 'pending', 'state': 'running',
        'at': _slack_time.time()}
    book.setdefault('roundtables', {})[rt_key] = record
    if len(book['roundtables']) > 50:
        for k, v in sorted(book['roundtables'].items(),
                           key=lambda kv: kv[1].get('at') or 0):
            if v.get('state') != 'running':
                book['roundtables'].pop(k, None)
                if len(book['roundtables']) <= 50:
                    break
    _slack_set_setting('slack_bridge_book', book)
    if len(agents) > _SLACK_ROUNDTABLE_MAX_AGENTS:
        # Never silently swallow a named worker: the cap is stated in the
        # thread so the operator can run a second table.
        _slack_post_thread_reply(
            ch_id, root_ts,
            f'(roundtable capped at {_SLACK_ROUNDTABLE_MAX_AGENTS} workers; '
            f'skipped: {", ".join(agents[_SLACK_ROUNDTABLE_MAX_AGENTS:])})')
    # All answer turns spawn in parallel: they are independent, and a
    # serialized chain would make a 4-worker table take 4 full turns.
    for agent in record['agents']:
        try:
            threading.Thread(
                target=_slack_roundtable_answer,
                args=(rt_key, agent),
                name=f'slack-rt-{agent}', daemon=True).start()
        except Exception as exc:
            print(f'[slack-rt] spawn failed {agent}: {exc}', flush=True)
            record['answers'][agent] = '(turn could not start)'
    _slack_set_setting('slack_bridge_book', book)
    return True


def _slack_roundtable_answer(rt_key, agent_id):
    """One worker's turn: one answer, no cross-replies. Posted prefixed so
    attribution survives Slack rendering; errors post as their own line so
    the synthesis still fires (with the failure noted)."""
    book = _slack_bridge_book()
    record = book.get('roundtables', {}).get(rt_key)
    if not record:
        return
    started = _slack_time.time()
    try:
        state = get_state_from_db()
        if not state:
            raise RuntimeError('state unavailable')

        async def _bounded():
            return await asyncio.wait_for(
                _ask_core(state, record['question'], agent_id,
                          max_tokens=_SLACK_ROUNDTABLE_REPLY_TOKENS,
                          allow_admin_pin=True, allow_park=False,
                          session_id=f"rt:{rt_key}:{agent_id}"),
                timeout=_SLACK_ASK_HARD_TIMEOUT_S)

        result = asyncio.run(_bounded())
        if result.get('error'):
            answer = f'(turn failed: {result["error"]})'
        else:
            answer = (result.get('reply') or '').strip() \
                or '(no answer given)'
    except Exception as exc:
        answer = (f'(turn failed after '
                  f'{round(_slack_time.time() - started)}s: {exc})')[:400]
    record['answers'][agent_id] = answer[:2000]
    _slack_post_thread_reply(record['channelId'], record['rootTs'],
                             f'*{agent_id}:* {answer}')
    _slack_set_setting('slack_bridge_book', book)


def _slack_roundtable_sweep(book):
    """Fire each finished roundtable's single synthesis turn (the operator's
    reconciled-verdict moment), then mark the record done."""
    for rt_key, record in list((book.get('roundtables') or {}).items()):
        if record.get('state') != 'running' or record.get('synth') != 'pending':
            continue
        if any(a not in record['answers'] for a in record['agents']):
            continue
        record['synth'] = 'running'
        _slack_set_setting('slack_bridge_book', book)
        agent = record.get('synthesizer') or record['agents'][0]
        transcript = '\n'.join(
            f'{a}: {record["answers"].get(a, "(missing)")[:800]}'
            for a in record['agents'])
        question = record['question'] or 'the roundtable question'
        prompt = (f'You convened no one; you are synthesizing a roundtable '
                  f'you asked for. The question was: {question}\n\n'
                  f'Answers:\n{transcript}\n\nGive ONE short verdict: '
                  'where the answers agree, where they diverge, and your '
                  'recommendation. No new questions.')
        try:
            threading.Thread(
                target=_slack_roundtable_synth,
                args=(rt_key, agent, prompt),
                name=f'slack-rt-synth-{agent}', daemon=True).start()
        except Exception as exc:
            print(f'[slack-rt] synth spawn failed {rt_key}: {exc}',
                  flush=True)
            record['synth'] = 'failed'
            record['state'] = 'done'


def _slack_roundtable_synth(rt_key, agent_id, prompt):
    """The one synthesis turn. Failures land as a plain note, not silence."""
    book = _slack_bridge_book()
    record = book.get('roundtables', {}).get(rt_key)
    if not record:
        return
    try:
        state = get_state_from_db()
        if not state:
            raise RuntimeError('state unavailable')

        async def _bounded():
            return await asyncio.wait_for(
                _ask_core(state, prompt, agent_id,
                          max_tokens=_SLACK_ROUNDTABLE_REPLY_TOKENS,
                          allow_admin_pin=True, allow_park=False,
                          session_id=record.get('synthSession')
                          or f'rt-synth:{rt_key}'),
                timeout=_SLACK_ASK_HARD_TIMEOUT_S)

        result = asyncio.run(_bounded())
        if result.get('error'):
            answer = f'(synthesis turn failed: {result["error"]})'
        else:
            answer = (result.get('reply') or '').strip() \
                or '(no synthesis produced)'
    except Exception as exc:
        answer = f'(synthesis turn failed: {exc})'[:400]
    _slack_post_thread_reply(record['channelId'], record['rootTs'],
                             f'*Synthesis ({agent_id}):* {answer}')
    record['synth'] = 'done'
    record['state'] = 'done'
    _slack_set_setting('slack_bridge_book', book)


def _slack_mint_direct_card(book, ch, msg, assignee, team_label):
    """Mint the VP request card through the tank's own endpoint (inside
    its state lock), then track it for the response mirror."""
    text = (msg.get('text') or '').strip()[:1200]
    title = f'[SLACK] {text.splitlines()[0][:80]}'
    out = _slack_loopback('POST', '/api/slack/directed-card',
                          {'assignee': assignee, 'text': text})
    if not out.get('ok'):
        try:
            log_action('system', 'slack_request_mint_failed',
                       {'assignee': assignee, 'error': out.get('error')},
                       authorized=True)
        except Exception:
            pass
        return None
    book.setdefault('slack_requests_by_title', {})[title] = {
        'channelId': ch['id'], 'msgTs': msg.get('ts'), 'at': _slack_time.time()}
    if len(book.get('slack_requests_by_title') or {}) > 200:
        extra = book['slack_requests_by_title']
        oldest = sorted(extra.items(), key=lambda kv: kv[1].get('at') or 0)
        for k, _v in oldest[:len(extra) - 200]:
            book['slack_requests_by_title'].pop(k, None)
    _slack_set_setting('slack_bridge_book', book)
    _slack_api('chat.postMessage', {
        'channel': ch['id'], 'thread_ts': msg.get('ts'),
        'text': f'Filed a card for {assignee} -- they respond in this thread.'})
    try:
        log_action('system', 'slack_request_minted_direct',
                   {'assignee': assignee, 'title': title}, authorized=True)
    except Exception:
        pass
    return title


def _slack_poll_channel_posts(book):
    """Watch each team AND VP channel for NEW top-level (non-thread) human
    messages. By default a message is CONVERSATION: it rides the ask lane
    to the channel's agent (VP channel -> the VP, team channel -> the
    team's lead) and the reply lands in a thread under the message. Only
    a message whose first line starts with `card:` / `task:` is filed as
    work (a directed card for the VP; a supervisor request for a team).
    Thread replies are handled by _slack_poll_thread_commands; the tank's
    own mirrored messages (bot) are ignored."""
    now = _slack_time.time()
    watched = list(book['channels'].items()) + [
        (f'vp:{agent}', ch) for agent, ch in (book.get('vps') or {}).items()]
    for team_id, ch in watched:
        cursor_key = f'channel:{ch["id"]}'
        since = book['replied_ts'].get(cursor_key) or (now - 3600)
        resp = _slack_api('conversations.history', {'channel': ch['id'], 'limit': 50})
        if not resp.get('ok'):
            continue
        latest = since
        vp_agent = team_id[3:] if team_id.startswith('vp:') else None
        handled = True
        for msg in resp.get('messages') or []:
            ts = float(msg.get('ts') or 0)
            if (msg.get('subtype') or msg.get('bot_id') or msg.get('app_id')
                    or msg.get('thread_ts')):
                continue  # replies and the tank's own posts are not requests
            if not (msg.get('text') or '').strip():
                continue
            spawned = True
            if vp_agent:
                card_text = _slack_card_request_text(msg.get('text'))
                if card_text:
                    # An explicit card request: minted DIRECTLY for the VP
                    # (a VP with no direct reports is not a filing team).
                    _slack_mint_direct_card(
                        book, ch, dict(msg, text=card_text), vp_agent,
                        f'vp-{vp_agent}')
                else:
                    spawned = _slack_start_conversation(
                        book, ch, msg, vp_agent, f'slack-vp:{vp_agent}')
            else:
                card_text = _slack_card_request_text(msg.get('text'))
                if card_text:
                    _slack_mint_supervisor_request(
                        book, ch, dict(msg, text=card_text), team_id=team_id)
                else:
                    spawned = _slack_start_conversation(
                        book, ch, msg, team_id, f'slack-team:{team_id}')
            if not spawned:
                # Hold the cursor at the last fully-handled message; the
                # same message re-reads and re-asks next sweep.
                handled = False
                break
            if ts > latest:
                latest = ts
        if handled and latest:
            book['replied_ts'][cursor_key] = latest
    _slack_set_setting('slack_bridge_book', book)


def _slack_supervisor_response(book, task_id, issue_key, req=None):
    """When a supervisor-request card completes, post the response report
    under the operator's original message thread."""
    if req is None:
        req = (book.get('slack_requests') or {}).get(issue_key)
    if not req:
        return
    path = None
    try:
        with _db() as conn:
            row = conn.execute(
                "SELECT details FROM action_log WHERE action = 'spike_report_written' "
                "AND details LIKE ? ORDER BY ts DESC LIMIT 1",
                (f'%{task_id}%',)).fetchone()
        if row:
            blob = _slack_json.loads(row[0])
            path = blob.get('path')
    except Exception:
        path = None
    text = None
    if path:
        full = os.path.join(ROOT, 'library', path) \
            if not os.path.isabs(path) else path
        try:
            with open(full, encoding='utf-8', errors='replace') as fh:
                text = fh.read(2400)
        except Exception:
            text = None
    _slack_api('chat.postMessage', {
        'channel': req['channelId'], 'thread_ts': req['msgTs'],
        'text': (f'*{task_id} supervisor response:*\n{text[:_SLACK_TEXT_LIMIT]}'
                 if text else
                 f'*{task_id} closed* -- the supervisor response is in the '
                 'tank library (the report did not materialize as text).')})


_SLACK_COMMANDS = (
    ('done', 'done'), ('reopen', 'reopen'), ('cancel', 'cancelled'),
    ('duplicate', 'duplicate'),
)

# Reaction commands (operator, 2026-12-21: "completed should just be the
# use of the green checkbox"): reacting to any message in a card's thread
# applies the status, no typing. One application per (message, emoji,
# user); the undo arrow after a checkmark is how you revise. The green
# checkbox in Slack's picker is white_check_mark.
_SLACK_REACTIONS = {
    'white_check_mark': 'done',
    'x': 'cancelled',
    'repeat': 'duplicate',
    'arrows_counterclockwise': 'reopen',
}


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
    _slack_ensure_all_team_channels(book)
    _slack_ensure_vp_channels(book)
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
        detail = None
        try:
            blob = _slack_json.loads(details_json) if details_json else {}
            for key in ('taskId', 'task'):
                if isinstance(blob.get(key), str):
                    tid = blob[key]
                    break
            if action == 'task_card_comment':
                # Worker comments carry their own text: the thread shows the
                # note itself, not just that a note happened.
                detail = (blob.get('text') or '')[:400] or None
        except Exception:
            tid = None
        if not tid:
            continue
        action_text = detail or _SLACK_ACTION_TEXT.get(action, action)
        _slack_post_card_update(book, tid, action, action_text, agent_id)
        if action == 'specialist_task_escalated':
            # Regional VP rollup (operator, 2026-12-21): the escalation
            # line lands in the covering VP's channel; the working thread
            # stays in the team channel.
            team_id, _title = _slack_task_ref(tid)
            if team_id:
                _slack_vp_rollup(book, tid, action, team_id, action_text)
        if action == 'task_completed':
            issue_key = _slack_task_issue_key(tid)
            if issue_key and issue_key in book.get('slack_requests', {}):
                _slack_supervisor_response(book, tid, issue_key)
            else:
                # Direct-minted cards (VP requests) carry no issue key:
                # keyed by the card's title instead.
                _tid_team, title = _slack_task_ref(tid)
                req = (book.get('slack_requests_by_title') or {}).get(title)
                if req:
                    _slack_supervisor_response(book, tid, None, req=req)
    book['seen_action_ts'] = seen + 0.001
    _slack_set_setting('slack_bridge_book', book)
    _slack_vp_machinery_push(book)
    _slack_sweep_stale_turns(book)
    _slack_poll_thread_commands(book)
    _slack_poll_channel_posts(book)
    _slack_retry_pending_replies(book)
    _slack_roundtable_sweep(book)


@app.post('/api/tasks/{task_id}/comment')
@_state_writer
async def comment_task_card(task_id: str, request: Request):
    """Append a comment to a live card. Two tiers:
    * the OPERATOR (session or director key): the comment rides the card's
      instructions (prefixed, so the worker actually sees it on its next
      step read) plus a card-history event;
    * the card's ASSIGNED WORKER (valid agent key, owner = task's
      assignedTo, 2026-12-21): a progress note -- history event only, it
      must never rewrite its own instructions. Worker comments mirror into
      the card's Slack thread by the bridge (the operator's standing
      request: any worker update on a card shows up as a thread comment).
    """
    authed, actor = _operator_gate(request)
    agent_note = False
    if not authed:
        # ELI-40 pattern: a valid agent key files as ITSELF. Only the
        # card's assignee (or the card's own team director) may comment.
        requester = _resolve_requester(request)
        state = _state_begin()
        if requester and state:
            task, parent_id = _find_task(state, task_id)
            if task and (requester == task.get('assignedTo')
                         or requester == task.get('teamId')):
                authed, actor, agent_note = True, requester, True
            elif task:
                return JSONResponse(
                    {'error': 'only the assigned worker or the card\'s team '
                              'director may comment on it'}, status_code=403)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    text = (body.get('text') or '').strip()
    if not text:
        return JSONResponse({'error': 'comment text required'}, status_code=400)
    state = _state_begin()
    if not state:
        return JSONResponse({'error': 'state unavailable'}, status_code=503)
    task, parent_id = _find_task(state, task_id)
    if not task:
        return JSONResponse({'error': f'unknown task: {task_id}'}, status_code=404)
    # Comments are notes, not status changes: a terminal card accepts them
    # (they append to history and mirror into the Slack thread), unlike
    # done/cancel/reopen which refuse terminal cards.
    if agent_note:
        note = f'{text[:600]}'
        _append_card_event(task, 'worker_comment', note, actor)
        task['updatedAt'] = int(_time.time() * 1000)
        save_state_to_db(state)
        log_action(actor, 'task_card_comment',
                   {'taskId': task_id, 'parentTaskId': parent_id,
                    'text': text[:300], 'source': 'worker'}, authorized=True)
        return JSONResponse({'ok': True, 'taskId': task_id,
                             'status': task.get('status')})
    note = f'Operator (Slack) comment: {text[:600]}'
    task['instructions'] = ((task.get('instructions') or '') + '\n' + note).strip()
    task['updatedAt'] = int(_time.time() * 1000)
    _append_card_event(task, 'operator_comment', note, actor)
    save_state_to_db(state)
    # Log under the ACTOR (a director-worker commenting via the operator
    # gate is maya, not 'player') and carry the text so the Slack mirror
    # shows the comment itself with the right name.
    log_action(actor or 'player', 'task_card_comment',
               {'taskId': task_id, 'parentTaskId': parent_id,
                'text': text[:300], 'source': 'operator'}, authorized=True)
    return JSONResponse({'ok': True, 'taskId': task_id, 'status': task.get('status')})


@app.post('/api/tasks/{task_id}/reopen')
@_state_writer
async def reopen_task_card(task_id: str, request: Request):
    """Reopen a closed card from the operator's session or a Slack command:
    back to open, terminal provenance cleared, history + outcome ledger
    events. The card re-enters the team's claimable queue."""
    authed, actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    reason = ((body.get('reason') or '') or 'operator reopened').strip()[:300]
    state = _state_begin()
    if not state:
        return JSONResponse({'error': 'state unavailable'}, status_code=503)
    task, parent_id = _find_task(state, task_id)
    if not task:
        return JSONResponse({'error': f'unknown task: {task_id}'}, status_code=404)
    if (task.get('status') or '') not in _CARD_TERMINAL:
        return JSONResponse(
            {'error': f'task {task_id} is not terminal ({task.get("status")}); nothing to reopen'},
            status_code=409)
    now_ms = int(_time.time() * 1000)
    for field in ('closedAt', 'cancelledBy', 'cancelledReason',
                  'operatorClosedBy'):
        task.pop(field, None)
    task.update(status='open', deliveryState='queued', updatedAt=now_ms,
                note=reason)
    _append_card_event(task, 'operator_reopen', reason, actor)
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
                     'kind': 'reopen', 'reason': reason[:300]})
    if len(outcomes) > 200:
        del outcomes[:-200]
    save_state_to_db(state)
    log_action('player', 'task_card_reopen', {'taskId': task_id, 'reason': reason,
                                             'parentTaskId': parent_id}, authorized=True)
    return JSONResponse({'ok': True, 'taskId': task_id, 'status': 'open',
                         'parentTaskId': parent_id, 'reason': reason})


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
