# Specialist-team model routing (operator, 2026-12-21).
#
# The operator scenario: specialized teams get the model tiers AS CONFIGURED;
# every other team gets only the GLM 5.3 Flash override. A task whose output
# does not meet expectation ESCALATES: from that moment the task's calls ride
# the configured tiers to completion.
#
# The specialist set changes over time, so it lives in a JSON file at the
# project root (world/specialist_teams.json), stat-guarded and re-read at most
# once per second -- the same hot-reload discipline as model_providers.json.
# A malformed file disables the feature entirely (a typo must never redirect
# paid traffic, same rule as _load_free_pool_config).
#
# Fail-open discipline: a call with NO stamped actor (operator console, JEV
# quorum, health loops, background sweeps) always gets the configured tiers --
# the same reading the free pool uses ("calls with no stamped actor are
# governed by the global switches only"). Only team-stamped work dials flash.
#
# sublow is deliberately EXEMPT from the override: the band's operator
# directive (2026-11-14) is "sublow never spends", and a flash-only team
# losing its sublow ceiling to upgrade the band would violate it. sublow
# keeps its free-only semantics for every team.
#
# Escalation triggers (operator-approved 2026-12-21; observed live in
# action_log the same day):
#   * ONE strike: quality_gate_reject, work_item_abandoned,
#     task_parked_gate_refused, task_completion_refused,
#     failed_work_requeued, content_run_abandoned, and the operator's
#     own manual flag (specialist_teams.json "escalate_tasks").
#   * TWO strikes: task_review_requeued -- one requeue is often
#     flash-reviewer noise (live 2026-12-21: one card was rejected 4x for
#     the same missing deliverable and then closed fine); two independent
#     requeues mean the flash loop is not converging.
#   * coaching_loop_escalated is deliberately NOT a trigger: its details
#     carry no task id (agent/title/room only), so it cannot be attributed.
# An escalated flag has no TTL and no de-escalation: the task rides the
# configured tiers to completion. The set survives restarts by seeding from
# action_log (last 7 days) at first use.
#
# The observer rides log_action itself (one dict-membership check per call)
# instead of hooking every sim event site, so new trigger actions can be
# added by editing one tuple.

import json as _specialist_json
import threading as _specialist_threading
import time as _specialist_time

_SPECIALIST_CONFIG_PATH = os.path.join(ROOT, 'specialist_teams.json')
_SPECIALIST_STAT_INTERVAL_S = 1.0
_specialist_cfg_cache = {'at': 0.0, 'mtime': None, 'cfg': None}
_specialist_lock = _specialist_threading.Lock()

# task_id -> escalation record. In-memory truth; seeded from action_log on
# first use so a restart does not silently demote escalated tasks back to
# flash.
_specialist_escalated = {}
_specialist_review_strikes = {}
_specialist_seeded = {'at': 0.0}

_ESCALATION_ONE_STRIKE = (
    'quality_gate_reject',
    'work_item_abandoned',
    'task_parked_gate_refused',
    'task_completion_refused',
    'failed_work_requeued',
    'content_run_abandoned',
)
_ESCALATION_TWO_STRIKES = ('task_review_requeued',)
_ESCALATION_SEED_WINDOW_S = 7 * 24 * 3600

_specialist_servable_cache = {'at': 0.0, 'slug': None, 'ok': False}
_specialist_pick_log = {}


def _specialist_config():
    """The parsed specialist_teams.json, or None when missing/malformed/
    disabled (fail-closed to the configured tiers). Re-read at most once per
    second; an operator edit lands within a second of the next call."""
    now = _specialist_time.time()
    try:
        mtime = os.path.getmtime(_SPECIALIST_CONFIG_PATH)
    except OSError:
        with _specialist_lock:
            _specialist_cfg_cache.update(at=now, mtime=None, cfg=None)
        return None
    with _specialist_lock:
        cached = _specialist_cfg_cache
        if (cached['cfg'] is not None and cached['mtime'] == mtime
                and now - cached['at'] <= _SPECIALIST_STAT_INTERVAL_S):
            return cached['cfg']
    try:
        with open(_SPECIALIST_CONFIG_PATH, encoding='utf-8') as fh:
            raw = _specialist_json.load(fh)
    except Exception:
        with _specialist_lock:
            _specialist_cfg_cache.update(at=now, mtime=None, cfg=None)
        return None
    if not isinstance(raw, dict) or raw.get('enabled') is False:
        parsed = None
    else:
        teams = raw.get('specialist_teams')
        flash = str(raw.get('flash_model') or '').strip()
        if not isinstance(teams, list) or not flash:
            # A missing flash model or a malformed team list must never
            # redirect traffic: the feature is off until the file is fixed.
            parsed = None
        else:
            parsed = {
                'specialist_teams': {str(t) for t in teams if isinstance(t, str) and t.strip()},
                'flash_model': flash,
                'escalate_tasks': [str(t) for t in (raw.get('escalate_tasks') or [])
                                   if isinstance(t, str) and t.strip()],
                'deescalate_tasks': [str(t) for t in (raw.get('deescalate_tasks') or [])
                                     if isinstance(t, str) and t.strip()],
                'comment': str(raw.get('comment') or ''),
            }
    with _specialist_lock:
        _specialist_cfg_cache.update(at=now, mtime=mtime, cfg=parsed)
    return parsed


def _specialist_seed_from_action_log():
    """Rebuild the escalation set from action_log so a restart does not
    demote previously escalated tasks back to flash. Runs once per process
    (and at most once per 10 min); a failed seed leaves the in-memory set
    as-is: worst case a restarted task dials flash again until its next
    trigger, never the reverse."""
    now = _specialist_time.time()
    with _specialist_lock:
        if now - _specialist_seeded['at'] < 600:
            return
        _specialist_seeded['at'] = now
    actions = tuple(_ESCALATION_ONE_STRIKE) + tuple(_ESCALATION_TWO_STRIKES)
    placeholders = ','.join('?' for _ in actions)
    try:
        with _db() as conn:
            rows = conn.execute(
                f'SELECT action, details FROM action_log '  # nosec B608 -- placeholders are parameterized '?'
                f'WHERE action IN ({placeholders}) AND ts > ?',
                tuple(actions) + (now - _ESCALATION_SEED_WINDOW_S,)).fetchall()
            # Seed idempotence (operator, 2026-12-21: the same card's
            # escalation thread was re-posted on every restart): a task
            # that ALREADY has a specialist_task_escalated row inside the
            # window is already escalated in the record -- seeding it
            # again only mints a duplicate row. Restore it to the
            # in-memory set silently instead.
            already = set()
            erows = conn.execute(
                "SELECT details FROM action_log WHERE action = "
                "'specialist_task_escalated' AND ts > ?",
                (now - _ESCALATION_SEED_WINDOW_S,)).fetchall()
            for edet, in erows:
                etid = _specialist_task_id_from_json(edet)
                if etid:
                    already.add(etid)
    except Exception:
        return
    strikes = {}
    for action, details_json in rows:
        tid = _specialist_task_id_from_json(details_json)
        if not tid:
            continue
        if tid in already:
            # Restore the flag to memory WITHOUT a new record row (the
            # existing specialist_task_escalated row is the record).
            with _specialist_lock:
                _specialist_escalated.setdefault(tid, {
                    'action': action, 'reason': 'seed-restore',
                    'at': now})
            continue
        if action in _ESCALATION_ONE_STRIKE:
            _specialist_mark_escalated(tid, action, 'seed')
        elif action in _ESCALATION_TWO_STRIKES:
            strikes[tid] = strikes.get(tid, 0) + 1
    for tid, count in strikes.items():
        if count >= 2:
            _specialist_mark_escalated(tid, 'task_review_requeued', 'seed')


def _specialist_task_id_from_json(details_json):
    """The task id inside an action_log details JSON blob. The live emitters
    use three key spellings (live 2026-12-21: quality_gate_reject ->
    'taskId', failed_work_requeued -> 'task', others 'taskId'); unknown
    shapes return None and are never guessed from nearby fields."""
    if not details_json:
        return None
    try:
        blob = _specialist_json.loads(details_json) if isinstance(details_json, str) else details_json
    except Exception:
        return None
    if not isinstance(blob, dict):
        return None
    for key in ('taskId', 'task', 'task_id'):
        value = blob.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _specialist_mark_escalated(task_id, action, reason):
    record = {'action': action, 'reason': reason, 'at': _specialist_time.time()}
    with _specialist_lock:
        if task_id in _specialist_escalated:
            return False
        _specialist_escalated[task_id] = record
    try:
        log_action('system', 'specialist_task_escalated',
                   {'taskId': task_id, 'trigger': action, 'reason': reason},
                   authorized=True)
    except Exception:
        pass
    return True


def _specialist_escalate(task_id, action, reason):
    """The escalation hook. Called from log_action's observer and from the
    operator's manual flag (specialist_teams.json). Idempotent per task."""
    if not task_id:
        return False
    _specialist_seed_from_action_log()
    return _specialist_mark_escalated(task_id, action, reason)


def _specialist_observe_action(agent_id, action, details):
    """Called from log_action for EVERY logged action. Cost is one tuple
    membership check for the overwhelming majority of calls; only trigger
    actions do JSON work."""
    if action in _ESCALATION_ONE_STRIKE:
        tid = _specialist_task_id_from_json(
            _specialist_json.dumps(details) if not isinstance(details, str) else details)
        if tid:
            _specialist_escalate(tid, action, 'log')
    elif action in _ESCALATION_TWO_STRIKES:
        tid = _specialist_task_id_from_json(
            _specialist_json.dumps(details) if not isinstance(details, str) else details)
        if not tid:
            return
        with _specialist_lock:
            _specialist_review_strikes[tid] = _specialist_review_strikes.get(tid, 0) + 1
            strikes = _specialist_review_strikes[tid]
        if strikes >= 2:
            _specialist_escalate(tid, action, 'log:second-requeue')


def _specialist_servable(slug):
    """True while the flash model has a live catalog listing. Cached 5 min:
    a delisted flash model must fall through to the configured tiers, never
    fail a dial. A failed catalog read FAILS OPEN (treat as servable) --
    the transport's own fallbacks still protect the call."""
    now = _specialist_time.time()
    with _specialist_lock:
        cached = _specialist_servable_cache
        if cached['slug'] == slug and now - cached['at'] < 300:
            return cached['ok']
    ok = True
    try:
        with _db() as conn:
            row = conn.execute('SELECT 1 FROM model_catalog WHERE model_id = ? LIMIT 1',
                               (slug,)).fetchone()
        ok = bool(row)
    except Exception:
        ok = True
    with _specialist_lock:
        _specialist_servable_cache.update(at=now, slug=slug, ok=ok)
    return ok


def _specialist_flash_pick(band):
    """The GLM 5.3 Flash slug for a flash-only team's non-escalated task,
    else None (the configured tiers serve). Order of checks matters and is
    deliberately cheap-first: an UNSTAMPED call returns before the config
    is even read (no team = not team work = configured tiers; this also
    keeps every non-specialist test suite and background sweep off the
    config and seed paths entirely). Then: an escalated task outranks the
    team default, a specialist team is never overridden, and sublow never
    spends."""
    try:
        # The TASK's own teamId is the ground truth for whose work this is
        # (the root-director walk puts almost the whole village under theo,
        # which would make every team a specialist). Fall back to the
        # agent's root-director team when the card carries no teamId.
        team = _FREE_POOL_TASK_TEAM.get() or _FREE_POOL_ACTOR_TEAM.get()
    except Exception:
        return None
    if not team:
        return None
    if str(band) == 'sublow':
        return None
    # Regional VP seats ride the configured tiers (operator directive
    # 2026-12-22): the bypass contextvar is set per dispatch by
    # _set_free_pool_actor when the acting agent holds a config-file VP
    # seat. Without this a VP's card carrying a non-specialist teamId
    # (e.g. an audit card minted to the failing team) would still dial
    # flash here before the tier lock was even consulted.
    try:
        import serve as _serve
        if _serve._VP_TIER_BYPASS.get():
            return None
    except Exception:
        pass
    cfg = _specialist_config()
    if not cfg:
        return None
    if team in cfg['specialist_teams']:
        return None
    try:
        task_id = _FREE_POOL_ACTOR_TASK.get()
    except Exception:
        task_id = None
    if task_id and task_id in _specialist_escalated:
        return None
    if cfg['escalate_tasks'] or cfg['deescalate_tasks']:
        # The operator's manual lists ride the 1s config reload: idempotent
        # application on every flash pick (escalate is a set add,
        # deescalate a pop -- empty lists are two no-ops).
        _specialist_apply_operator_lists(cfg)
        if task_id and task_id in _specialist_escalated:
            return None
    slug = cfg['flash_model']
    if not _specialist_servable(slug):
        return None
    # Attributability (2026-12-21 live test): the configured tiers can
    # legitimately pick the same slug, so an override dial must be
    # distinguishable in the record. Throttled to one print per team+band
    # per minute so a chatty team cannot flood the journal.
    key = f'{team}:{band}'
    now = _specialist_time.time()
    with _specialist_lock:
        if now - _specialist_pick_log.get(key, 0) > 60:
            _specialist_pick_log[key] = now
            should_log = True
        else:
            should_log = False
    if should_log:
        try:
            log_action('system', 'specialist_flash_pick',
                       {'team': team, 'band': band,
                        'taskId': task_id or '', 'slug': slug}, authorized=True)
        except Exception:
            pass
    return slug


def _specialist_apply_operator_lists(cfg=None):
    """Apply the operator's manual escalate/deescalate lists from the config
    file. A listed task id escalates immediately; a deescalate entry removes
    the flag (operator taste wins over logs). Re-application is idempotent:
    _specialist_escalate refuses a duplicate and the pop is a no-op."""
    if cfg is None:
        cfg = _specialist_config()
    if not cfg:
        return
    if not (cfg['escalate_tasks'] or cfg['deescalate_tasks']):
        return
    _specialist_seed_from_action_log()
    for tid in cfg['escalate_tasks']:
        _specialist_escalate(tid, 'operator', 'config:escalate_tasks')
    for tid in cfg['deescalate_tasks']:
        with _specialist_lock:
            _specialist_escalated.pop(tid, None)
            _specialist_review_strikes.pop(tid, None)
