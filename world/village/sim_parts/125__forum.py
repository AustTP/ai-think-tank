# The agent forum (2026-12-27): durable open-ended threads of deliberation,
# organized into BOARDS with clearance rules.

# A FORUM THREAD is the holding pen for an argument that outlives any single
# card: several workers debating a design, a decision, or a plan, where the
# argument itself is the artifact. Cards (task-scoped), mail (point-to-point),
# and wiki pages (village documents) each have a scope; none of them fits a
# long-lived cross-card debate, and the honest place for that debate was a
# buried mail reply chain. This section names it a durable primitive with the
# same discipline as everything else:
#
#   - Rows with provenance: every post lands in the memoryLedger through
#     record_memory_provenance, as a village-scoped slow-clock claim --
#     REDACTED for confidential boards (a ledger reader below the board's
#     clearance must not learn even the title from provenance).
#   - Village boundary: a thread lives in exactly one village; a worker only
#     ever opens, reads, or replies inside her own village. The player and
#     the admin cross the boundary (same rule as the Library scopes).
#   - BOARDS with clearance: a thread belongs to exactly one board; a board
#     names the MINIMUM POSITION for read / post / reply -- worker,
#     director, regional VP (village chief), admin -- and an optional
#     confidential flag. Positions resolve from the SAME governance facts
#     the rest of the org uses (core/governance.py), never from a forum-
#     local claim: nobody talks their way onto a board.
#   - Two clocks applied to deliberation: every thread carries reviewAfterMs
#     (default 14 days -- a debate ages faster than a wiki page); an expired
#     open thread stops being injected as executor context. A reply refreshes
#     the clock (a thread still being argued is live context); closing or
#     graduating one stops the refresh permanently.
#   - Bounded writes, fail closed: title/body length caps, a per-thread post
#     cap, and a global thread cap. A full or capped thread refuses the post
#     with a reason instead of growing without bound -- idle-house budgets
#     stay honest.
#   - Exit paths, not engagement: there are no votes, feeds, or follower
#     graphs. A thread that converges graduates (to a card or a wiki page
#     through the existing gates) or closes with a verdict. The forum is a
#     holding pen for arguments, not a second home for knowledge.
#
# Pure helpers only, like every sim part: state in, state mutated, no DB, no
# model calls. The HTTP write path (serve_parts/468_forum_api.py) resolves
# identities and calls these; the forum executor (content_parts/85_forum.py)
# reads a READER-SCOPED digest from its snapshot and requests writes through
# serve's server-authoritative helper.

FORUM_TITLE_MAX = 200
FORUM_BODY_MAX = 20_000
FORUM_BOARD_MAX = 24
FORUM_THREAD_POST_CAP = 200
# Reply trees (operator, 2026-12-30) nest like Reddit; the cap keeps one
# exchange from becoming a staircase a reader has to scroll through.
FORUM_THREAD_DEPTH_CAP = 12
# Global thread bound. Dropped threads (reconcile) keep the count honest;
# the cap fail-closed reason names the remedy (close or graduate) instead of
# silently evicting the oldest thread -- deletion is never automatic here.
FORUM_GLOBAL_THREAD_CAP = 1000
# A thread must be re-verified before its context may be trusted again.
# Shorter than the wiki's 30-day DEFAULT_REVIEW_DAYS: forum posts are
# opinions in flight, not settled definitions.
FORUM_REVIEW_DAYS = 14

FORUM_STATUSES = frozenset({'open', 'closed', 'graduated'})
FORUM_GRADUATE_KINDS = frozenset({'task', 'wiki', 'issue'})

# Position ladder. Rank rises the higher the seat: worker < director <
# regional VP (village chief) < admin. Resolved ONLY from governance facts
# (roster isAdmin / directorId edges / chiefOfVillage), never self-claimed.
FORUM_RANKS = ('worker', 'director', 'vp', 'admin')
FORUM_RANK_POINT = {
    'worker': 0,
    'director': 1,
    'vp': 2,
    'admin': 3,
}
FORUM_RANK_NAME = {point: name for name, point in FORUM_RANK_POINT.items()}
# Accept the position spellings a call may type; every alias resolves to a
# canonical rank name, then to its point.
FORUM_RANK_ALIASES = {
    'worker': 'worker', 'agent': 'worker', 'everyone': 'worker',
    'director': 'director', 'directors': 'director',
    'vp': 'vp', 'regional_vp': 'vp', 'regional vp': 'vp', 'chief': 'vp',
    'admin': 'admin', 'player': 'admin', 'exec': 'admin',
}


def forum_rank_name(point):
    return FORUM_RANK_NAME.get(int(point or 0), 'worker')


FORUM_AUDIENCE_MAX = 5
FORUM_ROLE_NAME_MAX = 40


def _forum_norm_roles(roles):
    """Normalize an advisory audience: roster `role`-name strings, bounded
    count and length, deduped, order kept. Non-strings drop (a malformed
    audience is a cosmetic error, never an access one)."""
    out = []
    for role in (roles or []):
        if not isinstance(role, str):
            continue
        role = role.strip()[:FORUM_ROLE_NAME_MAX]
        if role and role.lower() not in [r.lower() for r in out]:
            out.append(role)
        if len(out) >= FORUM_AUDIENCE_MAX:
            break
    return out


def forum_audience_roles(state, board=None, explicit=None):
    """The advisory audience for a new thread: the caller's explicit list
    (e.g. 'aim this at vault staff') when given, else the board's forRoles.
    Purely descriptive -- nothing checks it before acting."""
    if explicit is not None:
        return _forum_norm_roles(explicit)
    return board_policy(state, board)['forRoles']


# Seeded boards. 'villages' never appears here: every board is inside ONE
# village's forum, so the village boundary needs no board-level flag.
# A board object: label (display), minRead/minPost/minReply (rank points or
# alias names resolved at read), confidential (provenance redaction +
# executor digest exclusion for readers below minRead). minReply defaults to
# minPost; a board may make POSTING harder than REPLYING (a director opens
# the money threads; workers weigh in under them).
FORUM_DEFAULT_BOARDS = {
    'commons': {'label': 'Commons', 'minRead': 'worker', 'minPost': 'worker',
                'minReply': 'worker', 'confidential': False},
    'errors': {'label': 'Errors & workarounds', 'minRead': 'worker',
               'minPost': 'worker', 'minReply': 'worker',
               'confidential': False},
    # GLOBAL boards (2026-12-28): threads opened here are visible and
    # actionable from EVERY village -- the shared machinery (model providers,
    # MCP servers, the container runtime, CI) fails the same way in all of
    # them, so one thread per class beats one per village, and a graduated
    # fix propagates with the thread. The VP network is the leadership band:
    # regional VPs coordinate cross-village without dragging workers in.
    # Confidentiality and rank gates still apply per board; 'global' only
    # lifts the VILLAGE boundary, never a rank or clearance gate.
    'infra': {'label': 'Infrastructure & shared errors', 'minRead': 'worker',
              'minPost': 'worker', 'minReply': 'worker',
              'confidential': False, 'global': True},
    'vp-network': {'label': 'Regional VP network', 'minRead': 'vp',
                   'minPost': 'vp', 'minReply': 'vp',
                   'confidential': True, 'global': True},
    'directors': {'label': 'Directors', 'minRead': 'director',
                  'minPost': 'director', 'minReply': 'director',
                  'confidential': True},
    'leadership': {'label': 'Regional leadership', 'minRead': 'vp',
                   'minPost': 'vp', 'minReply': 'director',
                   'confidential': True},
    'exec': {'label': 'Admin only', 'minRead': 'admin', 'minPost': 'admin',
             'minReply': 'admin', 'confidential': True},
    'data-private': {'label': 'Grant holders only', 'minRead': 'worker',
                     'minPost': 'worker', 'minReply': 'worker',
                     'confidential': True, 'requiredClearance': 'grant-holders'},
}

_DAY_MS = 24 * 60 * 60 * 1000


def forum_threads(state):
    """The village-owned thread catalog, creating the section on first use.
    state['forum']['threads'] maps thread id -> thread record (the 'forum'
    extracted-section shape: every top-level value is a dict, so the rower
    keeps it out of the save blob like wiki does)."""
    return state.setdefault('forum', {}).setdefault('threads', {})


def forum_boards(state):
    """The board table, seeded idempotently with FORUM_DEFAULT_BOARDS.
    state['forum']['boards'] is editable in state by leadership; the seed
    only fills MISSING keys, so an operator-changed policy survives every
    restart."""
    boards = state.setdefault('forum', {}).setdefault('boards', {})
    for name, policy in FORUM_DEFAULT_BOARDS.items():
        boards.setdefault(name, dict(policy))
    return boards


def forum_rank_point(name):
    """Canonical rank POINT for a rule's minRead/minPost/minReply value.
    Accepts the aliases leadership may type; an unknown name is 'worker'
    (fail closed on the OPEN side: nobody gains access through a typo)."""
    canonical = FORUM_RANK_ALIASES.get(
        str(name or '').strip().lower())
    if canonical is None:
        try:
            point = int(name)
        except (TypeError, ValueError):
            point = 0
        return int(point)
    return FORUM_RANK_POINT[canonical]


def forum_position_of(state, actor):
    """This actor's clearance POINT, resolved from governance facts only.
    The player and distill/server voices speak with the admin's voice
    (the standing cross-organ rule); a roster admin is admin; a roster
    entry with chiefOfVillage is that village's regional VP; a director
    (someone with direct reports in the org chart) is director; everyone
    else is worker."""
    if actor in (None, 'player', 'distill'):
        return FORUM_RANK_POINT['admin']
    import core.governance as _gov
    try:
        if _gov.is_admin(state, actor):
            return FORUM_RANK_POINT['admin']
        if _gov.is_village_chief(state, actor):
            return FORUM_RANK_POINT['vp']
        if _gov.is_director(state, actor):
            return FORUM_RANK_POINT['director']
    except Exception:  # noqa: BLE001 -- governance lookup failure = worker
        pass
    return FORUM_RANK_POINT['worker']


def board_policy(state, board):
    """One board's resolved policy: {name, label, minRead/minPost/minReply
    as POINTS, confidential, requiredClearance}. A thread may NEVER target
    an unknown board (the create path refuses), so this is a lookup against
    the seeded table, not a construction from caller text."""
    board = str(board or '').strip().lower()
    policy = (forum_boards(state).get(board)
              or forum_boards(state).get(FORUM_DEFAULT_BOARD)
              or FORUM_DEFAULT_BOARDS[FORUM_DEFAULT_BOARD])
    clearance = policy.get('requiredClearance') or None
    return {
        'name': board if board in (state['forum']['boards'] or {})
                else FORUM_DEFAULT_BOARD,
        'label': policy.get('label') or board,
        'minRead': forum_rank_point(policy.get('minRead')),
        'minPost': forum_rank_point(policy.get('minPost')),
        'minReply': forum_rank_point(
            policy.get('minReply', policy.get('minPost'))),
        'confidential': bool(policy.get('confidential')),
        'global': bool(policy.get('global')),
        'requiredClearance': str(clearance).strip().lower() if clearance else None,
        # Advisory audience (worker role names), NEVER a gate: a board may
        # be *for* a job title -- "aimed at the tellers" -- while still
        # readable/postable by anyone. Access control lives only in the
        # minRank points and requiredClearance above.
        'forRoles': _forum_norm_roles(policy.get('forRoles')),
    }


FORUM_DEFAULT_BOARD = 'commons'


def _forum_board_slug(board):
    board = str(board or '').strip().lower().replace(' ', '_')
    kept = ''.join(c for c in board if c.isalnum() or c in '_-')
    return kept[:FORUM_BOARD_MAX]


def _forum_actor_village_id(state, actor):
    """The village an actor may act in. Boundary-crossers (no agent record at
    all -- the player, the distill/server voice) return None, and so does a
    roster ADMIN (the standing cross-village rule for leadership). Everyone
    else gets her own village."""
    if actor in (None, 'player', 'distill'):
        return None
    for d in state.get('agentRoster') or []:
        if isinstance(d, dict) and d.get('id') == actor:
            if d.get('isAdmin'):
                return None
            break
    return village_of_agent(state, actor)


def _forum_thread_id(state):
    seq = int(state.get('forumSeq') or 0) + 1
    state['forumSeq'] = seq
    return f'thread-{seq}'


def forum_is_expired(thread, now_ms):
    """True once an open thread's reviewAfterMs has passed. A closed or
    graduated thread is never 'expired' -- it is finished, which is a
    different state from stale."""
    review_after = (thread or {}).get('reviewAfterMs')
    return bool(review_after and int(review_after) < int(now_ms))


def forum_review_refresh(state, thread, at_ms):
    """Push a thread's review window forward from now: a thread still being
    argued is live context and must not read as stale to the executor's
    trust gate."""
    thread['reviewAfterMs'] = int(at_ms) + FORUM_REVIEW_DAYS * _DAY_MS
    return thread['reviewAfterMs']


def _forum_board_redacted_claim(state, board, title, body):
    """The provenance claim text for a post: full for an open board,
    redacted for a confidential one. A ledger reader must never learn what
    an exec board discussed from its provenance trail."""
    policy = board_policy(state, board)
    if not policy['confidential']:
        return body[:2000]
    return f'[confidential board {policy["label"]}]'


def board_allows(policy, action, actor_point):
    """The rank half of one boolean gate. Reads use minRead; opening a
    thread uses minPost; replying/closing/graduating use minReply."""
    gate = {'read': policy['minRead'], 'create': policy['minPost'],
            'reply': policy['minReply'],
            'close': policy['minReply'], 'graduate': policy['minReply']}
    required = int(gate.get(action, policy['minReply']))
    return int(actor_point or 0) >= required


def forum_actor_clearances(state, actor):
    """The operator-granted data-clearance names on one actor's roster
    entry (the forumClearances field, the client-clearance convention:
    the operator grants, agents never grant themselves). The player is
    not an agent and does not carry a roster grant list here; the PLAYER
    crossing happens in _forum_gate below, deliberately narrow."""
    for d in state.get('agentRoster') or []:
        if isinstance(d, dict) and d.get('id') == actor:
            return {str(c).strip().lower()
                    for c in (d.get('forumClearances') or []) if str(c).strip()}
    return frozenset()


def _forum_clearance_ok(state, policy, action, actor, actor_point,
                        stamped=None):
    """The data half of one gate. A board may name a requiredClearance; a
    thread stamps the clearance it was born under, so a later board edit
    can never un-hide an existing thread. Semantics:
      - no requirement -> pass
      - player -> pass (the operator owns the roster; provenance stays
        redacted, and a player key never feeds model context)
      - AGENT (any rank, admin included) -> must hold the grant on the
        roster. Position is not possession."""
    req = stamped if stamped is not None else policy['requiredClearance']
    if not req:
        return True
    if actor in (None, 'player') and int(actor_point or 0) \
            >= FORUM_RANK_POINT['admin']:
        return True
    return req in forum_actor_clearances(state, actor)


def _forum_gate(state, policy, action, actor_point, actor, stamped=None):
    """Both halves AND-ed."""
    return board_allows(policy, action, actor_point) \
        and _forum_clearance_ok(state, policy, action, actor, actor_point,
                                stamped=stamped)


FORUM_BOARD_CAP = 200
FORUM_LABEL_MAX = 60


def forum_create_board(state, board, actor, label=None, for_roles=None,
                       min_read=None, min_post=None, min_reply=None,
                       confidential=False, required_clearance=None,
                       now_ms=None):
    """Create a CUSTOM topic board. Any signed-in actor may mint one, but
    nobody mints PRIVILEGE: a worker-created board is forced to the open
    default policy (worker gates, non-confidential, no data clearance) --
    sizing a door only the player/admin grant. The player and admin may set
    stricter rules (rank aliases, confidential, requiredClearance) at
    creation, exactly the same rules the seeded boards use. Board names are
    global; the threads on them still live in the creator's village. The
    record stamps its creator and the rank that created it, so an audit
    answers 'who opened this door'.

    Returns (policy, None) or (None, reason)."""
    import time as _time
    now_ms = now_ms if now_ms is not None else int(_time.time() * 1000)
    slug = _forum_board_slug(board)
    if not slug:
        return None, 'board name required'
    boards = forum_boards(state)
    if len(boards) >= FORUM_BOARD_CAP and slug not in boards:
        return None, ('board cap reached (%d) -- retire boards first'
                      % FORUM_BOARD_CAP)
    privileged = actor in (None, 'player') or actor == 'player' \
        or forum_position_of(state, actor) >= FORUM_RANK_POINT['admin']
    if not privileged and (min_read is not None or min_post is not None
                           or min_reply is not None or bool(confidential)
                           or required_clearance):
        return None, ('only the player or an admin may set gates or a data '
                      'clearance on a custom board')
    existing = boards.get(slug)
    if existing and not (existing.get('custom') and privileged):
        return None, f'board {slug!r} already exists'
    record = {
        'label': (label or '').strip()[:FORUM_LABEL_MAX] or slug,
        'minRead': 'worker', 'minPost': 'worker', 'minReply': 'worker',
        'confidential': False,
        'forRoles': _forum_norm_roles(for_roles),
        'custom': True,
        'createdBy': actor or None,
        'createdAt': int(now_ms),
    }
    if privileged:
        record['minRead'] = min_read or 'worker'
        record['minPost'] = min_post or 'worker'
        record['minReply'] = min_reply or record['minPost']
        record['confidential'] = bool(confidential)
        if required_clearance:
            record['requiredClearance'] = \
                str(required_clearance).strip().lower()[:40]
    boards[slug] = record
    return board_policy(state, slug), None


def forum_can_read_board(state, name, actor, actor_point):
    """Whether THIS actor may open a board's threads at all: the board's
    current policy, both halves (rank + data clearance). Used for the page
    catalog; the per-thread stamp is checked separately, so an old thread
    keeps a stricter rule than its board may now carry."""
    policy = board_policy(state, name)
    return board_allows(policy, 'read', actor_point) \
        and _forum_clearance_ok(state, policy, 'read', actor, actor_point)


def forum_read_boards(state, actor_point, now_ms, exclude_expired=True):
    """Boards + off-limits names for ONE reader's clearance. Returns
    (readable_names, denied_names): a denied confidential board's NAME stays
    visible in the page header list but its threads never leak."""
    readable, denied = [], []
    for name, _policy in sorted(forum_boards(state).items()):
        resolved = board_policy(state, name)
        if resolved['name'] != name:
            denied.append(name)
            continue
        if board_allows(resolved, 'read', actor_point):
            readable.append(name)
        else:
            denied.append(name)
    return readable, denied


def forum_create_thread(state, title, body, author, now_ms=None,
                        board=None, village_id=None,
                        review_after_days=None, audience=None):
    """Open a new thread with its opening post. Returns (thread, None) on
    success, (None, reason) when refused -- every refusal names the rule it
    broke so the caller can fail closed with a real message.

    Board gate: the thread must target a KNOWN board, and the author's
    position POINT must meet the board's minPost. A worker silently
    retargeting 'exec' is a refusal, never a fallback to commons.

    `village_id` explicitly given wins (the serve write path resolves it
    from the OPERATOR side and passes its own scoping check); otherwise the
    author's own village is used.

    A GLOBAL board (policy 'global': True) lifts the village boundary for
    the thread it stamps: the thread stays tagged with the author's village
    (provenance needs a home) but is readable and actionable from every
    village. 'global' only lifts the VILLAGE boundary -- the board's rank
    and clearance gates still decide who may act."""
    title = (title or '').strip()
    body = (body or '').strip()
    if not title:
        return None, 'title required'
    if not body:
        return None, 'body required'
    if len(title) > FORUM_TITLE_MAX:
        return None, f'title too long ({len(title)} > {FORUM_TITLE_MAX})'
    if len(body) > FORUM_BODY_MAX:
        return None, f'body too long ({len(body)} > {FORUM_BODY_MAX})'
    slug = _forum_board_slug(board)
    known = _forum_board_slug(slug) in (forum_boards(state) or {})
    if not slug:
        slug = FORUM_DEFAULT_BOARD
        known = True
    if not known:
        return None, f'unknown board {slug!r}'
    policy = board_policy(state, slug)
    point = forum_position_of(state, author)
    if not _forum_gate(state, policy, 'create', point, author):
        if not board_allows(policy, 'create', point):
            return None, (f'board {slug!r} needs position '
                          f'{forum_rank_name(policy["minPost"])} to open a '
                          f'thread (yours: {forum_rank_name(point)})')
        return None, (f'board {slug!r} holds restricted data: you need the '
                      f'{policy["requiredClearance"]!r} clearance to post '
                      'there')
    threads = forum_threads(state)
    if len(threads) >= FORUM_GLOBAL_THREAD_CAP:
        return None, ('thread cap reached (%d) -- close or graduate threads'
                      % FORUM_GLOBAL_THREAD_CAP)
    import time as _time
    now_ms = now_ms if now_ms is not None else int(_time.time() * 1000)
    if village_id:
        vid = str(village_id)
    else:
        vid = _forum_actor_village_id(state, author) or DEFAULT_VILLAGE
    tid = _forum_thread_id(state)
    days = FORUM_REVIEW_DAYS
    try:
        if review_after_days is not None:
            days = max(1, int(review_after_days))
    except (TypeError, ValueError):
        pass
    thread = {
        'id': tid,
        'title': title,
        'board': slug,
        'villageId': vid,
        'author': author or None,
        'createdAt': int(now_ms),
        'status': 'open',
        'reviewAfterMs': int(now_ms) + days * _DAY_MS,
        'posts': [{'n': 1, 'by': author or None, 'at': int(now_ms),
                   'body': body}],
        'postSeq': 1,
        'confidential': policy['confidential'],
        'global': policy['global'],
        'minRead': policy['minRead'],
        'clearance': policy['requiredClearance'],
        # Advisory: who the thread is AIMED at. Read/post access is decided
        # ONLY by minRead/minPost/minReply + requiredClearance -- an audience
        # marks topics for job titles, it never locks anyone out.
        'audience': forum_audience_roles(state, slug, audience),
    }
    threads[tid] = thread
    record_memory_provenance(
        state, author, f'{tid}#p1',
        title if not policy['confidential'] else '[confidential board]',
        _forum_board_redacted_claim(state, slug, title, body),
        source=None, scope='village', clock=SLOW_CLOCK,
        review_after_ms=thread['reviewAfterMs'], village_id=vid)
    return thread, None


def forum_find_thread(state, thread_id):
    return forum_threads(state).get(thread_id)


def forum_can_read(state, thread, actor_point, actor=None):
    """The read gate for one thread record: the SNAPSHOT the thread carried
    at creation (its minRead AND its stamped clearance, so a later board
    edit can never un-hide it) against this reader's position AND roster
    grants. A restricted-data thread stays invisible to every agent below
    the rank or without the grant -- and to the admin agent herself."""
    thread = thread or {}
    allow = int(thread.get('minRead') or 0)
    if int(actor_point or 0) < allow:
        return False
    stamped = thread.get('clearance') or None
    policy = board_policy(state, thread.get('board')
                          or FORUM_DEFAULT_BOARD)
    return _forum_clearance_ok(state, policy, 'read', actor, actor_point,
                               stamped=stamped)


def forum_post_depth(thread, post):
    """Depth of one post in the thread's reply tree: a thread-level reply
    (no parent) is depth 0, a reply to it is depth 1, and so on. An
    orphaned parent pointer (its ancestor post is not in the thread, which
    only legacy corruption could produce) reads as depth 0 -- a render
    decision, never a refusal."""
    by_n = {p.get('n'): p for p in (thread.get('posts') or [])}
    depth, cur = 0, post
    seen = set()
    while True:
        parent_n = (cur or {}).get('parent')
        if not parent_n or parent_n in seen or parent_n not in by_n:
            return depth
        seen.add(parent_n)
        depth += 1
        cur = by_n[parent_n]


def forum_reply(state, thread_id, body, author, now_ms=None, parent=None):
    """Append one post to an existing thread. Reddit-style reply trees
    (operator, 2026-12-30): `parent` optionally names the post number this
    reply answers -- None (or a number that resolves to the thread's
    opening post) means a thread-level reply; any other valid post number
    nests the reply under that post, and subtrees nest the same way.
    Village-bound: a village-scope actor may only reply inside her own
    village; the player/admin/server voice may reply anywhere. Clearance:
    the board's snapshot minRead never bars a reply by itself -- the REPLY
    gate is the board's current minReply resolved against the author's
    position. A closed or graduated thread refuses posts (its argument
    ended); a full thread refuses with its cap reason; a reply that would
    nest deeper than FORUM_THREAD_DEPTH_CAP refuses rather than let one
    exchange become a staircase. Every accepted post re-arms the review
    clock."""
    body = (body or '').strip()
    if not body:
        return None, 'body required'
    if len(body) > FORUM_BODY_MAX:
        return None, f'body too long ({len(body)} > {FORUM_BODY_MAX})'
    thread = forum_find_thread(state, thread_id)
    if thread is None:
        return None, 'thread not found'
    status = thread.get('status')
    if status != 'open':
        return None, f'thread is {status} -- no further posts'
    actor_vid = _forum_actor_village_id(state, author)
    if not thread.get('global') and actor_vid is not None \
            and (thread.get('villageId') or DEFAULT_VILLAGE) != actor_vid:
        return None, 'thread is in another village'
    slug = thread.get('board') or FORUM_DEFAULT_BOARD
    policy = board_policy(state, slug)
    point = forum_position_of(state, author)
    stamped = thread.get('clearance') or None
    if not _forum_gate(state, policy, 'reply', point, author,
                       stamped=stamped):
        if not board_allows(policy, 'reply', point):
            return None, (f'board {slug!r} needs position '
                          f'{forum_rank_name(policy["minReply"])} to reply '
                          f'(yours: {forum_rank_name(point)})')
        return None, (f'board {slug!r} holds restricted data: you need the '
                      f'{stamped or policy["requiredClearance"]!r} '
                      'clearance to reply there')
    if len(thread.get('posts') or []) >= FORUM_THREAD_POST_CAP:
        return None, ('thread is full (%d posts) -- close it or graduate it'
                      % FORUM_THREAD_POST_CAP)
    parent_n = None
    parent_post = None
    if parent is not None and str(parent).strip() != '':
        try:
            parent_n = int(str(parent).strip())
        except (TypeError, ValueError):
            return None, f'parent must be a post number, got {parent!r}'
        parent_post = next((p for p in (thread.get('posts') or [])
                            if p.get('n') == parent_n), None)
        if parent_post is None:
            return None, (f'no post #{parent_n} in {thread_id} -- '
                          'reply to a post that exists')
        if forum_post_depth(thread, parent_post) + 1 \
                > FORUM_THREAD_DEPTH_CAP:
            return None, ('reply nesting is capped at '
                          f'{FORUM_THREAD_DEPTH_CAP} deep -- reply higher '
                          'in that subthread')
    import time as _time
    now_ms = now_ms if now_ms is not None else int(_time.time() * 1000)
    n = int(thread.get('postSeq') or 1) + 1
    thread['postSeq'] = n
    post = {'n': n, 'by': author or None, 'at': int(now_ms), 'body': body}
    # A reply to the OPENING post stays a top-level post in the tree (the
    # opening post IS the thread's face); only deeper parents nest.
    if parent_post is not None and parent_n != 1:
        post['parent'] = parent_n
    thread.setdefault('posts', []).append(post)
    forum_review_refresh(state, thread, now_ms)
    record_memory_provenance(
        state, author, f'{thread["id"]}#p{n}',
        (thread.get('title') or thread_id)
        if not policy['confidential'] else '[confidential board]',
        _forum_board_redacted_claim(state, slug, thread.get('title') or '',
                                    body),
        source=None, scope='village', clock=SLOW_CLOCK,
        review_after_ms=thread['reviewAfterMs'],
        village_id=thread.get('villageId') or DEFAULT_VILLAGE)
    # Mail-on-reply (operator, 2026-12-30; parent semantics 2026-12-30):
    # the thread's author learns her thread received a response, and when
    # the reply answers a specific post (a nested reply), that post's
    # author learns too. Mailbox-only by design -- this never wakes anyone;
    # wake-on-mail stays its own path. Self-replies and 'player' (no agent
    # record; the player sees the thread in the UI) are skipped, and one
    # participant gets ONE mail even when both rules hit.
    try:
        posted = thread.get('posts') or []
        parent_by = (posted[-1] or {}).get('parent')
        parent_post2 = (next((p for p in posted
                              if p.get('n') == parent_by), None)
                        if parent_by else None)
        mailed = []
        for who in (thread.get('author'),
                    (parent_post2 or {}).get('by')):
            if not who or who == author or who == 'player' or who in mailed:
                continue
            agent = (state.get('agents') or {}).get(who)
            if not agent:
                continue
            mailed.append(who)
            where = (f'reply to #{parent_by}' if parent_by
                     and parent_by != 1 else
                     (f'reply to #1' if parent_by else 'thread reply'))
            _append_mailbox(agent, {
                'kind': 'forum_reply', 'ts': now_ms,
                'threadId': thread_id, 'postN': n,
                'parentN': parent_by or None,
                'from': author or None, 'to': who,
                'subject': ('New reply on "'
                            + (thread.get('title') or thread_id) + '"'),
                'text': (f'{author} replied on the {slug} board '
                         f'("{thread.get("title") or thread_id}") '
                         f'[{where}]: {body[:160]}'),
            })
    except Exception:
        pass  # notification must never fail the reply
    # Every mutator returns (thread, err) for one uniform API shape; the
    # appended post is thread['posts'][-1].
    return thread, None


def forum_close_thread(state, thread_id, closer, now_ms=None, outcome=None):
    """Close a thread with a one-line verdict. Close is the default exit: it
    stops posts and stops the review refresh without claiming the thread
    produced anything. Close use uses the board's minReply gate, same as
    replying: a worker who may weigh in may also close with a verdict in
    her own village. A thread's AUTHOR may always close her own open
    thread regardless of board gates."""
    thread = forum_find_thread(state, thread_id)
    if thread is None:
        return None, 'thread not found'
    if thread.get('status') != 'open':
        return None, f'thread already {thread.get("status")}'
    actor_vid = _forum_actor_village_id(state, closer)
    if not thread.get('global') and actor_vid is not None \
            and (thread.get('villageId') or DEFAULT_VILLAGE) != actor_vid:
        return None, 'thread is in another village'
    slug = thread.get('board') or FORUM_DEFAULT_BOARD
    policy = board_policy(state, slug)
    point = forum_position_of(state, closer)
    stamped = thread.get('clearance') or None
    if (closer not in (thread.get('author'),)
            and not _forum_gate(state, policy, 'close', point, closer,
                                stamped=stamped)):
        return None, (f'board {slug!r} closes only at position '
                      f'{forum_rank_name(policy["minReply"])} (or with the '
                      f'{stamped or policy["requiredClearance"]!r} '
                      'clearance)')
    import time as _time
    now_ms = now_ms if now_ms is not None else int(_time.time() * 1000)
    thread['status'] = 'closed'
    thread['closedBy'] = closer or None
    thread['closedAt'] = int(now_ms)
    thread['outcome'] = (outcome or '').strip()[:FORUM_BODY_MAX] or None
    return thread, None


def forum_graduate(state, thread_id, actor, target_kind, target_id,
                   now_ms=None, mirror_to=None):
    """Explicit graduation: the thread converged, so record where it went.
    The target must EXIST in state at graduation time -- a thread that names
    nowhere is refused, because an unclaimed graduation is exactly the
    'second home for knowledge' failure this exit path exists to prevent.
    Holds no argument: the thread keeps its posts and its provenance; only
    its status and the pointer change. Same gate as close (minReply, or the
    author always).

    PROPAGATION (2026-12-28): a GLOBAL thread that graduated carries a fix
    worth every village, so `mirror_to` fans out one POINTER thread per
    target village -- an open, village-local thread whose single post names
    the verdict, the graduated target, and the source thread id. The mirror
    is a pointer, never a copy of the debate: each village's daily forum
    turn reads it as fresh executor context and the local thread closes or
    graduates again once its own village applied the fix. Mirrors are
    internal writes (the closer's position already gates the graduation)
    and skip villages that do not exist or already hold the graduation's
    home; a thread that is not global cannot mirror -- its conclusion never
    left its own village, so there is nothing to propagate."""
    thread = forum_find_thread(state, thread_id)
    if thread is None:
        return None, 'thread not found'
    if thread.get('status') != 'open':
        return None, f'thread already {thread.get("status")}'
    actor_vid = _forum_actor_village_id(state, actor)
    if not thread.get('global') and actor_vid is not None \
            and (thread.get('villageId') or DEFAULT_VILLAGE) != actor_vid:
        return None, 'thread is in another village'
    slug = thread.get('board') or FORUM_DEFAULT_BOARD
    policy = board_policy(state, slug)
    point = forum_position_of(state, actor)
    stamped = thread.get('clearance') or None
    if (actor not in (thread.get('author'),)
            and not _forum_gate(state, policy, 'graduate', point, actor,
                                stamped=stamped)):
        return None, (f'board {slug!r} graduates only at position '
                      f'{forum_rank_name(policy["minReply"])} (or with the '
                      f'{stamped or policy["requiredClearance"]!r} '
                      'clearance)')
    target_kind = (target_kind or '').strip().lower()
    target_id = (target_id or '').strip()
    if target_kind not in FORUM_GRADUATE_KINDS or not target_id:
        return None, 'graduate target needs kind (task/wiki/issue) and id'
    exists = False
    if target_kind == 'wiki':
        exists = target_id in (ensure_wiki(state) or {})
    elif target_kind == 'task':
        exists = isinstance((state.get('tasks') or {}).get(target_id), dict)
    else:  # issue
        exists = isinstance((state.get('issues') or {}).get(target_id), dict)
    if not exists:
        return None, f'{target_kind} {target_id} not found in state'
    import time as _time
    now_ms = now_ms if now_ms is not None else int(_time.time() * 1000)
    thread['status'] = 'graduated'
    thread['graduatedTo'] = {'kind': target_kind, 'id': target_id}
    thread['graduatedBy'] = actor or None
    thread['graduatedAt'] = int(now_ms)

    mirrored = []
    threads = forum_threads(state)
    if mirror_to and thread.get('global'):
        # Pointer threads, not copies: one open thread per target village
        # so the fix lands in every digest while the debate stays here.
        # Bounded: 12 villages is already past any planned org shape, and
        # an unbounded fan-out would be a thread-cap denial of service
        # through the close gate.
        targets = [str(v).strip() for v in (mirror_to or []) if str(v).strip()]
        targets = [v for v in dict.fromkeys(targets)
                   if v in {str(x.get('id')) for x in (state.get('villages') or [])}]
        home = thread.get('villageId') or DEFAULT_VILLAGE
        targets = [v for v in targets if v != home][:12]
        verdict = (thread.get('graduatedTo') or {})
        pointer = (
            f'Graduated from [{thread["id"]}] "{thread.get("title") or ""}" '
            f'({thread.get("board") or FORUM_DEFAULT_BOARD}, all-villages '
            f'thread): {verdict.get("kind")} {verdict.get("id")}. Verdict '
            f'and evidence live there; read it, apply the fix locally, then '
            f'close or graduate this pointer once your village is done.')
        for vid in targets:
            mtid = _forum_thread_id(state)
            threads[mtid] = {
                'id': mtid,
                'title': f'[MIRROR] {thread.get("title") or thread_id}',
                'board': thread.get('board') or FORUM_DEFAULT_BOARD,
                'villageId': vid,
                'author': actor or None,
                'createdAt': int(now_ms),
                'status': 'open',
                'reviewAfterMs': int(now_ms) + FORUM_REVIEW_DAYS * _DAY_MS,
                'posts': [{'n': 1, 'by': actor or None, 'at': int(now_ms),
                           'body': pointer}],
                'postSeq': 1,
                'confidential': thread.get('confidential') or False,
                'global': False,
                'minRead': thread.get('minRead') or 0,
                'clearance': thread.get('clearance') or None,
                'audience': list(thread.get('audience') or []),
                'mirrorOf': thread['id'],
            }
            record_memory_provenance(
                state, actor, f'{mtid}#p1',
                threads[mtid]['title']
                if not threads[mtid]['confidential']
                else '[confidential board]',
                _forum_board_redacted_claim(
                    state, threads[mtid]['board'],
                    threads[mtid]['title'], pointer),
                source=None, scope='village', clock=SLOW_CLOCK,
                review_after_ms=threads[mtid]['reviewAfterMs'],
                village_id=vid)
            mirrored.append(vid)
    if mirrored:
        thread['mirroredTo'] = mirrored
    return thread, None


def forum_open_threads(state, village_id, now_ms, actor_point=0,
                       actor=None, include_expired=False, limit=50):
    """The threads a READER may see: own village, open status, readable
    board only (a thread whose stamped minRead outranks the reader is
    invisible -- same trust rule wiki_read_threads applies to expired
    pages), optionally skipping the expired ones. `village_id` is REQUIRED
    -- a caller that does not name its village is a bug, not a
    cross-village reader."""
    if village_id is None:
        return []
    out = []
    for thread in forum_threads(state).values():
        # A GLOBAL thread (board policy 'global': True) is visible from
        # every village; a village thread stays inside its own.
        if not thread.get('global') \
                and (thread.get('villageId') or DEFAULT_VILLAGE) != village_id:
            continue
        if thread.get('status') != 'open':
            continue
        if not forum_can_read(state, thread, actor_point, actor=actor):
            continue
        if not include_expired and forum_is_expired(thread, now_ms):
            continue
        out.append(thread)
    out.sort(key=lambda t: (-(t.get('createdAt') or 0), t.get('id') or ''))
    return out[:max(1, int(limit))]


def forum_context_digest(state, village_id, now_ms, actor_point=0,
                         actor=None, max_threads=6, posts_per_thread=8):
    """The plain-text view executors inject: the READER's open, non-expired,
    READABLE threads in this village, each with its last posts quoted.
    A confidential board's threads never reach a reader below its
    minRead -- a digest is a clearance boundary, not an inbox."""
    blocks = []
    for t in forum_open_threads(state, village_id, now_ms,
                                actor_point=actor_point, actor=actor,
                                limit=max_threads):
        posts = t.get('posts') or []
        tail = posts[-posts_per_thread:]
        aim = (f' FOR: {", ".join(t.get("audience") or [])}'
               if t.get('audience') else '')
        scope = ' (all-villages)' if t.get('global') else ''
        lines = [f'[{t["id"]}] ({t.get("board") or "commons"}){scope} '
                 f'{t.get("title") or ""} '
                 f'(by={t.get("author") or "?"}, posts={len(posts)},'
                 f' opened={t.get("createdAt")}){aim}']
        for p in tail:
            parent_n = p.get('parent')
            mark = (f' (answering p{parent_n})' if parent_n else '')
            lines.append(f'  p{p.get("n")} {p.get("by") or "?"}{mark}: '
                         f'{(p.get("body") or "").strip()[:800]}')
        blocks.append('\n'.join(lines))
    return '\n\n'.join(blocks)
