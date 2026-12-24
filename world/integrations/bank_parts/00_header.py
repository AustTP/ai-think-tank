"""The Bank: the think tank's spend ledger and every budget gate.

Extracted from serve.py (see DESIGN.md "Budget Controls" and "The Bank").
The ledger (its own kv_spend row in SQLite) records every real model call's
cost by service; the functions here enforce the page-request / dollar-spend /
high-tier / Apify / Colab caps that every money-spending chokepoint consults
before a call goes out, and render the director-facing Bank view.

All serve.py state is reached through `_serve.X` at call time -- the same lazy
pattern sim.py and content.py use. Two reasons:

1. serve.py remains the source of truth for the env-derived constants
   (SPEND_CAP_USD, COLAB_MONTHLY_UNITS, APIFY_MONTHLY_BUDGET_USD, ...),
   which are defined later in serve.py than a top-level import could see.
2. A test patching `serve._spend_ledger_read` (or any other Bank name) on the
   serve module is honored by these functions, because every internal call
   also goes through `_serve.X`.

Imported back into serve.py as `from bank import ...`, so `serve._accrue_spend`
and friends stay the stable public surface the call sites and tests use.
"""

import datetime
import functools
import json
import threading
import time
import urllib.request

# Every accrual is a whole-ledger read/modify/write. Two concurrent model
# calls cannot both add their cost and keep both results, so the last writer
# silently loses the other's spend. Serialize the mutators. RLock because
# some accrual paths call another accrual helper.
_LEDGER_WRITE_LOCK = threading.RLock()


def _serialized_ledger(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _LEDGER_WRITE_LOCK:
            return fn(*args, **kwargs)
    return wrapper

# The default per-service budget when no product record pins a cap.
DEFAULT_BUDGET_CAP_USD = 50.0

# Reserved spend-ledger key carrying the spend-cap baseline (a float or a
# {period, baseline} record), excluded from every service view and from the
# cap's own total.
_SPEND_CAP_BASELINE_KEY = '__spend_cap_baseline__'
_RECEIPTS_LEDGER_KEY = '__receipts__'

# Brief cache for the live OpenRouter credits reconcile (a bank readout
# shouldn't always cost a network round-trip).
_OPENROUTER_CREDITS_CACHE = {'at': 0.0, 'data': None}
OPENROUTER_CREDITS_CACHE_TTL_S = 300


def _budget_cap_usd(service, products=None):
    """A service's fixed $ cap. A per-product cap (budgetCapUsd) on the product
    record wins when the service names a product; productIds and names both
    match. Everything else -- the __general__ / __player_ask__ / __jev__ lanes
    and any product without an explicit cap -- falls back to the default. The
    cumulative cap is the sum of each service's cap (its product cap if pinned
    else the default), which is the cleanest stand-in for "how much is the
    whole think tank allowed to spend before directors must re-budget."""
    import serve as _serve
    if not isinstance(service, str):
        return DEFAULT_BUDGET_CAP_USD
    if service == _serve.COLAB_LEDGER_KEY:
        # Compute-UNIT budget (not USD) -- the generic ledger row would
        # otherwise show the $ default cap against a units number. Constants
        # are defined later in serve.py; resolved at call time.
        return float(_serve.COLAB_MONTHLY_UNITS)
    if service == _serve.HIGH_TIER_LEDGER_KEY:
        # The high tier has its own monthly dollar cap; showing the generic
        # $50 default against the rollup bucket made a correctly-budgeted
        # high tier look over cap.
        return float(_serve.HIGH_TIER_MONTHLY_BUDGET_USD)
    products = products or []
    for p in products:
        if p.get('id') == service or p.get('name') == service:
            cap = p.get('budgetCapUsd')
            if isinstance(cap, (int, float)) and cap > 0:
                return float(cap)
            break
    return DEFAULT_BUDGET_CAP_USD


@_serialized_ledger
def _accrue_spend(service, cost, village_id=None, agent_id=None):
    """Accrue a single model call's cost to a service's ledger bucket. The whole
    point is that accrual happens exactly once per model call, at the choke
    point, so whatever the ledger shows is exactly what the think tank has spent.

    A VILLAGE dimension is accrued alongside: when `village_id` is given, the
    cost also lands in a `__village__/<village_id>` bucket so per-village spend
    is visible. That bucket is EXCLUDED from the shared monthly cap total (like
    per-task buckets) -- the cap still sums the flat service buckets, so adding
    a village rollup never double-counts or changes the shared-budget behavior.
    An AGENT dimension does the same when `agent_id` is given (`__agent__/<id>`,
    with its own per-day series so a per-agent monthly cap can be enforced).
    A call with no village_id (player, serve's own loopback, unknown agent)
    is accrued to the service bucket only."""
    import serve as _serve
    if not isinstance(cost, (int, float)) or not cost:
        return  # no usage.cost reported -- nothing to record
    cost = float(cost)
    try:
        # Read first: the first read replays older unapplied receipts, and a
        # new receipt must not be replayed by that same pass.
        ledger = _serve._spend_ledger_read()
    except Exception:
        return
    receipt_id = None
    try:
        receipt_id = _record_usage_receipt(
            service, cost, village_id=village_id, agent_id=agent_id)
    except Exception:
        pass  # receipt audit must never break a real call
    try:
        _apply_spend_buckets(ledger, service, cost, village_id, agent_id,
                             datetime.datetime.now(datetime.timezone.utc),
                             customer_id=(_pilot_customer_for_agent(agent_id)
                                          or _pilot_customer_for_village(village_id)))
        if receipt_id:
            ledger.setdefault(_RECEIPTS_LEDGER_KEY, {})[receipt_id] = f'{cost:.9f}'
            _trim_receipt_marker(ledger)
        _serve._spend_ledger_write(ledger)
        if receipt_id:
            _mark_usage_receipt_applied(receipt_id)
        # Spun-out village: queue this call for the parent's customer
        # ledger (105 flushes the batch over the heartbeat channel). The
        # village's own accrual above is unchanged and always first.
        if getattr(_serve, 'VILLAGE_MODE', False) \
                and getattr(_serve, 'PARENT_URL', ''):
            try:
                _serve._VILLAGE_SPEND_OUTBOX.append({
                    'service': str(service)[:64],
                    'cost': cost,
                    'agentId': str(agent_id or '')[:64],
                    'key': str(receipt_id or '')[:100],
                })
            except Exception:
                pass  # reporting is best-effort; accrual already landed
    except Exception:
        # Spend accounting must never take the think tank down: a failed read or
        # write just means this call's cost isn't reflected in the ledger.
        pass


def _prune_byday(series, today):
    """Drop byDay keys older than the retention horizon, in place. Every
    consumer reads at most the current month (the caps, gauges and customer
    budgets) plus a trailing 7-day burn window (forecast, morning report,
    research desk) -- 38 days worst case. 45 keeps a margin and turns the
    byDay series from an ever-growing blob into a bounded one (G7 slice 2).
    Month-level history stays in each bucket's byMonth series, so the
    funding forecast's multi-month averages are untouched. `used` totals
    are never touched."""
    try:
        import datetime as _dt
        d = _dt.date(int(today[:4]), int(today[5:7]), int(today[8:10]))
        cutoff = (d - _dt.timedelta(days=_SPEND_BYDAY_KEEP_DAYS)).isoformat()
    except Exception:
        return  # a malformed date never eats a series
    for k in [k for k in series if isinstance(k, str) and k < cutoff]:
        del series[k]


_SPEND_BYDAY_KEEP_DAYS = 45


def _apply_spend_buckets(ledger, service, cost, village_id, agent_id, now,
                         customer_id=None):
    """Mutate a ledger dict with one priced call. Pure; no DB access.
    A CUSTOMER dimension rides along when `customer_id` is given (a pilot
    customer's village): the cost also lands in `__customer__/<id>` (with its
    own byDay series like the agent rollup) so a per-customer monthly budget
    cap can be enforced. Resolved before this call by `_accrue_spend` via
    `_pilot_customer_for_village`; the receipts-replay path in 20_receipts
    resolves the same way (village -> customer via the parent's registry
    map), so a replayed call keeps its customer dimension too."""
    bucket = ledger.setdefault(service, {'used': 0.0, 'calls': 0})
    bucket['used'] = float(bucket.get('used', 0) or 0) + cost
    bucket['calls'] = int(bucket.get('calls', 0) or 0) + 1
    bucket['lastAt'] = now.isoformat()
    # Daily series for the burn-rate forecast. Keyed by UTC date so the
    # trailing-7-day rate stays cheap and monotonic across process restarts.
    series = bucket.setdefault('byDay', {})
    day = now.strftime('%Y-%m-%d')
    series[day] = float(series.get(day, 0) or 0) + cost
    _prune_byday(series, day)
    if village_id:
        vkey = _village_spend_key(village_id)
        vbucket = ledger.setdefault(vkey, {'used': 0.0, 'calls': 0})
        vbucket['used'] = float(vbucket.get('used', 0) or 0) + cost
        vbucket['calls'] = int(vbucket.get('calls', 0) or 0) + 1
        vbucket['lastAt'] = now.isoformat()
    if agent_id:
        akey = _agent_spend_key(agent_id)
        abucket = ledger.setdefault(akey, {'used': 0.0, 'calls': 0})
        abucket['used'] = float(abucket.get('used', 0) or 0) + cost
        abucket['calls'] = int(abucket.get('calls', 0) or 0) + 1
        abucket['lastAt'] = now.isoformat()
        aseries = abucket.setdefault('byDay', {})
        aseries[day] = float(aseries.get(day, 0) or 0) + cost
        _prune_byday(aseries, day)
    if customer_id:
        ckey = _customer_spend_key(customer_id)
        cbucket = ledger.setdefault(ckey, {'used': 0.0, 'calls': 0})
        cbucket['used'] = float(cbucket.get('used', 0) or 0) + cost
        cbucket['calls'] = int(cbucket.get('calls', 0) or 0) + 1
        cbucket['lastAt'] = now.isoformat()
        cseries = cbucket.setdefault('byDay', {})
        cseries[day] = float(cseries.get(day, 0) or 0) + cost
        _prune_byday(cseries, day)
    # A DIRECTOR dimension rides along on every agent call: the cost also
    # lands in `__director__/<director_id>` so each director's team burn
    # is visible at the bank and a per-director monthly ceiling can be
    # enforced. Unknown agents accrue to service/agent buckets only.
    # (2026-12-23: this block was nested inside `if customer_id:` by the
    # wave-1 edit -- every director rollup silently stopped accruing when
    # that deployed. Found by test_director_budget; the wave's own tests
    # missed the director dimension.)
    director_id = _director_of_agent(agent_id)
    if director_id:
        dkey = _director_spend_key(director_id)
        dbucket = ledger.setdefault(
            dkey, {'used': 0.0, 'calls': 0, 'byMonth': {}})
        dbucket['used'] = float(dbucket.get('used', 0) or 0) + cost
        dbucket['calls'] = int(dbucket.get('calls', 0) or 0) + 1
        dbucket['lastAt'] = now.isoformat()
        dseries = dbucket.setdefault('byMonth', {})
        dmonth = now.strftime('%Y-%m')
        dseries[dmonth] = float(dseries.get(dmonth, 0) or 0) + cost


def _village_spend_key(village_id):
    """The ledger bucket key for a village's rollup spend. Namespaced with a
    leading double-underscore so the shared cap (which excludes `__village__/*`
    like it excludes per-task keys) never double-counts it."""
    return f'__village__/{village_id}'


def _agent_spend_key(agent_id):
    """The ledger bucket key for an agent's rollup spend -- same namespacing
    rule as the village buckets: `__agent__/*` is excluded from the shared cap
    total so the per-agent rollup never double-counts the shared budget."""
    return f'__agent__/{agent_id}'


def _agent_spend_cap_exceeded(agent_id):
    """Per-agent MONTHLY spend-cap check, consulted at the model chokepoints
    that know who is spending (before the call goes out, same shape as the
    shared _think_tank_spend_cap_exceeded). Reads the agent's own
    `__agent__/<id>` byDay series for the current month. Disabled when
    AGENT_SPEND_CAP_USD is 0.
    Best-effort: an unknown agent, a read failure, or a missing bucket is never
    a false block."""
    import serve as _serve
    if not _serve.AGENT_SPEND_CAP_USD:
        return False
    if not agent_id:
        return False
    try:
        ledger = _serve._spend_ledger_read()
        bucket = ledger.get(_agent_spend_key(agent_id))
    except Exception:
        return False
    if not isinstance(bucket, dict):
        return False
    month = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m')
    series = bucket.get('byDay') or {}
    month_used = sum(float(v or 0) for k, v in series.items()
                     if isinstance(k, str) and k.startswith(month))
    return month_used >= float(_serve.AGENT_SPEND_CAP_USD)


# ---------------------------------------------------------------------------
# Per-director monthly budgets. The admin slices the tank's overall
# budget between directors (POST /api/budget/director); each slice is a
# hard monthly ceiling for that director's WHOLE team. Every model call
# an agent makes also accrues to a `__director__/<id>` rollup bucket
# (byMonth series, same shape as the high-tier bucket), so the bank
# teller sees each team's burn. A director who exhausts their slice
# pauses their own team's calls only -- other directors keep working --
# and asks the admin for a raise (POST /api/budget/request).
# ---------------------------------------------------------------------------


def _director_spend_key(director_id):
    """The ledger bucket key for a director's team rollup spend -- same
    namespacing rule as the agent/village buckets: `__director__/*` is
    excluded from the shared cap total so the per-director rollup never
    double-counts the shared budget."""
    return f'__director__/{director_id}'


def _director_budget_map():
    """The admin-set per-director monthly budgets from state:
    {director_id: usd}. An empty map means no director is capped."""
    import serve as _serve
    try:
        state = _serve.get_state_from_db() or {}
        budgets = state.get('directorBudgets')
    except Exception:
        return {}
    if not isinstance(budgets, dict):
        return {}
    out = {}
    for k, v in budgets.items():
        try:
            cap = float(v)
        except (TypeError, ValueError):
            continue
        if cap > 0:
            out[str(k)] = cap
    return out


def _director_of_agent(agent_id, state=None):
    """The director whose budget an agent's spend counts against.
    Roster workers carry a `director` pointer; a director (and the
    admin) has none, so their own spend answers to their OWN budget.
    An unknown agent answers to no one (never a false block)."""
    import serve as _serve
    if not agent_id:
        return None
    try:
        if state is None:
            # Roster-only lookup: skip the whole-archive merge (the copy-mode
            # read costs ~1.9s of deepcopy and runs on the event loop inside
            # the chat handler's spend accrual).
            state = _serve.get_state_from_db(archive_merge='none') or {}
    except Exception:
        return None
    for d in (state.get('agentRoster') or []):
        if isinstance(d, dict) and d.get('id') == agent_id:
            return d.get('director') or d.get('id')
    return None


def _director_spend_status(agent_id):
    """Per-director MONTHLY spend-cap status for the agent's director.
    Returns None when the director is not capped (feature off, no
    budget set, or the agent is unknown) -- never a false block.
    Otherwise {'directorId', 'cap', 'used'} with used >= cap."""
    import serve as _serve
    if not agent_id:
        return None
    try:
        state = _serve.get_state_from_db() or {}
    except Exception:
        return None
    budgets = state.get('directorBudgets')
    if not isinstance(budgets, dict) or not budgets:
        return None
    director_id = _director_of_agent(agent_id, state)
    if not director_id or director_id not in budgets:
        return None
    try:
        cap = float(budgets.get(director_id))
    except (TypeError, ValueError):
        return None
    if cap <= 0:
        return None
    try:
        ledger = _serve._spend_ledger_read()
        bucket = ledger.get(_director_spend_key(director_id))
    except Exception:
        return None
    if not isinstance(bucket, dict):
        return None
    month = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m')
    series = bucket.get('byMonth') or {}
    used = sum(float(v or 0) for k, v in series.items()
               if isinstance(k, str) and k.startswith(month))
    if used < cap:
        return None
    return {'directorId': director_id, 'cap': cap, 'used': used}


def _village_spend_view():
    """Per-village spend rollup from the ledger: {village_id: {'used': float,
    'calls': int}}. Reads only the `__village__/*` buckets -- the attribution
    dimension -- leaving the shared service buckets untouched."""
    import serve as _serve
    try:
        ledger = _serve._spend_ledger_read()
    except Exception:
        return {}
    out = {}
    prefix = '__village__/'
    for k, v in (ledger or {}).items():
        if k.startswith(prefix) and isinstance(v, dict):
            vid = k[len(prefix):]
            out[vid] = {'used': float(v.get('used', 0) or 0),
                        'calls': int(v.get('calls', 0) or 0)}
    return out


_RECEIPTS_REPLAYED = {'done': False}


# Per-task spend buckets live in their OWN table (G7 slice 2b, 2026-12-23):
# one row per task, so the unbounded class (6,544 `__task__/*` buckets had
# accumulated in the merged blob -- width, not depth) stops bloating the
# main ledger row and stale task history ages out by row. The main kv_spend
# row is task-free after the one-time boot migration. Retention: 60 days
# past a task's last accrual; the budget gate only reads live tasks and the
# provenance audit reads recent ones.
_TASK_SPEND_KEEP_DAYS = 60
_TASK_MIGRATED = {'done': False}


def _ensure_task_spend_table(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS kv_task_spend (
        task_id TEXT PRIMARY KEY,
        blob TEXT NOT NULL,
        updated_at REAL NOT NULL
    )''')


def _migrate_task_buckets():
    """One-time (per process boot): move `__task__/*` buckets out of the
    main kv_spend row into kv_task_spend, one row per task. Re-runs are
    no-ops: after the move the main row holds no task keys."""
    import serve as _serve
    with _serve._db() as conn:
        _ensure_task_spend_table(conn)
        row = conn.execute(
            'SELECT blob FROM kv_spend WHERE id = 1').fetchone()
        if not row:
            return
        ledger = json.loads(row[0]) or {}
        task_keys = [k for k in ledger if _is_task_spend_key(k)]
        if not task_keys:
            return
        now = time.time()
        for k in task_keys:
            conn.execute(
                'INSERT INTO kv_task_spend (task_id, blob, updated_at) '
                'VALUES (?, ?, ?) ON CONFLICT(task_id) DO UPDATE SET '
                'blob = excluded.blob, updated_at = excluded.updated_at',
                (k[len(_TASK_SPEND_PREFIX) + 1:], json.dumps(ledger[k]), now))
            del ledger[k]
        conn.execute(
            'INSERT INTO kv_spend (id, blob, updated_at) VALUES (1, ?, ?) '
            'ON CONFLICT(id) DO UPDATE SET blob = excluded.blob, '
            'updated_at = excluded.updated_at',
            (json.dumps(ledger), now))


def _evict_stale_task_buckets():
    """Drop task-spend rows whose last accrual is older than the retention
    horizon. The budget gate only reads live tasks; a task still running
    past 60 days re-creates its bucket on its next accrual (its ceiling
    enforcement restarts from 0 -- accepted: no task lane runs that long)."""
    import serve as _serve
    cutoff = time.time() - _TASK_SPEND_KEEP_DAYS * 86400
    with _serve._db() as conn:
        _ensure_task_spend_table(conn)
        conn.execute('DELETE FROM kv_task_spend WHERE updated_at < ?', (cutoff,))


def _ensure_task_spend_boot():
    """Run the task-bucket migration + eviction once per process. On a
    transient failure the flag stays unset and the next accounting call
    retries (same shape as the receipts-replay gate)."""
    if _TASK_MIGRATED['done']:
        return
    try:
        _migrate_task_buckets()
        _evict_stale_task_buckets()
        _TASK_MIGRATED['done'] = True
    except Exception:
        pass


def _spend_ledger_read():
    """Read the spend ledger from its own kv_spend row. Never the whole-think tank
    blob -- see the kv_spend DDL comment for why accounting is independent.

    The first read in a process replays any priced receipt that was recorded
    before an interrupted projection write. Task buckets (`__task__/*`) do
    NOT appear here: they live in their own per-task table (G7 slice 2b)
    and are read through `_task_spend_usage`. Every view that iterates the
    ledger excluded task keys anyway."""
    import serve as _serve
    if not _RECEIPTS_REPLAYED['done']:
        try:
            _replay_usage_receipts()
            _RECEIPTS_REPLAYED['done'] = True
            _ensure_task_spend_boot()
            # One-time boot sweep (G7 slice 2a, 2026-12-23): legacy byDay
            # series in buckets that no longer accrue would otherwise keep
            # their stale keys forever -- only accruing buckets prune
            # themselves on write. Today's date anchors the horizon.
            try:
                with _serve._db() as conn:
                    row = conn.execute(
                        'SELECT blob FROM kv_spend WHERE id = 1').fetchone()
                if row:
                    sweep = json.loads(row[0]) or {}
                    changed = False
                    for bucket in sweep.values():
                        if not isinstance(bucket, dict):
                            continue
                        series = bucket.get('byDay')
                        if isinstance(series, dict) and len(series) > _SPEND_BYDAY_KEEP_DAYS:
                            today = datetime.datetime.now(
                                datetime.timezone.utc).strftime('%Y-%m-%d')
                            _prune_byday(series, today)
                            changed = True
                    if changed:
                        _spend_ledger_write(sweep)
            except Exception:
                pass  # the sweep is hygiene, never a boot blocker
        except Exception:
            pass  # retry on the next read
    try:
        with _serve._db() as conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS kv_spend (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                blob TEXT NOT NULL,
                updated_at REAL NOT NULL
            )''')
            row = conn.execute('SELECT blob FROM kv_spend WHERE id = 1').fetchone()
            return json.loads(row[0]) if row else {}
    except Exception:
        return {}


def _spend_ledger_write(ledger):
    """Persist the ledger. Task keys (`__task__/*`) are routed to their own
    per-task table (G7 slice 2b) and stripped from the main row, so a stale
    whole-ledger write can neither resurrect task buckets into the main row
    nor lose fresher per-task rows: the upsert only touches the task ids
    PRESENT in this dict (live writers post-migration never carry task keys;
    tests seed buckets through this path)."""
    import serve as _serve
    task_keys = [k for k in ledger if _is_task_spend_key(k)]
    main = ledger
    now = time.time()
    if task_keys:
        main = {k: v for k, v in ledger.items() if not _is_task_spend_key(k)}
    with _serve._db() as conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS kv_spend (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            blob TEXT NOT NULL,
            updated_at REAL NOT NULL
        )''')
        _ensure_task_spend_table(conn)
        for k in task_keys:
            conn.execute(
                'INSERT INTO kv_task_spend (task_id, blob, updated_at) '
                'VALUES (?, ?, ?) ON CONFLICT(task_id) DO UPDATE SET '
                'blob = excluded.blob, updated_at = excluded.updated_at',
                (k[len(_TASK_SPEND_PREFIX) + 1:], json.dumps(ledger[k]), now))
        conn.execute(
            'INSERT INTO kv_spend (id, blob, updated_at) VALUES (1, ?, ?) '
            'ON CONFLICT(id) DO UPDATE SET blob = excluded.blob, updated_at = excluded.updated_at',
            (json.dumps(main), time.time()),
        )


# ---------------------------------------------------------------------------
# Per-task spend budget (Item 4). Every real model call a task makes accrues
# against a per-task ledger bucket (a reserved `__task__/<task_id>` key in the
# SAME kv_spend row), and the /api/chat handler (plus the spike lane's direct-
# completion helpers) refuses further calls for that task once the durable
# task's budgetUsd ceiling is crossed. The ceiling lives on the durable task
# record (state['tasks'][task_id]['budgetUsd'], stamped by sim.assign_task
# from the groomer's refinement band), so the gate and the sim never disagree
# about how much a task was worth. A task with no/zero budget or an unknown id
# is NEVER gated -- budget 0 is the explicit 'unbudgeted' opt-out. Per-task
# buckets are excluded from every service view and from the monthly spend
# cap's own total (they are an attribution aid, not a service).
# ---------------------------------------------------------------------------
_TASK_SPEND_PREFIX = '__task__'


def _task_spend_key(task_id):
    return f'{_TASK_SPEND_PREFIX}/{task_id}'


def _is_task_spend_key(key):
    return isinstance(key, str) and key.startswith(_TASK_SPEND_PREFIX + '/')


def _task_budget_spent(task_id):
    """(used, calls) accrued against a task's own ledger bucket, or (0.0, 0)
    when it has never spent anything. Best-effort read: a ledger failure is
    (0.0, 0), i.e. never refuses on its own. G7 slice 2b: the bucket lives
    in its own per-task row, so this read is O(1) and the migration runs
    here too (the gate can be a process's first accounting call)."""
    import serve as _serve
    if not task_id:
        return 0.0, 0
    _ensure_task_spend_boot()
    try:
        with _serve._db() as conn:
            _ensure_task_spend_table(conn)
            row = conn.execute(
                'SELECT blob FROM kv_task_spend WHERE task_id = ?',
                (str(task_id),)).fetchone()
        bucket = json.loads(row[0]) if row else {}
        used = float(bucket.get('used', 0) or 0)
        calls = int(bucket.get('calls', 0) or 0)
        return used, calls
    except Exception:
        return 0.0, 0


@_serialized_ledger
def _accrue_task_spend(task_id, cost):
    """Accrue one real model call's cost against a task's own ledger bucket.
    Best-effort exactly like _accrue_spend: an accounting failure must never
    break the call itself. G7 slice 2b: a per-task-row read-modify-write --
    the whole-ledger serialization is gone; the lock still serializes
    concurrent accruals of the same task."""
    import serve as _serve
    if not task_id or not isinstance(cost, (int, float)) or not cost:
        return
    cost = float(cost)
    try:
        with _serve._db() as conn:
            _ensure_task_spend_table(conn)
            row = conn.execute(
                'SELECT blob FROM kv_task_spend WHERE task_id = ?',
                (str(task_id),)).fetchone()
            bucket = json.loads(row[0]) if row else {'used': 0.0, 'calls': 0}
            bucket['used'] = float(bucket.get('used', 0) or 0) + cost
            bucket['calls'] = int(bucket.get('calls', 0) or 0) + 1
            bucket['lastAt'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
            conn.execute(
                'INSERT INTO kv_task_spend (task_id, blob, updated_at) '
                'VALUES (?, ?, ?) ON CONFLICT(task_id) DO UPDATE SET '
                'blob = excluded.blob, updated_at = excluded.updated_at',
                (str(task_id), json.dumps(bucket), time.time()))
    except Exception:
        pass


def _task_budget_exhausted(task_id):
    """True when `task_id` has consumed its whole per-task spend budget -- the
    predicate the /api/chat handler (and the spike lane's direct-completion
    helpers) consult BEFORE a model call goes out. Reads the ceiling from the
    DURABLE task record (state['tasks'][task_id]['budgetUsd'], the authoritative
    value sim.assign_task stamped) and the spent total from this task's ledger
    bucket, so the two can never disagree about where the money is. A task with
    no budget (absent / <= 0) or an unknown task id is NEVER gated. Best-effort:
    a state or ledger read failure returns False (never refuse on an accounting
    hiccup)."""
    import serve as _serve
    if not task_id:
        return False
    try:
        if _task_unpriced_blocked(task_id):
            return True
    except Exception:
        pass
    try:
        state = _serve.get_state_from_db()
        budget = (state or {}).get('tasks', {}).get(task_id, {}).get('budgetUsd') or 0
        if not isinstance(budget, (int, float)) or budget <= 0:
            return False
        spent, _calls = _task_budget_spent(task_id)
        return spent >= float(budget)
    except Exception:
        return False


def _spend_cap_period():
    """The current UTC month window for the spend cap, e.g. '2026-10'. The
    cap is a MONTHLY budget: at each month boundary the baseline rolls
    forward to the current ledger total, so only spend accrued WITHIN the
    current month counts against SPEND_CAP_USD. Rollover happens lazily on
    the first check of a new month, so there is no timer to drift or die
    with a restart."""
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m')


_ROLLUP_BUCKET_PREFIXES = ('__village__/', '__agent__/', '__director__/', '__provider__/', '__customer__/', '__receipts__')


def _is_tracked_service_bucket(key, value):
    """The membership test for the bucket set the monthly USD cap is
    measured against: every dollar-denominated service bucket and nothing
    else. COLAB_LEDGER_KEY carries Colab COMPUTE UNITS, not dollars -- it
    has its own budget gate (COLAB_MONTHLY_UNITS) and its own Bank row,
    so counting it here would trip the USD cap on a currency that isn't
    money (a single T4 run accruing ~4 units looked like $4 of spend and
    failed every classifier call closed). Per-task / per-village /
    per-agent / per-director buckets are attribution dimensions, excluded
    so they never double-count the shared budget. HIGH_TIER_LEDGER_KEY is
    also a dimension: the same high-tier call already lands in its service
    bucket, and counting the high-tier rollup again halved the effective
    cap."""
    import serve as _serve
    return (isinstance(value, dict)
            and key not in {_serve._SPEND_CAP_BASELINE_KEY,
                            _serve.COLAB_LEDGER_KEY,
                            _serve.HIGH_TIER_LEDGER_KEY}
            and not _is_task_spend_key(key)
            and not any(key.startswith(p) for p in _ROLLUP_BUCKET_PREFIXES))


def _spend_cap_tracked_total(ledger):
    """The sum the monthly USD cap is measured against: every tracked
    service bucket's lifetime `used`."""
    return sum(float(v.get('used') or 0) for k, v in (ledger or {}).items()
               if _is_tracked_service_bucket(k, v))


def _think_tank_spend_cap_exceeded():
    """Hard, absolute MONTHLY spend-cap check -- called at the top of EVERY
    real money-spending chokepoint (_call_openrouter_sync, _post_openrouter_raw,
    _call_openrouter_decision_sync), before any network call. Disabled
    (returns False) when SPEND_CAP_USD is explicitly 0. The baseline (a
    reserved key in the same ledger row) is per-month: on the first real check
    in a month the CURRENT total ledger spend is stored as that month's
    baseline, so spend from previous months is never counted -- only what
    accrues within the current month counts against the monthly budget. The
    rollover is lazy (first check of the new month) and the period rides the
    real ledger, so it survives restarts. Deliberately a plain function with
    no bypass/override path from inside the think tank -- see SPEND_CAP_USD's
    own comment for why."""
    import serve as _serve
    if not _serve.SPEND_CAP_USD:
        return False
    ledger = _serve._spend_ledger_read()
    total = _spend_cap_tracked_total(ledger)
    period = _serve._spend_cap_period()
    rec = ledger.get(_serve._SPEND_CAP_BASELINE_KEY)
    # Legacy migration: the old format stored a bare float (the baseline at
    # install time). Adopt it as this month's baseline so pre-existing
    # historical spend still never counts -- same guarantee, same month.
    if not isinstance(rec, dict):
        baseline = rec if isinstance(rec, (int, float)) else total
        ledger[_serve._SPEND_CAP_BASELINE_KEY] = {'period': period, 'baseline': baseline}
        _serve._spend_ledger_write(ledger)
        return False
    if rec.get('period') != period:
        # New month: roll the baseline forward to the current total so only
        # this month's accrual counts against the monthly budget.
        ledger[_serve._SPEND_CAP_BASELINE_KEY] = {'period': period, 'baseline': total}
        _serve._spend_ledger_write(ledger)
        return False
    baseline = rec.get('baseline')
    if not isinstance(baseline, (int, float)):
        ledger[_serve._SPEND_CAP_BASELINE_KEY] = {'period': period, 'baseline': total}
        _serve._spend_ledger_write(ledger)
        return False
    exceeded = (total - baseline) >= _serve.SPEND_CAP_USD
    _note_allowance_exhausted(
        'monthlySpend',
        f'Monthly USD spend cap reached (${_serve.SPEND_CAP_USD:.2f}/month)',
        f'Tracked spend this month: ${total - baseline:.2f}. Every paid '
        'chokepoint now refuses until next month (or raise SPEND_CAP_USD in '
        '.env and restart -- deliberately manual, no live reset).',
        exceeded)
    return exceeded


def _spend_cap_month_view():
    """Read-only month-to-date view of the shared USD spend cap: how much of
    THIS month's budget is burned, the cap itself, and whether the cap is
    hit. Runs _think_tank_spend_cap_exceeded() first so the lazy month
    rollover has stored a current baseline before it is read, then computes
    usage = tracked total - baseline. Pure read after that -- it never writes
    the ledger itself. Returns {'usage': float|None, 'cap': float, 'exceeded':
    bool}; usage is None when the cap is disabled (SPEND_CAP_USD == 0), since
    there is no month budget to report against."""
    import serve as _serve
    cap = float(_serve.SPEND_CAP_USD)
    if not cap:
        return {'usage': None, 'cap': 0.0, 'exceeded': False}
    exceeded = _think_tank_spend_cap_exceeded()
    try:
        ledger = _serve._spend_ledger_read() or {}
    except Exception:
        return {'usage': None, 'cap': cap, 'exceeded': exceeded}
    total = _spend_cap_tracked_total(ledger)
    rec = ledger.get(_serve._SPEND_CAP_BASELINE_KEY)
    baseline = rec.get('baseline') if isinstance(rec, dict) else None
    if not isinstance(baseline, (int, float)):
        baseline = total
    return {'usage': max(0.0, float(total) - float(baseline)), 'cap': cap, 'exceeded': exceeded}


def _service_month_to_date(ledger, service):
    """A service's spend accrued within the current UTC month: the sum of
    its ledger series entries keyed this month. Regular service buckets
    keep a byDay series ('YYYY-MM-DD'); the reserved vendor buckets
    (__high_tier__, __apify__, __colab_compute__) keep a byMonth series
    ('YYYY-MM'). A bucket with no series predates the series or is a lane
    that keeps none -- its month split is unknowable, so it reads as 0.0
    rather than guessing the whole `used` total is this month's."""
    import serve as _serve
    bucket = (ledger or {}).get(service)
    if not isinstance(bucket, dict):
        return 0.0
    month = _serve._spend_cap_period()
    total = 0.0
    for series in (bucket.get('byDay'), bucket.get('byMonth')):
        for k, v in (series or {}).items():
            if isinstance(k, str) and k.startswith(month):
                total += float(v or 0)
    return total


def _ledger_month_to_date(ledger):
    """The whole think tank's month-to-date USD spend: every tracked
    service bucket's this-month slice. Unlike the OpenRouter account's
    lifetime totals (totalCredits/totalUsage -- a deposited prepaid
    balance that never resets), this is the number that rolls over at
    each month boundary, and it is the slice the monthly SPEND_CAP_USD
    is measured against."""
    return round(sum(_service_month_to_date(ledger, k) for k, v in (ledger or {}).items()
                     if _is_tracked_service_bucket(k, v)), 6)


# Vendor lanes in the shared dollar ledger whose costs are NOT OpenRouter
# model spend: Treg (a separate scraping API) and Apify (its own actor
# account with its own monthly budget). The OpenRouter month-to-date
# gauge excludes them; the per-service Bank view still shows each one's
# own month-to-date.
_NON_OPENROUTER_LEDGER_KEYS = frozenset({'treg', '__straitly__'})


def _openrouter_month_to_date(ledger):
    """Month-to-date USD spent through the OpenRouter account: every
    tracked dollar lane except the non-OpenRouter vendor buckets. This is
    the monthly counterpart to the account's lifetime totalUsage -- the
    slice the operator sees "instead of all time" -- and it rolls over
    at each month boundary even though the deposited balance does not."""
    import serve as _serve
    excluded = _NON_OPENROUTER_LEDGER_KEYS | {_serve.APIFY_LEDGER_KEY}
    return round(sum(_service_month_to_date(ledger, svc)
                     for svc, v in (ledger or {}).items()
                     if svc not in excluded and _is_tracked_service_bucket(svc, v)), 6)


# ---------------------------------------------------------------------------
# Per-provider spend caps (operator, 2026-11-13). Each DIALING provider --
# whoever a model call is actually sent to -- gets its own monthly dollar
# cap from PROVIDER_SPEND_CAPS, enforced at that provider's transport, so
# one provider running dry never takes the whole tank down: the tier pick
# layer re-selects from a provider with spend left (refresh_model_tiers),
# and adding a provider is a registry entry + one cap constant, never new
# cap logic. The JEV decisions lane is deliberately NOT part of its
# transport provider's general cap: decisions are the tank's nervous
# system, so the `__jev__` lane carries its own smaller allowance
# (JEV_SPEND_CAP_USD) via the lane-cap check.
# ---------------------------------------------------------------------------

_PROVIDER_ROLLUP_PREFIX = '__provider__/'
_JEV_LEDGER_KEY = '__jev__'
# Machine-payments treasury (MPP, 2026-11-13): real per-call settlements to
# vendors that price through a payment rail. One bounded lane like JEV --
# monthly treasury cap in MPP_SPEND_CAP_USD, trip alert, no payments once
# exceeded. Empty cap = empty treasury = the rail stays inert.
_MPP_LEDGER_KEY = '__mpp__'


def _provider_spend_key(provider):
    """Ledger rollup key for one dialing provider's spend -- same
    namespacing rule as the village/agent/director rollups: excluded from
    every shared cap total so it never double-counts the dollars already
    sitting in the callers' service lanes."""
    return _PROVIDER_ROLLUP_PREFIX + str(provider)


@_serialized_ledger
def _accrue_provider_spend(provider, cost):
    """Roll one dialed call's cost into `__provider__/<name>`. Called by the
    transports once per priced POST (the layer that actually knows which
    vendor served), so per-provider caps read real money regardless of which
    caller lane the same dollar also landed in. Best-effort like every
    accrual."""
    import serve as _serve
    if not provider or not isinstance(cost, (int, float)) or not cost:
        return
    cost = float(cost)
    try:
        ledger = _serve._spend_ledger_read()
        bucket = ledger.setdefault(_provider_spend_key(provider),
                                   {'used': 0.0, 'calls': 0})
        bucket['used'] = float(bucket.get('used', 0) or 0) + cost
        bucket['calls'] = int(bucket.get('calls', 0) or 0) + 1
        bucket['lastAt'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        series = bucket.setdefault('byMonth', {})
        series[_spend_cap_period()] = float(series.get(_spend_cap_period(), 0) or 0) + cost
        _serve._spend_ledger_write(ledger)
    except Exception:
        pass


def _provider_month_used(ledger, provider):
    """Month-to-date USD dialed through ONE provider, from its rollup."""
    import serve as _serve
    bucket = (ledger or {}).get(_provider_spend_key(provider))
    if not isinstance(bucket, dict):
        return 0.0
    series = bucket.get('byMonth') or {}
    month = _serve._spend_cap_period()
    return round(sum(float(v or 0) for k, v in series.items()
                     if isinstance(k, str) and k.startswith(month)), 6)


def _provider_month_used_for_cap(ledger, provider):
    """The month-used number a provider's cap is measured against. The
    DEFAULT transport's provider (today OpenRouter) is special only because
    history predates per-provider rollups: its dollars sit directly in the
    callers' service lanes, so its usage is the tracked-lane estimate minus
    every OTHER provider's rollup and the decisions lane. Every other
    provider reads its own rollup -- clean, no subtraction chain. When
    OpenRouter is eventually ripped out, its entry simply leaves the
    registries and the next default transport takes this role."""
    import serve as _serve
    if provider == _serve.DEFAULT_DIALING_PROVIDER:
        total = _openrouter_month_to_date(ledger)
        total -= _service_month_to_date(ledger, _JEV_LEDGER_KEY)
        others = [p for p in _serve.DIALING_PROVIDERS if p != provider]
        for other in others:
            total -= _provider_month_used(ledger, other)
        return round(max(0.0, total), 6)
    return _provider_month_used(ledger, provider)


def _provider_spend_cap(provider):
    """A provider's monthly USD cap from its env constant
    (`<NAME>_SPEND_CAP_USD`, e.g. OPENROUTER_SPEND_CAP_USD), 0 = uncapped.
    Read through serve at call time so tests and operators can retune it
    without restarting the cap logic."""
    import serve as _serve
    env_name = f"{str(provider).upper().replace('-', '_')}_SPEND_CAP_USD"
    return float(getattr(_serve, env_name, 0) or 0)


# The shared model-router pool (operator, 2026-11-13): OpenRouter and
# Straitly draw from ONE monthly budget -- not a hard half each. Either
# router may spend the whole pool; the POOL is the binding constraint, and
# the per-provider caps are disaster brakes set at the same pool size.
def _model_pool_month_used(ledger):
    """Month-to-date spend across the dialing routers -- what the shared
    pool gate bounds. MPP settlements land in the same vendor rollups, so
    machine payments draw the pool like any other model spend."""
    import serve as _serve
    return round(sum(_provider_month_used_for_cap(ledger or {}, p)
                     for p in _serve.DIALING_PROVIDERS), 6)


def _model_pool_cap():
    import serve as _serve
    return float(getattr(_serve, 'MODEL_ROUTER_POOL_USD', 0) or 0)


def _model_pool_cap_exceeded():
    """The shared model budget: trips when BOTH routers' combined
    month-to-date spend reaches the pool. One trip alert, like every lane."""
    import serve as _serve
    cap = _model_pool_cap()
    if not cap:
        return False
    try:
        used = _model_pool_month_used(_serve._spend_ledger_read())
    except Exception:
        return False
    exceeded = used >= cap
    _note_allowance_exhausted(
        'modelPool',
        f'Model router pool exhausted (${cap:.2f}/month)',
        f'OpenRouter + Straitly spend this month: ${used:.2f}. The shared '
        'model budget is gone -- band calls fall back to the free pool '
        'until the month resets or MODEL_ROUTER_POOL_USD is raised.',
        exceeded)
    return exceeded


def _provider_cap_exceeded(provider):
    """One provider's monthly cap, consulted by that provider's transport
    BEFORE a paid call goes out. False when the cap is 0 (disabled) or a
    ledger read fails (never a false block). Tripping it fires one
    allowance alert; the tier pick layer then re-selects from a provider
    with spend left."""
    import serve as _serve
    cap = _provider_spend_cap(provider)
    if not cap:
        return False
    try:
        ledger = _serve._spend_ledger_read()
        used = _provider_month_used_for_cap(ledger, provider)
    except Exception:
        return False
    exceeded = used >= cap
    _note_allowance_exhausted(
        f'{provider}Spend',
        f'{provider} spend cap reached (${cap:.2f}/month)',
        f'{provider}-dialed spend this month: ${used:.2f}. New model work '
        're-picks tiers from providers with spend left. Raise '
        f'{env_name_of(provider)} in .env to restore.',
        exceeded)
    return exceeded


def env_name_of(provider):
    """The .env constant name for a provider's cap (single convention:
    uppercase provider id + _SPEND_CAP_USD)."""
    return f"{str(provider).upper().replace('-', '_')}_SPEND_CAP_USD"


# Lane caps: a NAMED LANE (a class of calls, whichever provider served it)
# can carry its own allowance on top of any provider cap. Two entries:
#   * __jev__ -- the tank's decisions model keeps working after the general
#     chat spend stops, on its own much smaller budget.
#   * __mpp__ -- the machine-payments treasury: per-call MPP settlements
#     answer to their own monthly cap and stop dead on trip.
_LANE_SPECS = {
    _JEV_LEDGER_KEY: {
        'cap_attr': 'JEV_SPEND_CAP_USD',
        'alert_key': 'jevSpend',
        'trip_title': 'JEV decisions spend cap reached (${cap:.2f}/month)',
        'trip_body': ('Decisions spend this month: ${used:.2f}. The failover '
                      'chain now serves decisions from the Colab/Laya standby '
                      'first, then the free pool. Raise JEV_SPEND_CAP_USD in '
                      '.env to restore the paid slugs.'),
    },
    _MPP_LEDGER_KEY: {
        'cap_attr': 'MPP_SPEND_CAP_USD',
        'alert_key': 'mppSpend',
        'trip_title': 'Machine payments treasury cap reached (${cap:.2f}/month)',
        'trip_body': ('Machine payments this month: ${used:.2f}. Every MPP '
                      'settlement is refused until the treasury resets or '
                      'MPP_SPEND_CAP_USD is raised in .env.'),
    },
}


def _lane_spend_cap(lane):
    import serve as _serve
    spec = _LANE_SPECS.get(lane)
    if not spec:
        return 0.0
    return float(getattr(_serve, spec['cap_attr'], None) or 0)


def _lane_cap_exceeded(lane):
    import serve as _serve
    cap = _lane_spend_cap(lane)
    if not cap:
        return False
    try:
        ledger = _serve._spend_ledger_read()
        used = _service_month_to_date(ledger, lane)
    except Exception:
        return False
    exceeded = used >= cap
    spec = _LANE_SPECS[lane]
    _note_allowance_exhausted(
        spec['alert_key'],
        spec['trip_title'].format(cap=cap),
        spec['trip_body'].format(used=used),
        exceeded)
    return exceeded


def _bank_budget_view(snapshot):
    """Snap the spend ledger + per-service caps into a director-facing view:
       used (lifetime record) / monthUsed (this month's slice) / cap / left /
       a forecast (trailing-7-day burn rate projected to when the cap is hit)
       for every service that has spent anything, plus a cumulative row across
       all services so directors can see the whole think tank and not exceed
       cumulatively. `over`, `left` and the forecast compare the MONTH slice
       against the cap -- every other cap in the ledger (SPEND_CAP_USD, agent
       caps, provider pools, JEV/MPP lanes, colab units) resets monthly, so a
       per-service cap that never reset kept a service 'over' forever after
       one overrun (spike, 2026-12-05). Pure read -- never mutates state.
       Forecast uses real wall-clock spend (real money, real calls). The ledger
       comes from its own kv_spend row; `snapshot` (the whole-think tank state)
       contributes only the product records the caps are read from."""
    import serve as _serve
    products = (snapshot.get('products') or {}).values() if isinstance(snapshot.get('products'), dict) \
        else (snapshot.get('products') or [])
    products = list(products)
    # Ledger keys that name a product (ids and names may both carry spaces)
    # stay service rows even under the legacy-title space heuristic below.
    product_keys = {p.get('id') or p.get('name') for p in products
                    if isinstance(p, dict) and (p.get('id') or p.get('name'))}
    services = {}
    ledger = _serve._spend_ledger_read() or {}
    for svc, bucket in ledger.items():
        if svc == _serve._SPEND_CAP_BASELINE_KEY or _is_task_spend_key(svc) \
                or any(svc.startswith(p) for p in _ROLLUP_BUCKET_PREFIXES) \
                or not isinstance(bucket, dict):
            continue  # reserved keys + rollup dimensions are not service buckets
        if ' ' in svc and svc not in product_keys:
            # Legacy per-task buckets were keyed by the task TITLE before
            # tasks moved to the __task__/<id> prefix (_is_task_spend_key
            # can't see them), so ~170 dead task rows each carried a
            # phantom $50 default cap and the over-cap alert read
            # "$91.19 of $9,010.00" (observed 2026-12-04). Real service
            # names have no spaces; a product's name may, and wins.
            continue
        used = float(bucket.get('used', 0) or 0)
        cap = _serve._budget_cap_usd(svc, products)
        # A zero/unset cap means NO cap (e.g. __colab_compute__ with
        # COLAB_MONTHLY_UNITS unset on the free tier): the service is never
        # "over", has no left/no forecast, and contributes nothing to the
        # cumulative cap. This mirrors _colab_budget_exceeded, which also
        # fails open when no operator cap is set.
        uncapped = cap <= 0
        mtd = _service_month_to_date(ledger, svc)
        service_row = {
            'service': svc,
            'used': round(used, 6),
            'monthUsed': round(mtd, 6),
            'cap': cap,
            'left': None if uncapped else round(max(0.0, cap - mtd), 6),
            'over': False if uncapped else mtd > cap,
            'calls': int(bucket.get('calls', 0) or 0),
            'lastAt': bucket.get('lastAt'),
            'burnPerDay': 0.0,
            'daysLeft': None,
        }
        if not uncapped:
            service_row['burnPerDay'], service_row['daysLeft'] = \
                _serve._forecast(bucket, cap, used=mtd)
        services[svc] = service_row
    # A director-set budget (e.g. DigitalOcean's
    # $25/mo cap) should be visible to a teller from the moment it's set, not
    # only after the service's first real charge lands in the ledger -- a cap
    # nobody can see until it's already being spent against isn't much of a
    # budget. Seed a zero-usage row for any product that names an explicit cap
    # and hasn't accrued anything yet.
    for p in products:
        svc = p.get('id') or p.get('name')
        cap = p.get('budgetCapUsd')
        if not svc or svc in services or not isinstance(cap, (int, float)) or cap <= 0:
            continue
        services[svc] = {
            'service': svc, 'used': 0.0, 'monthUsed': 0.0, 'cap': float(cap),
            'left': float(cap),
            'over': False, 'calls': 0, 'lastAt': None,
            'burnPerDay': 0.0, 'daysLeft': None,
        }
    # Apify FREE-plan monthly budget: same "visible from day
    # one" rule -- the $5/month cap is real (enforced by the plan, not just a
    # think tank convention), so it belongs in the Bank even before the first
    # actor run accrues anything. Only when the account is actually configured
    # (APIFY_API_KEY) AND the budget is enabled (APIFY_MONTHLY_BUDGET_USD > 0)
    # -- a clone without an Apify account sees no phantom row, mirroring how
    # the OpenRouter reconcile line is omitted without a key.
    if _serve.APIFY_API_KEY and _serve.APIFY_MONTHLY_BUDGET_USD > 0 \
            and _serve.APIFY_LEDGER_KEY not in services:
        services[_serve.APIFY_LEDGER_KEY] = {
            'service': _serve.APIFY_LEDGER_KEY,
            'used': 0.0, 'monthUsed': 0.0, 'cap': float(_serve.APIFY_MONTHLY_BUDGET_USD),
            'left': float(_serve.APIFY_MONTHLY_BUDGET_USD), 'over': False,
            'calls': 0, 'lastAt': None, 'burnPerDay': 0.0, 'daysLeft': None,
        }
    # Colab agent compute: same "visible from day one" rule -- a
    # GPU session burns the account's compute units fast, so the cap belongs
    # in the Bank before the first run_on_colab run. Shown only when the
    # colab CLI actually exists on this machine (the think tank's lever) and the
    # budget is enabled (>0); a clone without the CLI sees no phantom row.
    if _serve.COLAB_CLI_AVAILABLE and _serve.COLAB_MONTHLY_UNITS > 0 \
            and _serve.COLAB_LEDGER_KEY not in services:
        _used = _serve._colab_spend_this_month()
        _usage = _serve._colab_account_usage()
        services[_serve.COLAB_LEDGER_KEY] = {
            'service': _serve.COLAB_LEDGER_KEY,
            'used': round(_used, 3), 'monthUsed': round(_used, 3),
            'cap': float(_serve.COLAB_MONTHLY_UNITS),
            'left': round(max(0.0, _serve.COLAB_MONTHLY_UNITS - _used), 3),
            'over': _used > _serve.COLAB_MONTHLY_UNITS,
            'calls': 0, 'lastAt': None, 'burnPerDay': 0.0, 'daysLeft': None,
            'balance_units': None if _usage is None else round(_usage['balance'], 3),
        }
    return services


def _forecast(bucket, cap, used=None):
    """Return (daily_burn, days_until_cap_at_that_rate). daily burn is the last
    7 UTC days' spend / the number of days actually present in that window (not
    a hard 7 -- a fresh ledger with two days of spend is burning fast, and
    dividing by 7 would hide it); daysLeft is None when there's no signal (no
    series, zero burn, or already over -- you're not forecasting your way out
    of an overrun, you're re-budgeting). `used` is the depletion basis for the
    over/left arithmetic: the Bank view passes the month-to-date slice so the
    forecast resets with the monthly cap, while a caller without a month split
    keeps the bucket's lifetime total. Cheap integer-date bucketing, no
    timezone wrangling: days older than 7 fall out of a rolling window
    naturally."""
    used = float(bucket.get('used', 0) or 0) if used is None else float(used)
    by_day = bucket.get('byDay') or {}
    if not by_day or used <= 0:
        return 0.0, None
    today = datetime.datetime.now(datetime.timezone.utc).date()
    window = 0.0
    days_present = 0
    for day_str, amt in by_day.items():
        try:
            day = datetime.date.fromisoformat(day_str)
        except (ValueError, TypeError):
            continue
        if (today - day).days <= 7:
            window += float(amt or 0)
            days_present += 1
    if not days_present:
        return 0.0, None
    burn = window / days_present
    if burn <= 0 or used >= cap:
        return round(burn, 6), None
    left = cap - used
    return round(burn, 6), max(0.0, left / burn)


def _openrouter_account_credits():
    """Live GET https://openrouter.ai/api/v1/credits -- real total_credits
    (purchased) and total_usage (spent), account-wide (not the think tank's own
    per-service ledger). Returns None on any failure (no key, network, bad
    response) so the Bank teller can fail closed and just omit this line
    rather than ever showing stale or fabricated numbers."""
    import serve as _serve
    if not _serve.OPENROUTER_API_KEY:
        return None
    now = time.time()
    cached = _serve._OPENROUTER_CREDITS_CACHE
    if cached['data'] is not None and (now - cached['at']) < _serve.OPENROUTER_CREDITS_CACHE_TTL_S:
        return cached['data']
    try:
        req = urllib.request.Request(
            'https://openrouter.ai/api/v1/credits',
            headers={'Authorization': f'Bearer {_serve.OPENROUTER_API_KEY}'})
        with urllib.request.urlopen(req, timeout=10) as resp:  # nosec B310 -- fixed OpenRouter API host
            data = json.loads(resp.read().decode('utf-8', errors='replace')).get('data') or {}
        total_credits = float(data.get('total_credits') or 0)
        total_usage = float(data.get('total_usage') or 0)
        result = {'totalCredits': total_credits, 'totalUsage': total_usage,
                  'remaining': max(0.0, total_credits - total_usage)}
        cached['at'] = now
        cached['data'] = result
        return result
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Page-request budget: the think tank has a MONTHLY allowance of EXTERNAL page
# requests -- each browse_page fetch (/api/browse) and each search_web call
# (Tavily) counts as ONE request. A count-based quota, not a dollar cap: 1000
# free page requests/month (set PAGE_REQUEST_MONTHLY_BUDGET in .env; 0/unset
# disables). Enforced at the two chokepoints so a runaway research request
# can't blow the month. Rollover: a fresh calendar month resets the counter.
# Constants (PAGE_REQUEST_MONTHLY_BUDGET, PAGE_REQUEST_LEDGER_KEY,
# PAGE_REQUEST_BUDGET_START_KEY) live in serve.py; read through _serve at call
# time so a test patching serve.PAGE_REQUEST_MONTHLY_BUDGET is honored.
# ---------------------------------------------------------------------------


def _page_budget_ledger_read():
    """Read the page-request ledger from its own kv_pagebudget row (independent
    of the whole-think tank blob -- same accounting-isolation reason as kv_spend)."""
    import serve as _serve
    try:
        with _serve._db() as conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS kv_pagebudget (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                blob TEXT NOT NULL,
                updated_at REAL NOT NULL
            )''')
            row = conn.execute('SELECT blob FROM kv_pagebudget WHERE id = 1').fetchone()
            return json.loads(row[0]) if row else {}
    except Exception:
        return {}


def _page_budget_ledger_write(ledger):
    import serve as _serve
    try:
        with _serve._db() as conn:
            conn.execute(
                'INSERT INTO kv_pagebudget (id, blob, updated_at) VALUES (1, ?, ?) '
                'ON CONFLICT(id) DO UPDATE SET blob = excluded.blob, updated_at = excluded.updated_at',
                (json.dumps(ledger), time.time()),
            )
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Daily external-API quotas (2026-11-01). The URL-reputation sources the
# gates consult (world/url_trust.py) are free-tier services with hard daily
# and per-minute limits, so their usage gets its own count-based ledger --
# the SAME kv_pagebudget row as the page-request budget (one isolated quota
# row; month keys '2026-11' and day keys '2026-11-02' coexist by shape),
# keyed by UTC DAY because these quotas reset daily, not monthly:
#   virustotal    free tier: 500 lookups/day, 4/min -> the cap defaults to
#                 400 (a margin under 500), and the gate enforces a 15s
#                 minimum spacing between real calls (4/min).
#   safebrowsing  free tier: ~10k queries/day -> cap default 10000.
# Caps are VIRUSTOTAL_DAILY_BUDGET / SAFEBROWSING_DAILY_BUDGET in .env
# (0 = unlimited); the constants live in the url-trust serve part and are
# read through _serve at call time, like every other cap. Exhaustion
# DEGRADES the score (the source is skipped and the verdict notes it) --
# a quota is never allowed to block a URL gate.
# ---------------------------------------------------------------------------


def _quota_day(now=None):
    """The current UTC calendar day as a sortable string -- the rollover
    key: a fresh UTC day starts fresh allowances for every quota service."""
    moment = now or datetime.datetime.now(datetime.timezone.utc)
    return moment.strftime('%Y-%m-%d')


def _quota_used_today(service, now=None):
    """How many calls of this quota service were consumed today (UTC)."""
    import serve as _serve
    ledger = _serve._page_budget_ledger_read()
    quotas = ledger.get('__quotas__') or {}
    bucket = quotas.get(_quota_day(now)) or {}
    return int(bucket.get(service, 0) or 0)


def _quota_cap(service):
    import serve as _serve
    if service == 'virustotal':
        return _serve.VIRUSTOTAL_DAILY_BUDGET
    if service == 'safebrowsing':
        return _serve.SAFEBROWSING_DAILY_BUDGET
    return 0


def _quota_exhausted(service, now=None):
    """True when today's allowance for this quota service is spent. Never
    true when the cap is 0 (unlimited) -- a disabled cap cannot block."""
    cap = _quota_cap(service)
    if not cap:
        return False
    return _quota_used_today(service, now=now) >= cap


@_serialized_ledger
def _accrue_quota_call(service, now=None):
    """Record ONE call of a quota service against TODAY's allowance.
    Best-effort like every accrual: a ledger failure must never break the
    real call it accounts for. Returns True when recorded within budget,
    False when today's allowance is exhausted (the caller then SKIPS the
    source instead of burning quota it no longer has)."""
    import serve as _serve
    if _quota_exhausted(service, now=now):
        return False
    try:
        ledger = _serve._page_budget_ledger_read()
        day = _quota_day(now)
        quotas = ledger.setdefault('__quotas__', {})
        bucket = quotas.setdefault(day, {})
        bucket[service] = int(bucket.get(service, 0) or 0) + 1
        _serve._page_budget_ledger_write(ledger)
    except Exception:
        pass  # accounting never breaks a real call
    return True


def _vt_spacing_ok(now=None):
    """The 4/min community limit, enforced as a minimum 15s spacing between
    REAL VirusTotal calls at the gate. Pessimistic timestamp written before
    the attempt, so concurrent gate workers cannot burst past the limit."""
    import serve as _serve
    last = float(_serve._get_setting('__vt_last_call__', '') or 0)
    moment = now if now is not None else time.time()
    return moment - last >= _serve.VT_MIN_CALL_SPACING_S


def _mark_vt_call(now=None):
    import serve as _serve
    _serve._set_setting('__vt_last_call__', str(now if now is not None else time.time()))


def _page_budget_month():
    """The current UTC calendar month as a sortable string (2026-09) -- the
    rollover key: a fresh month starts a new 1000-request allowance."""
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m')


def _page_budget_used(now=None):
    """How many page requests have been consumed this calendar month."""
    import serve as _serve
    ledger = _serve._page_budget_ledger_read()
    month = _serve._page_budget_month()
    bucket = ledger.get(month) or {}
    return int(bucket.get('used', 0) or 0)


def _page_budget_exhausted():
    """True when the monthly page-request allowance is spent (no more external
    fetches may be made). Never true when the budget is disabled (0/unset)."""
    import serve as _serve
    if not _serve.PAGE_REQUEST_MONTHLY_BUDGET:
        return False
    exceeded = _serve._page_budget_used() >= _serve.PAGE_REQUEST_MONTHLY_BUDGET
    _note_allowance_exhausted(
        'pageRequests',
        f'Monthly page-request budget exhausted ({_serve.PAGE_REQUEST_MONTHLY_BUDGET}/month)',
        f'{_serve._page_budget_used()} external page requests used this month. '
        'Browsing and search_web refuse until next month (or raise '
        'PAGE_REQUEST_MONTHLY_BUDGET in .env).',
        exceeded)
    return exceeded


@_serialized_ledger
def _accrue_page_request():
    """Record ONE external page request (browse fetch or search_web call) against
    this month's budget. Best-effort like _accrue_spend: a ledger failure must
    never break the actual fetch. Returns True if the request was within budget
    (recorded), False if the month's allowance is exhausted."""
    import serve as _serve
    if _serve._page_budget_exhausted():
        return False
    try:
        ledger = _serve._page_budget_ledger_read()
        month = _serve._page_budget_month()
        bucket = ledger.setdefault(month, {'used': 0})
        bucket['used'] = int(bucket.get('used', 0) or 0) + 1
        ledger[_serve.PAGE_REQUEST_LEDGER_KEY] = month
        if _serve.PAGE_REQUEST_BUDGET_START_KEY not in ledger:
            ledger[_serve.PAGE_REQUEST_BUDGET_START_KEY] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        _serve._page_budget_ledger_write(ledger)
    except Exception:
        pass  # accounting never breaks a real fetch
    return True


# ---------------------------------------------------------------------------
# High-tier monthly budget. The high tier is the expensive one (a stronger
# model for high-stakes planning), and the player wants its USE kept very
# limited -- a dollar budget, not a confidence one. Once the month's allowance
# is consumed, the JEV tier gate fails CLOSED on high (routing to mid instead).
# Accrual happens at the /api/chat choke point (see _accrue_high_tier_spend).
# Constants (HIGH_TIER_MONTHLY_BUDGET_USD, HIGH_TIER_LEDGER_KEY) live in
# serve.py; read through _serve at call time.
# ---------------------------------------------------------------------------


def _high_tier_budget_month():
    """The current UTC calendar month (2026-09) -- the rollover key: a fresh
    month resets the high-tier allowance."""
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m')


def _high_tier_spend_this_month():
    """Total high-tier model spend this calendar month (USD)."""
    import serve as _serve
    try:
        ledger = _serve._spend_ledger_read()
        bucket = ledger.get(_serve.HIGH_TIER_LEDGER_KEY) or {}
        series = bucket.get('byMonth') or {}
        return float(series.get(_serve._high_tier_budget_month(), 0) or 0)
    except Exception:
        return 0.0


def _high_tier_budget_exceeded():
    """True when the high tier has consumed its monthly budget (no more
    high-tier calls allowed unless the cap is raised / the month rolls over).
    Never true when the cap is disabled (0/unset)."""
    import serve as _serve
    if not _serve.HIGH_TIER_MONTHLY_BUDGET_USD:
        return False
    exceeded = _serve._high_tier_spend_this_month() >= _serve.HIGH_TIER_MONTHLY_BUDGET_USD
    _note_allowance_exhausted(
        'highTier',
        f'High-tier model budget exhausted (${_serve.HIGH_TIER_MONTHLY_BUDGET_USD:.2f}/month)',
        f'High-tier spend this month: ${_serve._high_tier_spend_this_month():.2f}. '
        'New high-tier calls fail closed to the mid tier until next month '
        '(or raise HIGH_TIER_MONTHLY_BUDGET_USD in .env).',
        exceeded)
    return exceeded


# The operator learns an allowance is GONE the same way everything else
# reaches them: the standing health-alert pipeline. The latch fires on the
# False->True transition only (one alert per trip; the pipeline's own
# (category, severity) dedup window absorbs restart re-fires), and a fresh
# month or a raised cap re-arms it silently -- the month-view endpoints
# remain the "how much is left" view.
_ALLOWANCE_NOTIFIED = {}


def _note_allowance_exhausted(kind, subject, body, active):
    """Emit ONE 'allowance' health alert when `kind` first trips. Never
    raises: an allowance is a visibility feature, and a notification failure
    must never turn into a rejection of the real work being gated."""
    active = bool(active)
    if _ALLOWANCE_NOTIFIED.get(kind) == active:
        return
    _ALLOWANCE_NOTIFIED[kind] = active
    if not active:
        return
    try:
        import serve as _serve
        alerts = _serve._persist_new_health_alerts([{
            'category': 'allowance', 'severity': 'critical',
            'message': f'{subject}. {body}',
        }])
        if alerts:
            _serve._push_new_health_alerts(alerts)
    except Exception:  # noqa: BLE001 -- never break the gated call
        pass


