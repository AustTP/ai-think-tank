

import json as _cjson
import threading as _cthreading
import time as _ctime

# Per-run memory accounting (2026-11-20): every content run's wall duration
# and the main-process RSS movement observed across it, logged once at
# finish. The RSS delta is allocator high-water churn, not the run's true
# live set (arena fragmentation keeps pages trim cannot return), but it is
# exactly the number that walks the process toward the cgroup kill, so it is
# the number that sizes the stage-2 run-in-container limits. Opt-out with
# TANK_RUN_MEM=0; sampled in the dispatcher at run start/periodic heartbeats
# (cheap /proc/self/statm reads, both on either the sim tick thread or the
# run's own thread -- no lock beyond the dict update).
_RUN_MEM = {}  # task_id -> {'rss0': int, 't0': float, 'peak': int}
_RUN_MEM_LOCK = _cthreading.Lock()

_RUN_MEM_ENABLED = True
try:
    import os as _os_runmem
    if _os_runmem.environ.get('TANK_RUN_MEM') == '0':
        _RUN_MEM_ENABLED = False
except Exception:
    pass


def _run_mem_note(task_id):
    """Stub kept for compatibility when accounting is disabled."""
    return None


def _run_mem_start(task_id):
    if not _RUN_MEM_ENABLED:
        return
    try:
        import serve as _serve
        rss0 = _serve._process_rss_bytes()
    except Exception:
        rss0 = 0
    with _RUN_MEM_LOCK:
        _RUN_MEM[task_id] = {'rss0': rss0, 't0': _ctime.time(), 'peak': rss0}


def _run_mem_sample(task_id):
    if not _RUN_MEM_ENABLED:
        return
    with _RUN_MEM_LOCK:
        entry = _RUN_MEM.get(task_id)
        if not entry:
            return
    try:
        import serve as _serve
        rss = _serve._process_rss_bytes()
    except Exception:
        return
    with _RUN_MEM_LOCK:
        entry = _RUN_MEM.get(task_id)
        if entry and rss > entry.get('peak', 0):
            entry['peak'] = rss


def _run_mem_done(task_id, task=None):
    """Log one memory line per finished content run: wall duration, main
    process RSS delta across the run (allocator high-water churn, not the
    run's true live set), and peak RSS while it ran. Sizes the stage-2
    run-in-container limits with real numbers instead of guesses."""
    with _RUN_MEM_LOCK:
        entry = _RUN_MEM.pop(task_id, None)
    if not entry or not _RUN_MEM_ENABLED:
        return
    rss_now = 0
    log_action = None
    try:
        import serve as _serve
        rss_now = _serve._process_rss_bytes()
        log_action = _serve.log_action
    except Exception:
        pass
    peak = entry.get('peak') or 0
    dur = _ctime.time() - entry['t0']
    delta = (rss_now - entry['rss0']) // 1024 // 1024
    peak_mib = peak // 1024 // 1024
    print(f"[run-mem] task={task_id} dur={dur:.0f}s rss-delta={delta:+d}MiB "
          f"peak-process-rss={peak_mib}MiB", flush=True)
    try:
        if task is not None and peak_mib and log_action:
            log_action('system', 'run_memory', {
                'taskId': task_id,
                'durationS': round(dur),
                'rssDeltaMiB': delta,
                'peakProcessRssMiB': peak_mib,
            }, authorized=True)
    except Exception:
        pass

# ONE frozen whole-state copy per save revision, shared by every content job
# dispatched while that revision is current. The old per-job
# json.loads(json.dumps(state)) meant a worker burst held N whole-state copies
# at once -- GBs of simultaneous transient churn that ratcheted the VM tank's
# RSS into the cgroup kill every ~20 minutes (2026-11-16: flat tracemalloc,
# giant allocator segments, invisible to every live-set probe). The base
# rebuilds after each save (serve._STATE_SAVE_REV bumps per persisted save)
# or whenever the live state object identity changes (tests hand a fresh dict
# per case, so identity -- not id(), which is reusable after GC -- gates the
# cache). Executors that mutate their snapshot get a per-job shell: own
# top-level dict, own tasks mapping, and a private copy of THIS job's task,
# so no worker ever writes into a snapshot another worker is reading.
_CONTENT_SNAPSHOT_CACHE: dict = {'rev': None, 'src': None, 'base': None,
                                 'lock': None}


def _content_snapshot_base(state):
    rev = None
    try:
        import serve
        rev = serve._STATE_SAVE_REV[0]
    except Exception:
        rev = None
    lock = _CONTENT_SNAPSHOT_CACHE['lock']
    if lock is None:
        lock = _cthreading.Lock()
        _CONTENT_SNAPSHOT_CACHE['lock'] = lock
    base = None
    if rev is not None:
        with lock:
            if (_CONTENT_SNAPSHOT_CACHE['rev'] == rev
                    and _CONTENT_SNAPSHOT_CACHE['src'] is state
                    and _CONTENT_SNAPSHOT_CACHE['base'] is not None):
                base = _CONTENT_SNAPSHOT_CACHE['base']
    if base is None:
        base = _cjson.loads(_cjson.dumps(state))
        if rev is not None:
            with lock:
                _CONTENT_SNAPSHOT_CACHE['rev'] = rev
                _CONTENT_SNAPSHOT_CACHE['src'] = state
                _CONTENT_SNAPSHOT_CACHE['base'] = base
    return base


def _dispatch_content_work_inner(executor, state, agent_id, task, now):
    """Fire the registered content executor on a background thread for this
    arriving agent's task, if one applies. Returns True if real content work was
    dispatched (so the task gets the long content timeout instead of the workUntil
    placeholder), else False (slice-1 short-circuit). The executor runs against a
    snapshot copy of `state` so its long network calls never race our sync pass;
    results are merged via _content_results by the next _task_cycle.

    Room-agnostic: `executor` is a router (serve.py provides it) who decides by
    task.room/task flags which real work applies and stores the result itself.
    The generic long budget is installed HERE; an executor that needs a
    different ceiling shortens task['workUntil'] in its snapshot. A timeout here
    is a hard floor, not special-cased per room."""
    task_id = task.get('id')
    if not task_id or not executor:
        return False
    # Give the content run a generous ceiling; mark the task so the completion
    # loop knows real work is in flight (not just the placeholder). The task's
    # OWN budgetMs (when larger) wins up to the cap -- a player-authored spike
    # asking for a 5-minute work box must not be silently flattened to 120s and
    # cut mid-synthesis (see TASK_CONTENT_TIMEOUT_MAX_S).
    budget_s = (float(task.get('budgetMs') or 0)) / 1000.0
    ceiling = min(max(TASK_CONTENT_TIMEOUT_S, budget_s), TASK_CONTENT_TIMEOUT_MAX_S)
    task['workUntil'] = now + ceiling
    task['_contentInFlight'] = True
    # Fresh run: drop any heartbeat/grace residue a prior occupant of this
    # (reusable) task id may have left, so this run earns grace only from its
    # OWN bumps (see TASK_CONTENT_GRACE_*).
    task['_contentHeartbeat'] = None
    task['_contentGraceUsed'] = 0.0
    # Drop any result a PRIOR run left behind for this task id. New ids are
    # monotonic, but a restored or imported state can still hand back an id,
    # and a run that finishes after its card was already closed leaves its
    # result in the registry forever. A new dispatch that picked that stale entry up
    # applied the OLD outcome (the live 2026-10-25 task-260 incident: a fresh
    # spike wrote an 8KB report, but the sim consumed a leftover "model call
    # returned nothing usable" result, cleared the in-flight flag, refused
    # completion for a missing deliverable, and orphaned the real report).
    with _content_results_lock:
        _content_results.pop(task_id, None)
    snapshot = dict(_content_snapshot_base(state))
    # Per-job shell over the shared base: an executor mutating its snapshot's
    # task (e.g. shortening workUntil) must never write into a snapshot
    # another worker is reading, and must never alias the LIVE task dict.
    tasks = snapshot.get('tasks')
    if isinstance(tasks, dict):
        tasks = dict(tasks)
        if task_id in tasks:
            tasks[task_id] = _cjson.loads(_cjson.dumps(tasks[task_id]))
        snapshot['tasks'] = tasks
    # Item 1: situational awareness. Build the perception block here, on the
    # main thread, from the FROZEN snapshot + the live task dict -- never inside
    # the worker thread, where a read of the still-mutating live `state` would
    # race the sync pass. Falsy (an empty perception) keeps the executor's
    # pre-existing prompt exactly.
    perception = _build_agent_perception(snapshot, agent_id, task)

    def _run():
        try:
            # Stamp whose work this thread is doing so free-pool picks honor
            # the team's switches (the ContextVar does not cross a raw
            # Thread boundary -- it must be set HERE, in the worker). The
            # task id rides too (2026-12-21): specialist-flash routing (096)
            # routes an escalated task to the configured tiers while its
            # team's other tasks stay on the flash override.
            import serve
            serve._set_free_pool_actor(agent_id, task_id, task.get('teamId'))
        except Exception:
            pass
        try:
            # Pass 16b follow-up: stamp the run's agent + task into the
            # ambient trace at THREAD ENTRY, before the router's hybrid
            # pre-pass -- that pre-pass is a real model call whose circuit
            # rows stayed agent_id=null because nothing had bound a trace
            # yet (raw Thread: no contextvar inheritance; the tool loop's
            # own bind happens later). With the stamp, every model call in
            # this thread (pre-pass, executor, escalation observer) is
            # attributable; the tool loop's bind_round joins this trace
            # instead of forking, which is the intended nested-run shape.
            from core.tool_trace import (mint_trace_id as _mint_trace,
                                         set_current as _set_trace)
            _set_trace(_mint_trace(), task_id=task_id, agent_id=agent_id)
        except Exception:
            pass
        try:
            # A run that STARTED is alive: stamp the heartbeat at thread
            # entry, before the router's hybrid pre-pass -- that pre-pass is
            # a real model call that can sit in free-pool retry for minutes
            # under a worker ramp, and the executors' own first _hb() only
            # fires after their preamble. The dead zone read as
            # heartbeat-less and the completion loop abandoned live runs
            # (2026-11-08: 35 HIGH-severity abandonments in one hour, every
            # one heartbeat-less, all during the 57-worker burst).
            task['_contentHeartbeat'] = time.time()
            _bump_content_heartbeat(task_id)
            _run_mem_sample(task_id)
        except Exception:
            pass
        try:
            _run_mem_start(task_id)
            executor(snapshot, agent_id, task, base_ctx=perception)
            _run_mem_done(task_id, task)
        except Exception as e:  # never let a content failure strand the agent
            _run_mem_done(task_id, task)
            if getattr(e, 'credits_paused', False):
                # balance is restored.
                _store_content_result(task_id, {
                    'creditsPaused': True,
                    'note': 'Model credits are exhausted on the paused provider; the task is paused and will resume automatically.',
                    'seenUrls': (task.get('research') or {}).get('seenUrls') or [],
                })
                return
            # W4: a crashed content run is a FAILURE, not a silent success.
            # Mark ok=False so the fail-closed quality gate treats it like a red
            # pipeline (card sent back / fix re-issued), and the worker-stuck
            # help signal can see it -- a crash must never complete as 'done'.
            import traceback as _tb
            _note = (f'Content execution failed: {e} | '
                     f'{_tb.format_exc()[-500:]}')
            _store_content_result(
                task_id,
                {'ok': False, 'note': _note,
                 'seenUrls': (task.get('research') or {}).get('seenUrls') or []})

    threading.Thread(target=_run, daemon=True).start()
    return True


def room_desk_capacity(collision):
    """Port of tasks.js _roomDeskCapacity: number of interactables for a room's
    collision layout. Only counts feed overflow resolution (assignTask), so the
    exact counts are what matter, not the desk geometry. Mirrors the actual
    ROOM_COLLISIONS array lengths in rooms.js/terminals.js. Unknown layout ->
    no invented limit (Infinity), same as the JS."""
    counts = {
        'workstations': 6,   # ROOM_COLLISIONS.workstations
        'library': 6,        # ROOM_COLLISIONS.library
        'bank': 3,           # ROOM_COLLISIONS.bank
        'postoffice': 1,     # ROOM_COLLISIONS.postoffice
    }
    return counts.get(collision, float('inf'))


# ROOMS collision key per building -- mirrors tasks.js reach into rooms.js.
_ROOM_COLLISION = {
    'pressoffice': 'workstations', 'media': 'workstations',
    'atlas': 'workstations', 'weatherstation': 'workstations',
    'observatory': 'workstations',
    'library': 'library', 'bank': 'bank', 'postoffice': 'postoffice',
}
# The single overflow pair -- tasks.js ROOM_OVERFLOW_TARGET: Work Room overflows
# into Research Center when the Work Room's six desks are full.
_ROOM_OVERFLOW_TARGET = {'pressoffice': 'observatory'}


def room_occupancy(state, room):
    """Port of tasks.js _roomOccupancy: how many busy agents are in this room."""
    n = 0
    for a in (state.get('agents') or {}).values():
        if a and a.get('busy') and a.get('inRoom') == room:
            n += 1
    return n


def resolve_room_with_overflow(state, room):
    """Port of tasks.js _resolveRoomWithOverflow: redirect to the overflow target
    only when THIS room is full AND the target has a free desk; otherwise stays.
    Idempotent."""
    overflow_to = _ROOM_OVERFLOW_TARGET.get(room)
    if not overflow_to:
        return room
    if room_occupancy(state, room) < room_desk_capacity(_ROOM_COLLISION.get(room)):
        return room
    if room_occupancy(state, overflow_to) < room_desk_capacity(_ROOM_COLLISION.get(overflow_to, 'workstations')):
        return overflow_to
    return room

# --- Anti-entropy: card creation dedup (scale slice 2) ---------------------
#
# The dominant duplicate-card waste is the same ask re-carded under its own
# title: chief backlog directives minting issues for already-open work, the
# six observatory re-cards, DEV-73/74. Every creation path normalizes the
# title and refuses to open a second card while an open twin exists.
#
# Deliberately NARROW: only re-request markers peel off ('re: X' == 'X'), and
# wrapper titles ('Review: X', 'Fix issues found in review testing of "X"')
# do NOT normalize down to X. Those wrappers are lifecycle edges -- the gate
# flow legitimately reviews still-open work -- and an over-eager key would
# block real review/fix cards against their own targets. Anti-entropy must
# never block a legitimate lifecycle edge; it only blocks true re-requests.

_DEDUP_STRIP_CHARS = '[]"\''


def card_dedup_key(title):
    """Normalized identity shared by every card-creation path. Lowercase,
    collapse whitespace, peel re-request prefixes repeatedly ('re: X' ==
    'X'), drop bracketed lane tags and stray bracket/quote punctuation, trim
    trailing punctuation. None when nothing remains (never dedup on an empty
    key)."""
    text = ' '.join(str(title or '').split()).lower()
    # Bracketed lane tags ('[STORY]', '[BUG]', '[SUPERVISE]') are grooming
    # wrappers around the same ask: drop the whole bracketed tag, then any
    # stray bracket/quote punctuation.
    text = re.sub(r'\[[^\]]*\]', ' ', text)
    text = ''.join(c for c in text if c not in _DEDUP_STRIP_CHARS)
    changed = True
    while changed:
        changed = False
        stripped = re.sub(r'^(?:re-request|re)\s*:\s*', '', text)
        if stripped != text:
            text = stripped.strip()
            changed = True
    return text.strip(' !?.,;:') or None


_OPEN_TWIN_STATUSES = frozenset(
    {'queued', 'walking', 'working', 'needs_review', 'blocked'})

# A parked card keeps status 'queued' by design, so the open-twin scan below
# still sees it. That is right while the operator-promotion window is fresh
# (replan-cap parking, operator 2026-11-17: a live reissue of a similar title
# must not churn a second card while the original awaits promotion). But a
# parked record that never gets promoted then blocks FOREVER: recurring
# cadences mint the same title every tick (distill, the 30-min telegram
# review), so every mint dedup-refuses against the aging parked twin -- the
# cadence starves and the tank idles with nothing dispatchable (live
# 2026-12-11: 14 parking-lot twins parked Nov 17 blocked the distill and
# telegram cadences; cancelling them resumed minting within one tick). Past
# the grace window a parked record stops blocking new work: it stays visible
# in the parking lot for operator promotion, it just no longer holds the
# namespace.
_PARKED_DEDUP_GRACE_MS = 3 * 24 * 3600 * 1000

# A blocked card (completion refused, awaiting the graduation machinery)
# holds the namespace for a SHORT grace only. Live 2026-12-13: nora's hourly
# telegram-digest audit blocked at 21:24 with its graduation cooldown (24h
# per title root, 160:513) not expiring until 17:24 tomorrow -- and 'blocked'
# is an open-twin status, so every hourly mint dedup-refused against it and
# the cadence starved for ~20h (the exact 2026-12-11 parking-lot-twin
# failure mode, now via the graduation cooldown instead of operator parking).
# Past the grace the blocked card stops blocking new work: its own recovery
# path (the graduation re-issue) is untouched, and a fresh cadence member
# runs the work normally. Mirrors _PARKED_DEDUP_GRACE_MS.
_BLOCKED_DEDUP_GRACE_MS = 2 * 60 * 60 * 1000


def _find_open_twin(state, key):
    """The one open card (queued / waiting / being worked / blocked) with the
    same dedup key, or None. Terminal and archived cards never block new
    work, and a failed card's own recovery chain re-cards freely: completion
    recovery targets a 'failed'/'repairing' original, which is not open."""
    if not key:
        return None
    for item in (state.get('workQueue') or []):
        if item and card_dedup_key(item.get('title')) == key:
            return {'where': 'workQueue', 'title': item.get('title') or ''}
    now_ms = _ctime.time() * 1000
    for tid, t in (state.get('tasks') or {}).items():
        if not isinstance(t, dict):
            continue
        if t.get('status') in _OPEN_TWIN_STATUSES \
                and card_dedup_key(t.get('title')) == key:
            if t.get('lane') == 'parking-lot':
                parked_at = t.get('parkedAt')
                if not isinstance(parked_at, (int, float)) \
                        or now_ms - parked_at >= _PARKED_DEDUP_GRACE_MS:
                    continue
            if t.get('status') == 'blocked':
                blocked_at = t.get('blockedAt')
                if not isinstance(blocked_at, (int, float)) \
                        or now_ms - blocked_at >= _BLOCKED_DEDUP_GRACE_MS:
                    continue
            return {'where': 'task', 'id': tid, 'title': t.get('title') or ''}
    return None


def _dedup_blocked(state, title, force=False):
    """Shared gate for queue_work / queue_once. Returns the open twin when
    creation must be refused (logging the refusal); None when creation may
    proceed. `force` is the operator's explicit bypass."""
    key = card_dedup_key(title)
    if not key or force:
        return None
    twin = _find_open_twin(state, key)
    if twin:
        try:
            _log_governance(state, 'system', 'card_dedup_blocked',
                            {'title': (title or '')[:120], 'twin': twin})
        except Exception:
            pass  # the refusal itself must never depend on the audit sink
    return twin


# Proactive claims (operator direction 2026-12-02, s3 paper arXiv 2611.08615):
# when a worker takes a card the swarm gets one short structured signal
# naming who is on it, so peers with matching work can route around it
# instead of racing and only discovering the collision after failures.
# Claims are a VISIBILITY instrument keyed like the fire decision's pattern
# namespace (issue:<key> for issue-scoped cards, else the title root); the
# existing mint gates (_find_open_twin, _open_fix_exists, pattern
# suppression) keep owning what actually blocks minting.
_CARD_CLAIM_TTL_MS = 6 * 60 * 60 * 1000
_CARD_CLAIMS_MAX = 200


def _card_claim_keys(item):
    """Every claim key a live card answers for: its issue namespace when
    issue-scoped, plus its normalized-title namespace."""
    item = item or {}
    keys = []
    if item.get('issueKey'):
        keys.append('issue:' + str(item['issueKey']))
    key = card_dedup_key(item.get('title'))
    if key:
        keys.append('title:' + key)
    seen, out = set(), []
    for k in keys:
        if k not in seen:
            seen.add(k)
            out.append(k)
    return out


def record_card_claim(state, task_id, title, issue_key=None, agent_id=None,
                      now_ms=None):
    """Record one claim per key for a freshly assigned card. Bounded: keys
    overwrite (latest claim wins) and _prune_state_blob expires claims with
    their card or the TTL, so the map cannot grow without bound."""
    if not task_id:
        return
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    claims = state.get('_cardClaims')
    if not isinstance(claims, dict):
        claims = {}
        state['_cardClaims'] = claims
    entry = {'taskId': task_id, 'agent': agent_id or None, 'ts': now_ms}
    for k in _card_claim_keys({'issueKey': issue_key, 'title': title}):
        claims[k] = dict(entry)
    try:
        _log_governance(state, agent_id or 'system', 'card_claimed',
                        {'taskId': task_id, 'title': (title or '')[:120],
                         'issueKey': issue_key or None})
    except Exception:
        pass  # the claim signal must never break the assignment path


# CI-premise staleness (2026-11-29): the repo watch (serve 195) records the
# latest completed main run in watches_github.json on every poll. Sim reads
# that snapshot to refuse manufacturing new fix cards for a CI failure that
# a newer green run already superseded. The watch file is local disk, so the
# read is cheap; an mtime-keyed cache keeps the dispatch loop from re-reading
# it per card.
_CI_WATCH_TTL_S = 60.0
_CI_WATCH_MAX_AGE_S = 2 * 3600.0
_CI_WATCH_CACHE: dict = {'mtime': 0.0, 'loaded': False, 'mainCi': None}


def _ci_watch_path():
    import serve as _serve
    import os as _os
    return _os.path.join(_serve.THINK_TANK_DIR, 'watches_github.json')


def _ci_main_green():
    """True when the watch snapshot says main's latest COMPLETED run passed,
    and that snapshot is fresh (checked within _CI_WATCH_MAX_AGE_S). False
    (fail-open) when there is no snapshot, it is stale, or it is red."""
    import os as _os
    import json as _json
    try:
        path = _ci_watch_path()
        mtime = _os.path.getmtime(path)
    except Exception:
        _CI_WATCH_CACHE['loaded'] = True
        _CI_WATCH_CACHE['mainCi'] = None
        return False
    if not _CI_WATCH_CACHE['loaded'] \
            or mtime != _CI_WATCH_CACHE.get('mtime'):
        _CI_WATCH_CACHE['mtime'] = mtime
        _CI_WATCH_CACHE['loaded'] = True
        try:
            with open(path, 'r', encoding='utf-8') as fh:
                _CI_WATCH_CACHE['mainCi'] = _json.load(fh).get('mainCi')
        except Exception:
            _CI_WATCH_CACHE['mainCi'] = None
    snap = _CI_WATCH_CACHE.get('mainCi')
    if not isinstance(snap, dict):
        return False
    checked = float(snap.get('checkedAt') or 0)
    if not checked or (_ctime.time() - checked) > _CI_WATCH_MAX_AGE_S:
        return False
    return (snap.get('conclusion') or '') in ('success', 'skipped')


def _ci_premise_stale(title, state=None, force=False):
    """True when a new card is ABOUT a CI failure (title names a CI failure
    family) while main is verifiably green: the red run it chases was
    superseded, so manufacturing the card is waste, not work. Never fires on
    force or when the operator sets state['_ciPremiseGateDisabled']. Review
    continuations (reviewOf/reissueOf) are NOT exempt here -- a reissued fix
    of a superseded failure is exactly the churn this gate exists to stop.
    EXEMPT: the PR approval chain ('Review PR #...' cards minted by the
    merge sweeper, 396) -- their job is to judge the PR, not to chase the
    failure named in its title, and eating them strands the PR unapproved
    forever (live 2027-01-01: PR #166's review card was minted and dropped
    in the same second, the remint logic could not see a MISSING card as
    dead, and the green PR sat parked for 6+ hours)."""
    low = str(title or '').lower()
    if low.startswith('review pr #'):
        return False
    if 'ci' not in low:
        return False
    if not any(w in low for w in ('fail', 'failing', 'failure', 'broken')):
        return False
    if force:
        return False
    if state is not None and (state.get('_ciPremiseGateDisabled') or False):
        return False
    if not _ci_main_green():
        return False
    return True


def _owner_customer_for_assignee(agent_id):
    """The customer that owns one agent (shared tenancy, 2026-12-24), or
    None: the bank's agent->customer binding (a customer record's
    `agents` list). Best-effort like every bank lookup -- a failure just
    means the card stays unowned (visible to everyone), never a mint
    failure."""
    if not agent_id:
        return None
    # The village layer never imports the bank (module boundary, CI):
    # the serve layer injects the resolver at boot
    # (_owner_customer_resolver), and an uninjected sim fails OPEN to
    # unowned cards -- a mint is never lost over tenancy metadata.
    resolver = globals().get('_owner_customer_resolver')
    if not callable(resolver):
        return None
    try:
        return resolver(agent_id)
    except Exception:
        return None


def queue_work(state, items):
    """Port of tasks.js queueWork: whitelist each item's fields into a WORK_QUEUE
    entry. Mutates state['workQueue'] (creates it if absent). Returns new length.
    Anti-entropy: an item whose dedup key matches an OPEN card is skipped
    (logged) unless the item sets force: True."""
    work_queue = state.setdefault('workQueue', [])
    if not isinstance(work_queue, list):
        work_queue = state['workQueue'] = []
    for item in items:
        # A room-less card is legitimate: a shared-backlog card is room-free on
        # purpose, and the ASSIGNED agent resolves the room at assignment
        # (_assign_due_item). Every other caller supplies a room.
        if not item or not item.get('title'):
            continue
        # The twin check guards NEW card creation only. An item that links
        # back to an existing task continues that work by design: reviewOf
        # (peer-review gates enqueue one review card per reviewer under the
        # same 'Review: X' title; transport/completion recovery re-queues the
        # same fix), reissueOf (stale/credit-paused sweeps re-issue the same
        # card), and investigationOf (blocker-recovery investigations, one
        # per blocked task, often sharing a title). A moonshot free spike is
        # its own authorized weekly repeat (the spare-time lane keeps its own
        # room+week guard, so the title twin check must not double-gate it).
        # Dedup must never strand any of those.
        if not (item.get('reviewOf') or item.get('reissueOf')
                or item.get('investigationOf') or item.get('moonshot')) \
                and _dedup_blocked(state, item.get('title'),
                                   force=bool(item.get('force'))):
            continue
        # Sticky repair stop at the ONE gate every queueing path passes. The
        # mint sites check it, but re-issue paths (transport recovery, stale
        # sweeps, orphan reclaim) recreate repair rows past them -- and a
        # stopped root must mint nothing, from anywhere (2026-11-05).
        if str(item.get('title') or '').startswith('Fix: ') \
                and not item.get('force'):
            _stopped_root = _fix_title_root(item.get('title'))
            if _stopped_root and f'repair_loop:{_stopped_root}' in \
                    (state.get('_repairLoopNotified') or {}):
                try:
                    _log_governance(state, item.get('assignedTo') or None,
                                    'repair_mint_dropped_sticky',
                                    {'title': (item.get('title') or '')[:120],
                                     'root': _stopped_root[:120]})
                except Exception:
                    pass
                continue
        # CI-premise staleness (2026-11-29, operator software-factory
        # directive): a card ABOUT a CI failure on main is manufactured work
        # when main is already green -- the red run it chases was superseded.
        # One gate here kills the storm at every mint and re-issue path at
        # once, the same way the sticky repair stop does. Fail-open: no fresh
        # premise snapshot (or an old one) queues the card unchanged.
        if _ci_premise_stale(item.get('title'), state=state,
                             force=bool(item.get('force'))):
            try:
                _log_governance(state, item.get('assignedTo') or None,
                                'ci_premise_stale_dropped',
                                {'title': (item.get('title') or '')[:120]})
            except Exception:
                pass
            continue
        instructions_text = item.get('instructions') or \
            f"Pick whoever is best suited for: {item['title']}"
        # Saved-deliverable pointer (operator, 2026-11-23, task-35790/35816):
        # report-card completion is graded on the SAVED FILE, not the chat
        # reply. Task instructions are LLM-composed in refinement and the
        # lesson blob eats long tails, so the save-path line rides HERE --
        # the one chokepoint every card passes through -- composed
        # deterministically at task birth. Mirrors the spike-executor note
        # (80_body_09) and the refinement pointer (120).
        # A 'forum' card is a ONE-POST deliberation turn that closes on a
        # note (85_forum), not a saved-file deliverable; the standing
        # errors-forum cadence (165 scheduled item, taskType 'forum') must
        # not inherit the report pointer or the completion gate would grade
        # a note-taking turn on a file it never writes.
        if (item.get('deliverable') or '') == 'report' \
                and item.get('taskType') != 'forum':
            instructions_text += (
                ' DELIVERABLE: the completion gate grades the saved report '
                'file, not your chat reply: write it with the write_spike_report '
                'tool (saves under archive/ and links this task), or if that '
                'tool is not in your toolbelt, file it with the library-file '
                'tool (also links to this task). Never end the card without '
                'saving the file; refusing completion as '
                'missing_saved_deliverable wastes the whole attempt.')
        entry = {
            'title': item['title'],
            'room': item.get('room') or None,
            'instructions': instructions_text,
            # A player-filed JIRA card's contract: the normalized user story +
            # acceptance criteria survive the queue round trip onto the real task
            # (see _resolve_refinement -> _assign_due_item -> assign_task), so the
            # coding executor's backlog line carries the full spec, not just the
            # one-line summary. Same class of gap as 'checklist'/'distill' below:
            # a whitelist that silently drops a field its consumer needs.
            'userStory': item.get('userStory') or None,
            'acceptanceCriteria': item.get('acceptanceCriteria') or None,
            # A card's NEVER constraints ride the queue round trip onto the real
            # task so the worker's instructions always include them (same class
            # of gap as 'userStory'/'distill': a whitelist that silently drops
            # a field its consumer needs).
            'never': item.get('never') or None,
            # The reissue handoff note (multi-run continuation, DEV-259
            # family, 2026-12-15): a re-issued card carries the previous
            # run's note (the next unread offset, the tally so far) so the
            # next claimant continues the sweep instead of restarting it.
            # Same whitelist-gap class as 'userStory'/'never' above.
            'note': item.get('note') or None,
            'pair': bool(item.get('pair')),
            'notBefore': item.get('notBefore') or None,
            'priority': normalize_priority(item.get('priority')),
            # A breakdown story's size estimate (S/M/L) survives the queue round
            # trip onto the real task and orders same-priority work (an L story
            # starts before an S story -- see pick_next_due_index). Same class
            # of gap as 'userStory'/'distill' below: a whitelist that silently
            # dropped a field its consumer needs.
            'sizeEstimate': normalize_size_estimate(item.get('sizeEstimate')),
            'goal': item.get('goal') or None,
            'projectLabel': item.get('projectLabel') or None,
            'research': item.get('research') or None,
            'taskType': item.get('taskType') or 'code',
            # Which village the work lives in (split pieces route across
            # villages; agents inherit their director's villageId). Provenance
            # for the multi-village org -- rooms are shared geometry today.
            'villageId': item.get('villageId') or None,
            # Product ownership pin: the card belongs to the team that OWNS
            # the product the parent ask was about. The assignment pass uses
            # it as a HARD pool (the owning team's members + explicit loans
            # only -- the card waits rather than leaking to an idle
            # unrelated team), mirroring the incident on-call precedent.
            'ownerTeamId': item.get('ownerTeamId') or None,
            'ownerProductId': item.get('ownerProductId') or None,
            # Shared tenancy (2026-12-24): a renter-owned card is stamped
            # with its owning customer (resolved from the assigned agent's
            # binding) so the task-surface gate can hide it from other
            # renters' workers. None = the tank's own/shared work,
            # visible to everyone. An explicit stamp on the item wins.
            'ownerCustomer': (item.get('ownerCustomer')
                              or _owner_customer_for_assignee(
                                  item.get('assignedTo'))),
            # Cross-renter collab (slice 3, 2026-12-24): the participating
            # customers ride the queue round trip verbatim.
            'collabCustomers': [str(c) for c in
                                (item.get('collabCustomers') or [])
                                if isinstance(c, str) and c.strip()],
            # What the card must produce. Survives refinement -> queue ->
            # assignment so the completion gate reads the explicit contract
            # (code/report/note) instead of guessing from the title.
            'deliverable': item.get('deliverable') or None,
            # Optional laptop/host resource class (light/browser/media/gpu).
            # Directors can set it when filing a card; the governor also
            # infers a class from the command/card text.
            'resourceClass': item.get('resourceClass') or None,
            # Explicit prose cap for note/report cards. Also parsed from the
            # instructions as a fallback, but this survives template/card
            # rewrites and is what the note executor enforces.
            'wordLimit': item.get('wordLimit') or None,
            'approvedTools': list(item.get('approvedTools') or []),
            'skillReview': bool(item.get('skillReview')),
            # Hive mind: a distillation content-task that merges recent archive
            # findings into the think tank wiki (see _check_schedules's distill sweep).
            'distill': bool(item.get('distill')),
            'distillSince': item.get('distillSince') or 0,
            # Phase E2b: a SPIKE's work-cycle time budget (ms). A spike has no
            # deliverable -- it completes when the budget elapses, landing a
            # findings artifact instead of a peer-reviewed story. Same value
            # the dispatch reads at 030:162 with a 600s cap: an operator card
            # without it falls back to the 120s TASK_CONTENT_TIMEOUT_S and
            # abandons code runs mid-work (the F841 CI-fix crews all died
            # claim->silence in 30-90s).
            'budgetMs': item.get('budgetMs') or None,
            # Deterministic report lane: the executor reads these local sources
            # itself instead of asking the model to choose a Library tool.
            'sourcePaths': item.get('sourcePaths') or None,
            'reportPath': item.get('reportPath') or None,
            # Phase E addendum: a peer-rejected fix returns to the original author.
            'assignedTo': item.get('assignedTo') or None,
            # Re-issue provenance (stale/credit-paused/unreachable sweeps
            # re-issue the same card): survives the round trip so the new task
            # traces to the original and dedup can see the link. Same class of
            # whitelist gap as 'distill'/'checklist'.
            'reissueOf': item.get('reissueOf') or None,
            # A scheduled item's feature marker (scheduled:<id>) must survive
            # the queue round trip: the failure breaker's sweep (165) only
            # counts refusal/abandonment/budget rows that carry it, and
            # assign_task already reads extra['feature']. Dropping it here
            # made every scheduled mint's churn invisible to the breaker --
            # the digest scan refused 33 times in 5 days and the streak
            # stayed at zero the whole while (ELI-5/6, 2026-12-16).
            'feature': item.get('feature') or None,
            # Orphan-reclaim attempt counter: the reclaim sweep increments
            # attempts on the OLD task and relies on reading it back off the
            # re-issued task to trip workItemMaxAttempts. Both whitelists here
            # and in _assign_due_item/assign_task silently dropped the field,
            # so every re-issue reset the counter to 0 and a deterministically
            # unworkable card (the [BUG] Felix terminal-gap family) re-minted
            # forever (2026-12-03).
            'attempts': int(item.get('attempts') or 0),
            # Credits-pause park counter (160__stale_work_step's escalating
            # backoff): survives the round trip so the backoff escalates
            # across reissue cycles instead of resetting each park.
            '_pauseParks': int(item.get('_pauseParks') or 0),
            # DEV-109: agents who already failed this card's walk (stuck
            # cancel, tracked by _requeue_unreachable_work). Assignment skips
            # them so a stranded body is never re-picked into the same wall.
            '_unreachableBy': list(item.get('_unreachableBy') or []),
            # Sprint rollover pin (a re-planned card's fresh owner) -- consumed
            # by _assign_due_item's pin logic, so it must survive the round trip.
            '_reassignedTo': item.get('_reassignedTo') or None,
            # An explicit lead/player pin: the named worker is the owner, so
            # _assign_due_item wakes them and waits rather than round-robins.
            'directedTo': bool(item.get('directedTo')),
            # Human-in-the-loop: a JIRA issue filed FOR the player (assignedTo
            # 'player') travels with its issueKey so the player task records its
            # provenance -- same class of whitelist as 'distill'/'checklist'.
            'issueKey': item.get('issueKey') or None,
            # Repo-generic work chain: the allowlisted GitHub repo this
            # card's change belongs to (operator, 2026-12-30) -- the coding
            # executor grants the github_repo work actions and points its
            # prompt at this repo when present.
            'githubRepo': item.get('githubRepo') or None,
            'requestId': item.get('requestId') or None,
            # Cards of one large request run in sequence (see _assign_due_item).
            'sequence': item.get('sequence'),
            'templateId': item.get('templateId') or None,
            # Phase E2d: an INCIDENT (bug) is pinned to the owning team's on-call
            # and pin-woken even though it carries no reviewOf.
            'incident': bool(item.get('incident')),
            # Theo routing: a spike the classifier could attribute
            # to a specific team is pinned to that team's on-call worker, same
            # pin-and-wake treatment as an incident -- see _assign_due_item.
            'directRoute': bool(item.get('directRoute')),
            # Gap: filing a story against a specific
            # team never meant it would be WORKED by that team -- assignment
            # (_assign_due_item) is think tank-wide round robin with zero team
            # awareness, only reviewer selection (_pick_reviewer_ids) ever
            # preferred same-team. teamId is the director id owning this item
            # (the queue-item-level analog of a backlogRequest's teamId), used
            # by _assign_due_item to PREFER that team the same soft way
            # _pick_reviewer_ids already does -- never a hard lock like an
            # incident's on-call pin, since a small think tank can't afford to
            # starve one team's queue while another sits idle.
            'teamId': item.get('teamId') or None,
            'sprintId': item.get('sprintId') or None,
            # Adversarial (winter) village: tags every card a side's director
            # files for the shared adversarial task, so completion detection
            # (serve._adversarial_village_tick) can tell when a side has
            # delivered. Same whitelist contract as 'distill'/'checklist'.
            'adversarialTaskId': item.get('adversarialTaskId') or None,
            # WS-14: a story pulled from the shared backlog keeps its provenance
            # -- the FEATURE it belongs to and the SHARED-BACKLOG item id it was
            # claimed from -- so the sprint digest and backlog board can read
            # completion back off the durable task mirror (same whitelist
            # contract as 'distill'/'checklist': silently dropping a field its
            # consumer needs breaks the pull loop).
            'featureId': item.get('featureId') or None,
            'backlogItemId': item.get('backlogItemId') or None,
            # Phase E: a pressoffice task may target a product (its build
            # releases the artifact) and carry optional pre-injected wiki pages.
            'productId': item.get('productId') or None,
            'wikiPageIds': list(item.get('wikiPageIds') or []),
            # Phase E addendum: a task may be a peer-approval review subtask (a
            # vote on a parent story) or a fix subtask (re-opening one). The
            # parent task id travels in `reviewOf`.
            'reviewOf': item.get('reviewOf') or None,
            # Pi Durable-style fork provenance: a delegated card is an
            # independent unit with its own id and checkpoint, linked to the
            # supervisor card that created it.
            'parentTaskId': item.get('parentTaskId') or None,
            'bestEffort': bool(item.get('bestEffort')),
            # Phase E3: the story's original author id (see reviewAuthorId on the
            # review-subtask creation) -- lets an actionable review pin the fix
            # back to the worker who built it.
            'reviewAuthorId': item.get('reviewAuthorId') or None,
            # CS329A takeaway #2: the review checklist -- code/jev/
            # human-typed requirement entries (see content.py's ensemble grading) --
            # must survive the queue round trip or the Python review path can't
            # grade per-requirement. Same class of gap as 'distill' below: a
            # whitelist that silently drops a field its consumer needs.
            'checklist': list(item.get('checklist') or []),
            # Ordered-pipeline marker (see _check_pipelines / add_pipeline): which
            # pipeline + step index this work item belongs to, so the strict-order
            # sweep can read completion back off the durable task mirror. Must
            # survive the round trip or _pipeline_step_task can never match the
            # step and the pipeline wedges on step 0 forever -- the exact same
            # class of whitelist gap 'distill'/'checklist' both hit.
            'pipelineStep': item.get('pipelineStep') or None,
            # Phase E3.6: a task's knowledge-base class. `changes_how_we_work`
            # marks the standing ceremonies whose WHOLE job is maintaining the
            # shared knowledge base (research crawl -> skill file, skill-review
            # curation, distillation -> wiki). Only THAT class carries a KB-write
            # mandate; ordinary deliverables are required to land a completion
            # NOTE (evidence of what was done) but never a KB write.
            'kbClass': item.get('kbClass') or None,
            # Standing scheduler (see _standing_task_sweep): the
            # standingTaskId this card was queued from, so a
            # standing task's completion can be read back off the
            # durable task mirror. Same whitelist contract as
            # 'distill'/'checklist': a field the consumer needs
            # must survive the queue round trip.
            'standingTaskId': item.get('standingTaskId') or None,
            # Dependency cascade (ripple re-review): the task A this card is
            # blocked on (issue['dependsOnTask'], filed via
            # request_block_dependency). When A is re-opened (player veto) the
            # 'done' dependents carry this onto their task so the cascade can
            # re-review them too.
            'dependsOn': item.get('dependsOn') or None,
            # Phase-plan provenance (see _resolve_breakdown): a phased
            # breakdown's card carries its phase label + execution index so
            # the assignment barrier can hold it until the previous phase is
            # done and the board can show the plan. Must survive the queue
            # round trip or a phased request silently degrades to ungated
            # parallel work -- the exact class of whitelist gap
            # 'distill'/'checklist'/'pipelineStep' all hit.
            'phase': item.get('phase') or None,
            'phaseIndex': item.get('phaseIndex'),
            # Bot Ops / shadow mode: a SHADOW work item does the work but changes
            # nothing -- on completion its outcome is captured to the append-only
            # state['shadowLedger'] draft instead of shipping (no peer gate, no
            # approvals/credits/completedDeliverables). Survives the queue round
            # trip so the real task knows it's a dry run (same whitelist contract
            # as 'distill'/'checklist').
            'shadow': bool(item.get('shadow')),
            # Item 4: the per-task spend ceiling (USD) + the refinement band
            # ('standard'/'generous') set during grooming survive the queue round
            # trip so the ASSIGNED task carries them (see assign_task). Same
            # whitelist contract as 'distill'/'checklist': silently dropping them
            # would leave the task without the budget the groomer judged it worth.
            'budgetUsd': item.get('budgetUsd') or None,
            'budgetBand': item.get('budgetBand') or None,
            # Bell-style spare-time lane: a MOONSHOT item is a protected
            # exploration lane -- never enters the peer gate (spikes are already
            # non-gated) and its failures are NOT mined into operator rules
            # (see _record_classified_failures). Explicit flag so the protection
            # is auditable, not implicit.
            'moonshot': bool(item.get('moonshot')),
            # Attention lane (build/reading/open/parking-lot): threads coexist
            # instead of one queue pulling. parking-lot cards are never auto-
            # assigned (see _is_parked / pick_next_due_index). Same whitelist
            # contract as 'distill'/'checklist': a lane silently dropped here
            # would let a parked card leak into assignment.
            'lane': normalize_lane(item.get('lane')),
            # Player-authored provenance: True only when the PLAYER wrote the
            # work text (player chat lane / player-filed JIRA issue), never an
            # agent. Rides the queue -> assignment -> task round trip (see
            # _assign_due_item / assign_task) so the JEV gate can tell a task
            # the player vetted from one an agent wrote (an agent-authored
            # story must not be able to manufacture its own work-context
            # bypass by naming a URL in its own text).
            'playerAuthored': bool(item.get('playerAuthored')),
            # A MEETING card's attendee list (concrete roster ids, resolved
            # at grooming -- see _resolve_meeting_attendees) and its
            # facilitator (the agent who convenes it and writes the minutes).
            # Both survive the queue round trip onto the real task (same
            # whitelist contract as 'distill'/'checklist': the meeting
            # executor reads task['attendees']/task['facilitatorId'] to
            # name the participants in the minutes it writes).
            'attendees': list(item.get('attendees') or []),
            'facilitatorId': item.get('facilitatorId') or None,
            # Collaboration layer (2026-12-10): a MANDATORY meeting proceeds
            # with who is able (busy/on-call agents dropped at the conflict
            # check); the flag must survive the queue round trip so the
            # task executor knows the meeting cannot be rescheduled for
            # absentees -- they read the transcript instead.
            'mandatory': bool(item.get('mandatory')),
            # Collaboration layer (2026-12-10): a meeting request carries a
            # DESCRIPTION -- the why/context (slice 3.5), distinct from the
            # facilitator's `instructions` (the execution agenda). Rides the
            # queue round trip so the card the agents see states the reason
            # for the meeting, not just the agenda.
            'description': (item.get('description') or '').strip() or None,
            # Slice 3.6: the meeting's SHARED SCREEN -- a repository path
            # every attendee is looking at during the meeting. The executor
            # reads it as source material and shows it in the prompt, so the
            # minutes discuss what is on the screen, not just the agenda.
            'screen': (item.get('screen') or '').strip() or None,
            # Slice 3.7: OPTIONAL attendees (attend only if able). Separate
            # from the REQUIRED `attendees` list; rides the queue round trip.
            'optionalAttendees': list(item.get('optionalAttendees') or []),
        }
        work_queue.append(work_contract.project('work_card', entry))
    return len(work_queue)


def queue_spike(state, title, room, budget_ms, now_ms=None, goal=None, instructions=None,
                project_label=None, moonshot=False, notBefore=None, assigned_to=None,
                lane=None, player_authored=False, budget_usd=None):
    """Phase E2b: enqueue a time-boxed SPIKE (taskType='spike'). A spike is an
    investigation with no committed deliverable: it's LOWEST priority (fills
    gaps, never blocks committed work), carries a hard `budgetMs` for the work
    cycle, and -- because nothing ships -- its completion does NOT open a peer
    gate (see _peer_gated_lane). Produces a findings artifact, not a release.
    `moonshot` marks a protected spare-time spike (see FREE_SPIKE_*): its
    failures are never mined into operator rules. `notBefore` (epoch ms) gates
    when the spike becomes assignable (spare-time work is deferred). Returns
    the new queue length, or None if the item was rejected (no room or title).
    Human-in-the-loop: `assigned_to='player'` hands the spike to the PLAYER
    instead of an agent -- the player completes it via the player task
    complete endpoint, and anything queued `depends_on_task` on it resumes the
    moment it ships (see _assign_player_task).
    `lane` (build/reading/open/parking-lot) rides the card so it can coexist
    with other threads instead of one queue pulling all the attention (see
    LANES).
    `budget_usd` is the model-spend ceiling (USD). Explicit positive wins over
    the spike type-default ($0.30 in _TASK_BUDGET_USD). Confirmed gap
    2026-10-13: a six-source comparison synthesis genuinely spends ~$0.40 in
    plan+execute+synthesize, so the default $0.30 ceiling made /api/chat
    refuse the final synthesis and the card closed empty with no report
    (task-333/335). A heavier investigation files an explicit ceiling here."""
    return queue_work(state, [{
        'title': title,
        'room': room,
        'instructions': instructions or (f'Spike: investigate and report on: {title}. '
                                          f'Explore the approach, run a short experiment, and '
                                          f'write up concrete findings. Time-boxed to ~{int((budget_ms or 60_000) / 1000)}s.'),
        'goal': goal,
        'projectLabel': project_label,
        'priority': WORK_PRIORITY['low'],
        'taskType': 'spike',
        'budgetMs': budget_ms or 60_000,
        'budgetUsd': budget_usd,
        'moonshot': bool(moonshot),
        'notBefore': notBefore,
        'assignedTo': assigned_to or None,
        'lane': lane,
        # Player-authored provenance: True only when the PLAYER filed this spike
        # (the player chat lane) -- see queue_work's whitelist comment.
        'playerAuthored': bool(player_authored),
    }])


def _meeting_conflict_check(state, facilitator_id, attendees, now_ms,
                            mandatory=False, optional_attendees=None):
    """Collaboration layer slice 3 (operator, 2026-12-10; rules of record in
    library/skills/collaboration-layer.md):

    1. Sprint-ceremony conflicts: an agent busy ONLY with sprint attendance
       (kind 'ceremony') must not be pulled away -- UNLESS more than one
       person attends the call (2+ attendees proceed regardless of sprint
       ceremonies). With a single ceremony-busy attendee, the meeting is
       deferred: the caller re-queues it later (notBefore bump).
    2. Mandatory meetings (scheduled items, time-sensitive matters) do NOT
       drag busy agents in: they proceed with who IS able; ceremony-busy
       and on-call attendees are dropped from the roster rather than the
       meeting being deferred.
    3. On-call agents are never pulled from the pager by an ordinary
       meeting: they are dropped from the attendee list (mandatory or not).
    4. Optional attendees (slice 3.7) attend only if able: a busy or
       on-call optional attendee is dropped (they read the transcript
       later) and NEVER triggers a defer or counts toward the 2+ quorum
       that lets a required attendee's ceremony conflict through. Only
       REQUIRED attendees drive the defer decision.

    Returns (action, final_required, final_optional):
      ('go', attendees, optional)      everyone able, proceed now
      ('go', trimmed, optional)        busy/on-call dropped as the rules
                                       dictate
      ('defer', attendees, optional)   solo REQUIRED ceremony-busy attendee
    `defer` leaves the decision to the caller -- queue_meeting's default is
    to queue anyway (backlog-time slots are advisory), while live meeting
    conveners use it to bump the slot."""
    now_ms = int(now_ms or time.time() * 1000)
    required = [a for a in list(attendees or []) if a]
    optional = [a for a in list(optional_attendees or [])
                if a and a != facilitator_id and a not in required]
    if mandatory:
        kept = []
        for aid in required:
            if aid == facilitator_id:
                kept.append(aid)  # the convenor is never dropped
                continue
            kinds = _agent_busy_kinds(state, aid, now_ms)
            if 'oncall' in kinds or 'ceremony' in kinds or 'task' in kinds:
                continue
            kept.append(aid)
        kept_opt = []
        for aid in optional:
            if not _agent_busy_kinds(state, aid, now_ms):
                kept_opt.append(aid)
        return 'go', kept, kept_opt
    # Ordinary meeting: on-call agents are dropped (rule 3) even when the
    # meeting would otherwise proceed; optional attendees attend only if
    # able (rule 4) -- any busy kind drops them.
    oncall_pulled = [aid for aid in required + optional
                     if aid != facilitator_id
                     and 'oncall' in _agent_busy_kinds(state, aid, now_ms)]
    required = [aid for aid in required if aid not in oncall_pulled]
    optional = [aid for aid in optional if aid not in oncall_pulled]
    kept_opt = [aid for aid in optional
                if not _agent_busy_kinds(state, aid, now_ms)]
    ceremony_busy = [aid for aid in required
                     if aid != facilitator_id
                     and _agent_busy_kinds(state, aid, now_ms) == {'ceremony'}]
    if required and len(required) <= 1 and ceremony_busy:
        # Solo REQUIRED attendee is ceremony-busy: reschedule (rule 1).
        return 'defer', required, optional
    return 'go', required, kept_opt


def queue_meeting(state, title, room, facilitator_id, attendees=None,
                  now_ms=None, goal=None, instructions=None,
                  project_label=None, notBefore=None, assigned_to=None,
                  lane=None, player_authored=False, budget_usd=None,
                  budget_ms=900_000, mandatory=False, description=None,
                  screen=None, optional_attendees=None):
    """Queue a deliberate MEETING card (taskType='meeting'): a
    conversation with a named facilitator and a resolved attendee
    list, held in a real room (pressoffice by default -- it has a
    door, so the facilitator can actually walk there). A meeting is a
    NON-GATED lane: nothing ships, so no peer gate opens; the
    facilitator's agent convenes the attendees, discusses the topic,
    and writes the minutes into the card's note (the completion
    artifact -- see _run_meeting_content). `attendees` is either a
    list of roster ids (kept as-is, invalid ids dropped at grooming)
    or a scope string ('team' = the owning team's people, 'all' =
    the whole think tank, 'pair' = facilitator + one teammate) --
    resolved to concrete ids by _resolve_meeting_attendees during
    backlog refinement, BEFORE the sprint starts. `facilitator_id`
    is the agent who convenes it; _assign_due_item PINS the card to
    them (waking them off-duty if needed) the same way an incident
    pins to the on-call. `budget_ms` defaults to a 15-minute box --
    the work cycle only needs to cover one minutes-writing call.

    Scheduler rules (collaboration layer slice 3, 2026-12-10): when
    `attendees` is a CONCRETE id list, `_meeting_conflict_check` applies
    the operator's calendar rules before the card is minted -- on-call
    attendees are dropped, a solo ceremony-busy attendee defers the
    meeting, and `mandatory=True` proceeds with whoever is able (busy
    agents dropped, they read the transcript later). Scope strings are
    resolved at grooming, so the check does not see them here.

    `title` is the meeting request's SUBJECT line; `description` is the
    request's DESCRIPTION (operator requirement, 2026-12-10: meeting
    requests carry a subject and a description) -- the why and the
    context behind the meeting, distinct from `instructions`, which
    stays the facilitator's execution agenda. The description rides
    the card -> task chain and the executor folds it into the agenda
    it convenes on.

    `screen` is the meeting's SHARED SCREEN (slice 3.6, the native answer
    to "agents share screens"): a repository path pinned on the card that
    every attendee is looking at during the meeting. The executor expands
    it as source material (same READ grounding as the agenda) and shows
    it in the prompt, so the discussion happens over what is on screen.

    `optional_attendees` (slice 3.7) are OPTIONAL attendees: they attend
    only if able. A busy or on-call optional attendee is dropped (they
    read the transcript later) and never triggers a defer or counts
    toward the 2+ quorum; REQUIRED attendees (the `attendees` list) keep
    rules 1-3. The split rides the card as `attendees` + `optionalAttendees`
    so the executor labels who was optional in the minutes."""
    if isinstance(attendees, (list, tuple)):
        action, final_attendees, final_optional = _meeting_conflict_check(
            state, facilitator_id, attendees, now_ms,
            mandatory=bool(mandatory), optional_attendees=optional_attendees)
        if action == 'defer':
            # Solo REQUIRED ceremony-busy attendee: do not convene now. The
            # caller (weekly queue sweep) re-attempts on a later pass.
            return None
        attendees = final_attendees
        optional_attendees = final_optional
    return queue_work(state, [{
        'title': title,
        'room': room,
        'instructions': instructions or (f'Meeting: {title}. '
                                         f'Convene the listed attendees, '
                                         f'discuss the topic, and write up '
                                         f'the minutes (topic, attendees, '
                                         f'discussion, decisions, action '
                                         f'items with owners) into the '
                                         f'card note.'),
        'goal': goal,
        'projectLabel': project_label,
        'priority': WORK_PRIORITY['low'],
        'taskType': 'meeting',
        'budgetMs': budget_ms,
        'budgetUsd': budget_usd,
        'attendees': list(attendees or []),
        'facilitatorId': facilitator_id or None,
        'notBefore': notBefore,
        'assignedTo': assigned_to or None,
        'lane': lane,
        # Collaboration layer (2026-12-10): a mandatory meeting (scheduled
        # item / time-sensitive matter) proceeds with who is able; busy
        # agents read the transcript later instead of being pulled away.
        'mandatory': bool(mandatory),
        # Meeting-request description (operator, 2026-12-10): the why and
        # context behind the meeting, distinct from `instructions` (the
        # facilitator's agenda). Rides the card -> task chain.
        'description': (description or '').strip() or None,
        # Slice 3.6: the meeting's shared screen (repo path everyone is
        # looking at). Rides the card -> task chain; the executor grounds
        # the discussion on it like agenda READ directives.
        'screen': (screen or '').strip() or None,
        # Slice 3.7: OPTIONAL attendees (attend only if able; never trigger
        # a defer, never count toward the 2+ quorum). Separate from the
        # REQUIRED `attendees` list so every existing reader stays intact.
        'optionalAttendees': [a for a in list(optional_attendees or [])
                              if a],
        # Player-authored provenance: True only when the PLAYER filed this
        # meeting (the player chat lane) -- see queue_work's whitelist
        # comment.
        'playerAuthored': bool(player_authored),
    }])


def queue_once(state, title, at_ms, room=None, instructions=None, task_type=None,
               goal=None, priority=None, project_label=None, depends_on_task=None,
               assigned_to=None, lane=None, force=False):
    """Queue a single work item to fire ONCE at an absolute wall-clock time
    (`at_ms`, epoch milliseconds). The item rides the same `notBefore` gate
    the rest of the queue already honors (see is_work_item_due): it sits in
    the work queue untouched until `at_ms`, then runs through the normal
    assign -> work -> complete lifecycle exactly once. `depends_on_task` (a
    task id) adds the dependency gate: even once `at_ms` passes, the item is
    NOT assigned until that task reaches 'done' (see _work_item_dependency_met)
    -- the composed "run X once the dependency lands" scheduling lane. Returns
    the queued work item dict, or None if rejected (no title, `at_ms` is
    not a positive future epoch-ms, or an OPEN twin with the same dedup key
    already exists -- anti-entropy; `force=True` is the operator bypass).
    Human-in-the-loop: `assigned_to='player'` hands the item to the PLAYER
    instead of an agent -- combined with `depends_on_task` this is the
    "give the player X once story T lands" lane (see _assign_player_task).
    `lane` (build/reading/open/parking-lot) rides the card so threads coexist
    (see LANES); `parking-lot` defers it with a bookmark -- never auto-assigned."""
    at_ms = int(at_ms or 0)
    if not title or at_ms <= 0:
        return None
    if _dedup_blocked(state, title, force=force):
        return None
    item = {
        'title': title,
        'room': room or None,
        'instructions': instructions or f'Handle this one-off request once: {title}',
        'notBefore': at_ms,
        'taskType': task_type or None,
        'goal': goal or None,
        'priority': normalize_priority(priority),
        'projectLabel': project_label or None,
        # The DAG edge list: a single task id or a list -- both forms
        # accepted, normalized here so the gate reads one shape.
        'dependsOn': (_normalize_dep_ids(depends_on_task) or None),
        'assignedTo': assigned_to or None,
        'lane': lane,
    }
    # queue_work re-runs the dedup gate on its own whitelist; carry the
    # operator's force decision through so a forced queue_once is not
    # silently dropped one layer down.
    queue_work(state, [{**item, 'force': bool(force)}])
    return item


def think_tank_has_work(state, now_ms):
    """Port of tasks.js thinkTankHasWork: a due queue item, or any agent currently
    task/handoff/pair/busy. A due item whose `dependsOn` dependency hasn't
    landed is NOT work yet -- it waits (no agent spend) until the dependency
    ships, same gate pick_next_due_index applies at assignment.
    Human-in-the-loop: a due PLAYER card (assignedTo 'player') counts as work
    too -- the idle gate must not short-circuit a pass that is supposed to
    deliver a card into the player's hands (see _assign_player_task)."""
    work_queue = state.get('workQueue') or []
    if any(is_work_item_due(item, now_ms) and _work_item_dependency_met(state, item)
           and not _is_parked(item)
           for item in work_queue):
        return True
    for a in (state.get('agents') or {}).values():
        if a and (a.get('task') or a.get('handoff') or a.get('pairWith') or a.get('busy')):
            return True
    return False


def _team_oncall_members(state, director_id):
    """The pool an owning team can draw an on-call from: the director's direct
    reports, minus the standing scrum master (who facilitates, not works -- the
    same exclusion `_team_member_count` applies). Admins are also excluded so the
    on-call is a real worker. Returns a list of agent ids in stable roster order."""
    scm = None
    for t in (state.get('teams') or []):
        if t.get('directorId') == director_id:
            scm = t.get('scrumMasterId')
            break
    members = _sim_direct_reports(state, director_id)
    roster = {d.get('id'): d for d in (state.get('agentRoster') or [])}
    pool = []
    for m in members:
        if m == scm:
            continue
        if (roster.get(m) or {}).get('isAdmin'):
            continue
        pool.append(m)
    return pool


def _oncall_order(state, director_id):
    """The persistent on-call rotation ORDER for director_id's team. Seeded from
    the derived roster order on first use; a backup who actually served a sprint
    is rotated to the END of this order at sprint close (_rotate_served_oncalls)
    so she does not get paged again next sprint before the rotation catches up.
    New hires are appended at the end (they start as backups); fired agents are
    dropped. Mutates state['_oncallOrder'] only on seed/reconcile."""
    orders = state.setdefault('_oncallOrder', {})
    order = orders.get(director_id)
    pool = _team_oncall_members(state, director_id)
    if not order:
        orders[director_id] = list(pool)
        return orders[director_id]
    alive = [a for a in order if a in (state.get('agents') or {})]
    for a in pool:
        if a not in alive:
            alive.append(a)
    orders[director_id] = alive
    return alive


def _rotate_served_oncalls(state, team_ids):
    """At sprint close: any on-call BACKUP who actually served this sprint's
    pages is rotated to the END of her team's on-call queue, so a backup who
    covered does not get paged again next sprint before the rotation catches up.
    Mutates state['_oncallOrder'] and clears state['_oncallServed'].
    A team is matched by its `id` or its director's id (the two keyings teams
    records use in the codebase); a sprint record's teamIds may carry either."""
    teams = {t.get('id'): t for t in (state.get('teams') or [])}
    served = state.get('_oncallServed') or {}
    orders = state.setdefault('_oncallOrder', {})
    for tid in team_ids or []:
        t = teams.get(tid)
        if t is None:
            t = next((x for x in (state.get('teams') or [])
                      if x.get('directorId') == tid), None)
        if not t:
            continue
        director_id = t.get('directorId') or t.get('id')
        if not director_id:
            continue
        for aid in served.get(director_id) or []:
            order = orders.get(director_id)
            if order and aid in order:
                order.remove(aid)
                order.append(aid)
        served[director_id] = []


def on_call_agent(state, director_id, sprint_id=None, now_ms=None):
    """Phase E2d: which agent on `director_id`'s team is on-call right now.
    Deterministic per-sprint rotation over the team's non-scrum-master, non-admin
    members -- derived from the persistent on-call ORDER (_oncall_order, seeded
    from roster order), so the same sprint id always hands back the same on-call
    across restarts and the order shifts across sprints. A backup who actually
    served a sprint is rotated to the end of the order at sprint close
    (_rotate_served_oncalls) rather than paged again next sprint.

    Within a rotation the pager prefers an AVAILABLE member (on-duty and not
    mid-work): if the primary is busy, the BACKUP is the next slot in rotation
    order and the second backup the slot after that -- so an on-call who is
    already working hands the pager to her backup instead of double-booking
    her. A question/incident NOT tied to a sprint has no natural advance point
    (the sprint counter is static), so the slot also shifts with the UTC day --
    the pager actually moves even on a sprint-less team.

    Deadfalls back to the primary slot when the whole team is unavailable, so
    the pin still names a concrete owner (assignment re-derives if it can and
    otherwise falls back to the team's best free worker).
    Returns an agent id or None if the team has no rousable members."""
    pool = _oncall_order(state, director_id)
    if not pool:
        return None
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    seed = sprint_id or 'default'
    # stable hash across restarts; fold in a running sprint counter so rotations
    # actually advance even if sprint ids were reused.
    counter = len([s for s in (state.get('sprints') or {}).values()
                   if s.get('teamIds') and director_id in s.get('teamIds')])
    h = 0
    for ch in str(seed):
        h = (h * 31 + ord(ch)) & 0xffffffff
    idx = (h + counter) % len(pool)
    if not sprint_id:
        # No sprint anchor (player question, unscheduled incident) -> shift the
        # slot by the UTC day so the pager moves even when a team's sprint list
        # is static. Still derived: a pure function of state + now_ms.
        idx = (idx + now_ms // 86400000) % len(pool)
    agents = state.get('agents') or {}
    def _available(aid):
        a = agents.get(aid)
        return bool(a) and not a.get('offDuty') and not a.get('busy') \
            and not a.get('task') and not a.get('pairWith')
    # Prefer an available member in ROTATION order: the primary slot, then its
    # backup (next slot), then the second backup (the one after that), ...
    chosen = None
    for i in range(len(pool)):
        cand = pool[(idx + i) % len(pool)]
        if _available(cand):
            chosen = cand
            break
    if chosen is None:
        chosen = pool[idx]
    # Track a BACKUP who actually served a sprint-anchored page, so the sprint-
    # close ceremony can rotate her to the end of the queue.
    if sprint_id and chosen != pool[idx]:
        served = state.setdefault('_oncallServed', {}).setdefault(director_id, [])
        if chosen not in served:
            served.append(chosen)
    return chosen


def queue_bug(state, product_id, title, now_ms=None, room=None, reported_by=None,
              sprint_id=None, instructions=None):
    """Phase E2d: file a BREAKAGE report (taskType='bug') for a product and route
    it to the owning team's current on-call agent as a pinned, high-priority,
    NON-GATED incident. product_id resolves to its owning team (product.teamId ->
    director_id) -> on_call_agent(...). Returns the new queue length, or None if
    the incident can't be routed (no owning team, no on-call, or the team already
    has an open bug -- the one-in-flight cap)."""
    products = state.get('products') or {}
    prod = products.get(product_id)
    if not prod:
        return None
    director_id = prod.get('teamId')
    if not director_id:
        return None
    oc = on_call_agent(state, director_id, sprint_id, now_ms)
    if not oc:
        return None
    # One-in-flight cap per owning team + product: a gutted on-call must not
    # accumulate incidents while a downstream team floods.
    for item in (state.get('workQueue') or []):
        if item.get('taskType') == 'bug' and item.get('productId') == product_id:
            return None
    for task in (state.get('tasks') or {}).values():
        if task.get('taskType') == 'bug' and task.get('productId') == product_id:
            return None
    # A broken product is software: the fix lands in Press Office (the only
    # room whose executor actually writes code), so the bug produces a real fix
    # artifact rather than a chore. Products carry no room field today.
    room = room or 'pressoffice'
    instructions = instructions or (f'INCIDENT: {title}. A downstream team reports '
                                    f'this product is broken. You are on-call. Fix it, '
                                    f'land the fix artifact, and close it. No peer review '
                                    f'needed -- this is incident response, not feature work.')
    return queue_work(state, [{
        'title': title,
        'room': room,
        'instructions': instructions,
        'goal': None,
        'projectLabel': None,
        'priority': WORK_PRIORITY['high'],
        'taskType': 'bug',
        'productId': product_id,
        'assignedTo': oc,
        'incident': True,
        'sprintId': sprint_id,
    }])


def _dependency_landed(state, task_id):
    """True when the dependency task `task_id` has reached 'done' in the durable
    task mirror. A dependency only 'lands' when a real done task exists under
    that id (old done tasks persist in state, so this stays true after
    completion). Absent / walking / working / needs_review -> not landed.
    Issue keys are accepted too: a block filed before grooming names the ISSUE
    (e.g. BEN-215), and the task that grooming later mints carries that
    issueKey -- without this bridge the pre-groom block can never land
    (live 2026-11-30: CAIRO-6 blocked on BEN-215)."""
    t = (state.get('tasks') or {}).get(task_id)
    if isinstance(t, dict) and t.get('status') == 'done':
        return True
    key = str(task_id or '')
    if key and not key.startswith('task-'):
        for t2 in (state.get('tasks') or {}).values():
            if (isinstance(t2, dict) and t2.get('status') == 'done'
                    and t2.get('issueKey') == key):
                return True
    # Restart survival (operator, 2026-12-29): the persisted blob holds only
    # LIVE tasks -- completed cards are split out into the archive table at
    # save time. On reload the in-memory tasks no longer contain the done
    # dependency, so an edge that pointed at it read absent forever and
    # stranded the dependent past any attempts cap (live: the [FORUM]
    # deer-flow card gated on the completed research card never fired across
    # two restarts). Fall back to the durable archive before giving up: the
    # same authority the stale-save guard merges from. Read under the archive
    # lock without copying; an id absent everywhere still reads not-landed.
    try:
        from serve import _TASK_ARCHIVE_LOCK, _task_archive_load_locked
        with _TASK_ARCHIVE_LOCK:
            archived = _task_archive_load_locked().get(task_id)
        if isinstance(archived, dict) and archived.get('status') == 'done':
            return True
    except Exception:
        pass
    return False


def _normalize_dep_ids(value):
    """The task DAG's edge list. The historic form is ONE task id (a
    chain); the DAG form is a LIST of task ids (fan-in joins: an item
    waits until EVERY predecessor lands). Accepts either, returns a
    de-duplicated, order-preserving list of non-empty ids."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    out = []
    for v in value:
        v = (v or '').strip() if isinstance(v, str) else ''
        if v and v not in out:
            out.append(v)
    return out


def _dependency_would_cycle(state, own_task_id, dep_ids):
    """True when adding the edges own_task_id -> dep_ids would close a
    directed cycle in the durable task graph (a task waiting directly or
    transitively on itself can never be dispatched -- a deadlock). Edges
    are read from the task mirror's 'dependsOn' (normalized, so historic
    single-id records participate too). Unknown ids are treated as
    acyclic: they may name tasks that do not exist yet."""
    deps = _normalize_dep_ids(dep_ids)
    if own_task_id and own_task_id in deps:
        return True
    tasks = state.get('tasks') or {}
    seen = set()
    stack = list(deps)
    while stack:
        tid = stack.pop()
        if tid == own_task_id:
            return True          # the walk came back to the new edge's owner
        if tid in seen:
            continue
        seen.add(tid)
        t = tasks.get(tid)
        if isinstance(t, dict):
            stack.extend(_normalize_dep_ids(t.get('dependsOn')))
    return False


def _prune_task_dep_cycles(state, own_task_id, dep_value):
    """The write-side cycle guard for the task DAG, at the only place a
    durable task edge is born (the task record in _inject). Drops
    self-edges, then drops dependency edges one at a time -- worst
    offender first -- until the remaining edge set closes no directed
    cycle. Returns the surviving list (possibly empty). A dropped edge is
    logged: a pruned join is still a scheduled card, a deadlock is not."""
    deps = _normalize_dep_ids(dep_value)
    deps = [d for d in deps if d != own_task_id]
    dropped = []
    while _dependency_would_cycle(state, own_task_id, deps) and deps:
        # Drop the LAST edge (the newest ask) -- first-added edges are the
        # senior intent; re-check after each drop.
        dropped.append(deps.pop())
    if dropped:
        print(f'[task-dag] pruned cyclic dependency edges for {own_task_id}: '
              f'{dropped} (kept {deps})', flush=True)
    return deps


def _work_item_dependency_met(state, item):
    """True when EVERY task id in the item's dependency edge list has
    landed ('done' in the durable mirror) -- join semantics, the DAG
    upgrade over the historic single-edge chain. An item with no
    dependency is always met. pick_next_due_index / think_tank_has_work
    use this to keep a gated card IN the queue (never assigned, never
    abandoned on the attempts cap) until its dependencies actually ship."""
    deps = _normalize_dep_ids(item.get('dependsOn'))
    if not deps:
        return True
    return all(_dependency_landed(state, dep) for dep in deps)


def _band_for_work_item(item):
    """Map a work item to the model band it would most likely use at call
    time. Code/review/qa tasks route to the coding band (deterministic in
    _resolve_model_tier); spikes and everything else land on low/mid/high
    via the Jev decision -- mid is the proxy since most general work ends
    there. Used only by the tier throttle; a wrong guess just means the
    item is held or admitted one band off, never lost."""
    tt = item.get('taskType') or 'code'
    if tt in ('3d', '3d-modeling'):
        return '3d'
    if tt in ('bounty', 'bug-bounty'):
        return 'bounty'
    if tt in ('code', 'review', 'qa'):
        return 'coding'
    return 'mid'


def _tier_value_boost(item, tier_ratios):
    """1 when the item's likely band is in a cheap-value window (today's
    score-per-dollar is well ABOVE the band's trailing median), else 0. Used
    only as an ordering tiebreak between the lane weight and the size estimate
    -- see pick_next_due_index. Never reorders across urgency (priority stays
    the first key) and never reorders across lanes. Neutral (0) when history
    is thin or no ratios are supplied."""
    if not tier_ratios:
        return 0
    ratio = tier_ratios.get(_band_for_work_item(item), 1.0)
    return 1 if ratio >= GOOD_VALUE_RATIO else 0


def _tier_throttled(item, tier_ratios, now_ms=None):
    """True when the item's likely band is in a contracted state (today's
    score-per-dollar is well below the band's trailing median) and the
    item is not exempt. Exemptions always admit regardless of tier
    economics: high/urgent priority, incidents, peer-review subtasks,
    sprint cards, scheduled one-offs (notBefore), and player cards.

    2026-12-03 dead-tank fix: a bad-value day is a reason to HOLD work for a
    while, not forever. When every actionable band is contracted, the
    throttle held the whole queue (five due cards) for 40+ minutes while
    the tick kept cycling and `think_tank_has_work` still reported work --
    an invisible idle tank. A card deferred on value grounds is admitted
    once it has waited THROTTLE_MAX_HOLD_MS, stamped on the queue item the
    first time it is held. Callers without now_ms keep the old unbounded
    behavior (tests/one-off checks)."""
    if not tier_ratios:
        return False
    if (item.get('priority') or WORK_PRIORITY['normal']) >= WORK_PRIORITY['high']:
        return False
    if item.get('incident') or item.get('reviewOf') or item.get('sprintId'):
        return False
    if item.get('notBefore') is not None:
        return False
    if (item.get('assignedTo') or '') == 'player':
        return False
    # Player/JIRA work and an explicit lead pin are commitments, not
    # price-elastic backlog. Never hold them on a bad tier-value day.
    if item.get('issueKey') or item.get('directedTo'):
        return False
    ratio = tier_ratios.get(_band_for_work_item(item), 1.0)
    if ratio >= TIER_THROTTLE_RATIO:
        return False
    if now_ms is None:
        return True
    # Bounded hold: stamp the first deferral, admit after the ceiling.
    first = item.get('_tierHeldAt')
    if not first:
        item['_tierHeldAt'] = now_ms
        return True
    return now_ms - int(first) < TIER_THROTTLE_MAX_HOLD_MS


# --- stigmergic trail field (2026-12-01) ------------------------------------
# Ants coordinate through traces: leave a mark, the next reader acts on it,
# marks evaporate. The work queue is the ground, and agent activity is the
# chemical trace. state['trails'] is the shared space: per-title hit counts
# reinforced by every logged action that mentions the card and decayed on a
# half-life. The score is a TIEBREAK between the lane weight and the size
# estimate -- recent traffic makes a card the next pick at equal priority,
# never across urgency or lanes. Fail-open everywhere: an unreadable log or a
# malformed field just leaves the plain ordering in place.
_TRAIL_REFRESH_S = 30.0


def _trail_halflife_s():
    """Operator-tunable evaporation half-life (seconds) from
    THINK_TANK_TRAIL_HALFLIFE_S; default 2h -- read at call time like the
    other env-backed sim constants so an .env/reload applies without a
    restart. Unreadable or non-positive values fall back to the default."""
    try:
        import serve as _serve
        value = float(_serve._load_env().get('THINK_TANK_TRAIL_HALFLIFE_S', '7200') or 7200)
        return value if value > 0 else 7200.0
    except Exception:
        return 7200.0
_TRAIL_ACTIONS = ('task_assigned', 'task_completed', 'work_item_abandoned',
                  'task_attempt_failed', 'request_block', 'task_completion_refused',
                  'content_grace_extended', 'help_signal', 'card_dedup_blocked',
                  'review_fix_suppressed', 'task_reopened')
_TRAIL_MAX = 8.0


def trail_strength(state, title):
    """The cached trail field's value for one card title: time-decayed hit
    count, 0.0 when nothing was recorded (or the field is missing/malformed).
    Read-only -- the scoring path never mutates state."""
    try:
        entry = ((state.get('trails') or {}).get('by') or {}).get(title)
        return float(entry.get('hits') or 0) if entry else 0.0
    except Exception:
        return 0.0


def trail_bucket(state, title):
    """The trail field as a small ordinal for the pick score tuple: bounded
    to 0..3 so one hot card can never outweigh more than a few quiet
    siblings. 0.0/no field -> 0; a None state never scores."""
    if not state:
        return 0
    try:
        return min(3, int(trail_strength(state, title)))
    except Exception:
        return 0


def trail_refresh(state, now_s=None):
    """Pull one refresh window of action_log rows into the shared trail field:
    reinforce every card title the log mentions (one card-relevant action =
    one ant passing over), decay existing hits on _TRAIL_HALFLIFE_S, and age
    the window cursor forward. Cached for _TRAIL_REFRESH_S, bounded to
    _TRAIL_MAX per card, and entirely fail-open -- a DB error leaves the
    previous field intact (the old 'since' cursor is NOT advanced past an
    unreadable window, so the next refresh retries the same rows)."""
    now_s = _ctime.time() if now_s is None else now_s
    field = state.get('trails')
    if not isinstance(field, dict):
        field = state['trails'] = {'since': 0.0, 'at': 0.0, 'by': {}}
    by = field.setdefault('by', {})
    if not isinstance(by, dict):
        by = field['by'] = {}
    if now_s - float(field.get('at') or 0) < _TRAIL_REFRESH_S:
        return field
    # Evaporation rate is computed from the PREVIOUS refresh time before the
    # cursor is stamped forward -- decay accumulates over the elapsed window.
    decay = 0.5 ** (max(0.0, now_s - float(field.get('at') or now_s)) / _trail_halflife_s())
    field['at'] = now_s
    try:
        import serve as _serve
        since = float(field.get('since') or 0)
        with _serve._db() as conn:
            if since <= 0:
                # Cold start (or a corrupted field): seed from the last hour
                # only -- a big backfill would front-load one card forever.
                rows = conn.execute(
                    'SELECT ts, details FROM action_log '
                    'WHERE ts > ? AND action IN (%s) ORDER BY ts DESC LIMIT 500'
                    % ','.join('?' * len(_TRAIL_ACTIONS)),
                    (now_s - 3600, *_TRAIL_ACTIONS)).fetchall()
                field['since'] = max((float(r[0]) for r in rows), default=now_s)
            else:
                rows = conn.execute(
                    'SELECT ts, details FROM action_log '
                    'WHERE ts > ? AND action IN (%s) ORDER BY ts DESC LIMIT 500'
                    % ','.join('?' * len(_TRAIL_ACTIONS)),
                    (since, *_TRAIL_ACTIONS)).fetchall()
                if rows:
                    field['since'] = max(float(r[0]) for r in rows)
    except Exception:
        return field  # fail-open: keep the last field, retry next refresh
    for _ts, raw in rows:
        title = None
        try:
            data = _cjson.loads(raw) if raw else None
            title = data.get('title') if isinstance(data, dict) else None
        except Exception:
            title = None
        if not title or not isinstance(title, str):
            continue
        entry = by.setdefault(title, {'hits': 0.0})
        entry['hits'] = min(_TRAIL_MAX, float(entry.get('hits') or 0) + 1.0)
    # Evaporation: every existing trace loses half its life over the
    # half-life window, refreshed cards included (they were reinforced on
    # top of the decayed base).
    for entry in by.values():
        try:
            entry['hits'] = min(_TRAIL_MAX, float(entry.get('hits') or 0) * decay)
        except Exception:
            entry['hits'] = 0.0
    # Prune fully evaporated traces so the field cannot grow without bound.
    for title in [t for t, e in by.items()
                  if not isinstance(e, dict) or float(e.get('hits') or 0) < 0.01]:
        by.pop(title, None)
    return field


def pick_next_due_index(work_queue, now_ms, exclude_items, state=None, tier_ratios=None):
    """Port of tasks.js _pickNextDueIndex: highest due priority wins; at EQUAL
    priority, the larger size estimate (L > M > S) starts first -- an L story
    needs more wall-time than an S story, so it is pulled ahead of same-priority
    siblings (effort is a tiebreak, never an urgency override). strict >
    preserves arrival order at equal priority + equal size; skip items in
    exclude_items (this call's attemptedThisCycle). When `state` is supplied
    (the live assignment loop), an item whose `dependsOn` dependency hasn't
    landed is skipped too -- a gated card waits for its dependency, never
    leaks into assignment. Returns index or -1.

    Stigmergic trail tiebreak (2026-12-01): between the tier boost and the
    size estimate sits a bounded 0..3 bucket from state['trails'] -- the
    per-title, time-decayed count of recent agent actions on the card (see
    trail_refresh / trail_strength). Traffic reinforces, time evaporates, and
    the bucket orders same-priority siblings the way ants order a trail:
    the busiest card is walked first.

    Attention lanes (see LANES): a `parking-lot` card is never auto-picked --
    it waits with a bookmark, so no booking pulls it in. The lane weight
    (build 3 / open 2 / reading 1 / none 0) breaks priority ties, never
    overrides urgency: urgent always beats normal regardless of lane. With
    `state`, a `reading` card is rate-limited to ONE active per room -- the
    slow lane moves one thread at a time, not a flood.

    Price-aware throttle: when `tier_ratios` is supplied (the live
    assignment loop computes it once per cycle), non-urgent items whose
    likely band is in a bad-value day are skipped -- see _tier_throttled --
    and items whose band is in a CHEAP-value window get a small ordering
    boost between the lane weight and the size estimate (see
    _tier_value_boost), so a good-value band's backlog is taken on more
    readily while the window is open. Callers that pass None (tests, one-off
    checks) get unthrottled, unboosted behavior, same as before."""
    best_index, best_score = -1, None
    for i, item in enumerate(work_queue):
        if not is_work_item_due(item, now_ms):
            continue
        # exclude_items is a Set of QUEUE-ITEM IDENTITIES (id(item)), not the
        # dicts themselves -- queue items are mutable dicts and unhashable.
        if exclude_items and id(item) in exclude_items:
            continue
        # Parking-lot: the bookmark lane. Skip on EVERY call (with or without
        # state) -- an auto-pick must never leak a parked card into assignment.
        if _is_parked(item):
            continue
        if state is not None and not _work_item_dependency_met(state, item):
            continue
        if state is not None and _reading_lane_busy(state, item):
            continue
        if tier_ratios and _tier_throttled(item, tier_ratios, now_ms):
            continue
        priority = item.get('priority', WORK_PRIORITY['normal'])
        lane_weight = LANE_WEIGHT.get(item.get('lane') or '', 0)
        # Stigmergic tiebreak (2026-12-01): recent agent traffic on the card's
        # title (the shared trail field, refreshed per tick) orders
        # same-priority siblings between the tier boost and the size estimate.
        # A card everyone keeps touching is the ground's strongest trace; a
        # card nobody reads evaporates to the back. Never crosses urgency,
        # priority, or lanes.
        trail = trail_bucket(state, item.get('title') or '')
        score = (priority, lane_weight, _tier_value_boost(item, tier_ratios),
                 trail, size_estimate_weight(item.get('sizeEstimate')))
        if best_score is None or score > best_score:
            best_score, best_index = score, i
    return best_index


def _reading_lane_busy(state, item):
    """The reading lane is rate-limited to one ACTIVE card per room -- a slow
    lane moves one chapter/paper thread at a time (see LANES). True when
    another reading-lane task is currently walking/working in the item's room,
    so a fresh reading card waits its turn instead of stacking on top."""
    if (item.get('lane') or '') != 'reading':
        return False
    room = item.get('room')
    for t in (state.get('tasks') or {}).values():
        if not isinstance(t, dict):
            continue
        if t.get('lane') != 'reading':
            continue
        if t.get('status') not in ('walking', 'working'):
            continue
        if room and t.get('room') != room:
            continue
        if t.get('id') == item.get('id'):
            continue
        return True
    return False


# ---------------------------------------------------------------------------
# Clarify router (player -> admin -> on-call -> KB-first -> completing agent).
# The player asks the tank about how completed work was done; we route to the
# owning team's current ON-CALL agent (whether they worked on it or not), who
# answers KNOWLEDGE-BASE-FIRST -- search the library for the product + question
# before ever reaching the completing agent. If the on-call genuinely cannot
# answer from the KB, the plan escalates to the completing agent. Pure/derived
# (no serve import, no model call): the caller performs the actual KB search +
# LLM call. Mirrors on_call_agent's derived-not-stored precedent.
# ---------------------------------------------------------------------------
def clarify_router_plan(state, product_id, question, sprint_id=None):
    """Resolve who should answer the player's clarifying question about a
    product's completed work. Returns a plan dict or None if nothing routable:

        {'onCall': agent_id,            # answers first (KB-first)
         'completing': agent_id|None,   # fallback if on-call can't answer
         'product': {...}               # the product record (may be {})
         'onCallFallback': bool         # True when the director answered in
                                        # the on-call's place (empty pool)
    }
    `completing` is the most recent agent who landed a deliverable matching the
    product name/alias -- derived from completedDeliverables. None on-call => no
    way to answer (nobody rousable on the owning team)."""
    products = state.get('products') or {}
    prod = products.get(product_id) or {}
    director_id = prod.get('teamId')
    oc = None
    fallback = False
    if director_id:
        oc = on_call_agent(state, director_id, sprint_id)
    if not oc and director_id:
        # Last resort: nobody on the owning team is rousable for the standing
        # rotation (e.g. a team of just an admin + scrum master). A PLAYER
        # question is worth the team's own director answering even though
        # admins never join the rotation -- admins don't do the work, but an
        # unanswered question is worse than an admin answer. Incident routing
        # keeps the stricter rule (queue_bug never falls back like this).
        director = (state.get('agents') or {}).get(director_id)
        if director and not director.get('offDuty'):
            oc = director_id
            fallback = True
    completing = _completing_agent_for_product(state, product_id, prod)
    return {
        'onCall': oc,
        'completing': completing,
        'product': prod,
        'onCallFallback': fallback,
    }


def _product_aliases(prod):
    """Terms a clarify question about `prod` should match against in the
    knowledge base + completing-agent history: the product id itself, its name,
    and any name keeps. Lowercased, minimal."""
    terms = set()
    pid = (prod.get('id') or '').strip()
    name = (prod.get('name') or '').strip()
    if pid:
        terms.add(pid.lower())
    if name:
        terms.add(name.lower())
    for keep in (prod.get('nameKeeps') or []):
        k = (keep or '').strip().lower()
        if k:
            terms.add(k)
    return terms


def _text_matches_any(text, terms):
    text = (text or '').lower()
    return any(t and t in text for t in terms)


def _completing_agent_for_product(state, product_id, prod=None):
    """Most recent agent who landed a completed deliverable associated with
    this product -- the completing agent a clarify can fall back to. Matches
    completedDeliverables entries whose title/room mentions the product id,
    name, or an alias; most recently graded (gradedAt) wins. Returns the agent
    id or None (nothing completed for it yet)."""
    prod = prod if prod is not None else (state.get('products') or {}).get(product_id)
    terms = _product_aliases(prod)
    if not terms:
        return None
    best, best_at = None, -1
    for d in (state.get('completedDeliverables') or []):
        title = (d.get('title') or '')
        room = (d.get('room') or '')
        if not _text_matches_any(f'{title} {room}', terms):
            continue
        at = d.get('gradedAt') or 0
        if at >= best_at:
            best_at, best = at, d.get('agentId')
    return best

def _dispatch_content_work(executor, state, agent_id, task, now):
    # Round-trace binding (C2, 2026-12-29): one trace per content dispatch
    # (the task round). The executor's tool loops JOIN this trace (the
    # tool-loop wrapper binds only when no ambient round exists), so every
    # receipt and action_log row of the round shares one identity. Each
    # dispatch runs on its own background thread, so the ambient trace
    # cannot leak across rounds.
    _trace_token = None
    try:
        from core.tool_trace import (mint_trace_id as _mint_trace_id,
                                     bind_round as _bind_round,
                                     unbind_round as _unbind_round)
        _trace_token = _bind_round(_mint_trace_id(), (task or {}).get('id'))
    except Exception:
        _trace_token = None
    try:
        return _dispatch_content_work_inner(executor, state, agent_id, task, now)
    finally:
        try:
            _unbind_round(_trace_token)
        except Exception:
            pass
