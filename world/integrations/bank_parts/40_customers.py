"""Pilot customers: the income side of the bank (2026-12-23, readiness gap G1/G5).

The Bank above records only outflow. A commercial pilot needs the opposite
edge of the same ledger: who the customer is, which village (and therefore
which cost cloud) belongs to them, a hard monthly budget their work cannot
exceed, the revenue we booked against them, and the deliverables we handed
over. Everything here follows the bank's own patterns:

  * the customer's spend is a `__customer__/<id>` rollup bucket in the SAME
    kv_spend row -- excluded from the shared cap totals like every other
    dimension, applied by `_apply_spend_buckets`, replay-safe;
  * the village->customer map comes from the durable state
    (`state['pilotCustomers']`), read through a short TTL cache because
    `_accrue_spend` runs once per priced call and must not add a full
    state read to the hot path;
  * revenue and deliverables land in their OWN tables (same accounting
    isolation reason as kv_spend and usage_receipts), never the state blob.

The enforcement gate (`_customer_spend_status`) mirrors
`_director_spend_status` exactly, and the serve-side 429 wrapper that
consumes it (serve part 492) mirrors `_director_budget_gate`.
"""

import datetime
import hashlib
import json
import time
import uuid

_CUSTOMER_ROLLUP_PREFIX = '__customer__/'
_CUSTOMER_MAP_TTL_S = 30.0

# One cache entry for the whole map; a customer change re-reads state at
# latest 30s later. read-modify-write safety for spend stays with the
# ledger lock; this cache only resolves WHICH bucket a dollar lands in.
_customer_map_cache = {'at': 0.0, 'customers': {}, 'by_village': {}}


def _pilot_customer_map(state=None):
    """{customerId: record} from state['pilotCustomers'], TTL-cached. A
    malformed or missing map means no customers (never a false block).
    The map also carries `by_agent` (agent id -> customer id) from each
    record's `agents` list -- the shared-tenancy binding (2026-12-24): a
    SHARED village hosts workers owned by different customers, so spend
    attribution and the budget gate resolve the customer from the AGENT
    first and fall back to the village binding only for unbound agents."""
    import serve as _serve
    now = time.time()
    if now - _customer_map_cache['at'] >= _CUSTOMER_MAP_TTL_S:
        records = None
        if state is None:
            try:
                # Default 'copy' merge: in LIVE serve mode this returns the
                # in-memory shared state object (a dict lookup, no DB I/O)
                # that every writer mutates, so a customer edit is visible
                # the moment its handler saves -- the 'none' merge is keyed
                # on the save revision, which only advances at the
                # background flush, and re-read the STALE persisted blob
                # here (observed live 2026-12-23: a registered customer was
                # invisible to GET for the 30s TTL after its POST).
                state = _serve.get_state_from_db() or {}
            except Exception:
                state = {}
        try:
            records = (state or {}).get('pilotCustomers')
            customers = records if isinstance(records, dict) else {}
            by_village = {}
            by_agent = {}
            claimed = {}
            # Shared object: a concurrent writer may mutate it mid-loop,
            # so the iteration stays inside the guard (a torn read just
            # means an empty map for this cycle, never a false block).
            for cid, rec in customers.items():
                if not isinstance(rec, dict):
                    continue
                vids = []
                for v in ([rec.get('villageId')] +
                          list(rec.get('villageIds') or [])):
                    vs = str(v or '').strip()
                    if vs and vs not in vids:
                        vids.append(vs)
                for vid in vids:
                    # Shared tenancy: a village claimed by MULTIPLE
                    # customers is ambiguous for unbound agents, and
                    # ambiguity never bills a renter -- the tank's own
                    # (unbound) workers accrue to no customer bucket. A
                    # village claimed by exactly one customer keeps the
                    # single-tenant village binding.
                    claimed[vid] = claimed.get(vid) + [cid] \
                        if isinstance(claimed.get(vid), list) else [cid]
                for aid in rec.get('agents') or []:
                    if isinstance(aid, str) and aid.strip():
                        by_agent[aid.strip()] = str(cid)
            for vid, cids in claimed.items():
                by_village[vid] = cids[0] if len(cids) == 1 else None
        except Exception:
            records = None
            customers = {}
            by_village = {}
            by_agent = {}
        _customer_map_cache.update({
            'at': now, 'customers': customers, 'by_village': by_village,
            'by_agent': by_agent})
    return _customer_map_cache


def pilot_customer_cache_invalidate():
    """Drop the TTL cache so a budget/customer edit is visible at once.
    Called by the customer write endpoints."""
    _customer_map_cache.update({'at': 0.0, 'customers': {}, 'by_village': {},
                                'by_agent': {}})


def _pilot_customer_for_agent(agent_id):
    """The customer id that owns one agent, or None. The shared-tenancy
    resolver (2026-12-24): the agent->customer binding lives on the
    customer record's `agents` list. None means the agent is unbound --
    callers then fall back to the village binding (single-tenant
    behavior), never a false block."""
    if not agent_id:
        return None
    try:
        return _pilot_customer_map()['by_agent'].get(str(agent_id))
    except Exception:
        return None


def _pilot_customer_for_village(village_id):
    """The customer id that owns a village, or None. The resolver the
    accrual path calls once per priced call; best-effort by contract."""
    if not village_id:
        return None
    try:
        return _pilot_customer_map()['by_village'].get(str(village_id))
    except Exception:
        return None


def _customer_spend_key(customer_id):
    """Ledger rollup key for one pilot customer's spend. Same namespacing
    rule as village/agent/director rollups: excluded from every shared cap
    total (`_ROLLUP_BUCKET_PREFIXES`) so it never double-counts."""
    return _CUSTOMER_ROLLUP_PREFIX + str(customer_id)


def _customer_month_used(ledger, customer_id):
    """Month-to-date USD assessed against one customer, from its bucket's
    byDay series. A missing bucket means the customer has spent nothing."""
    bucket = (ledger or {}).get(_customer_spend_key(customer_id))
    if not isinstance(bucket, dict):
        return 0.0
    import serve as _serve
    month = _serve._spend_cap_period()
    return round(sum(float(v or 0) for k, v in (bucket.get('byDay') or {}).items()
                     if isinstance(k, str) and k.startswith(month)), 6)


def _customer_spend_status(village_id):
    """Per-customer MONTHLY budget status for the village's owner, the
    predicate the model chokepoints consult before a call goes out.
    Returns None when the village has no customer, the customer is not
    active, or the budget is unset -- never a false block. Otherwise
    {'customerId', 'name', 'villageId', 'cap', 'used'} with used >= cap.

    SPUN-OUT villages (2026-12-23): the village process has no
    pilotCustomers map of its own, so when the local map has no customer
    for this village the status falls back to the snapshot the heartbeat
    reply carries (serve._VILLAGE_CUSTOMER_BUDGET, refreshed every beat
    by 105 -- the same staleness as the kill-switch pause flag)."""
    import serve as _serve
    if not village_id:
        return None
    try:
        customers = _pilot_customer_map()['customers']
    except Exception:
        customers = {}
    cid = _pilot_customer_for_village(village_id)
    if not cid:
        # Spun-out village fallback: the local map is empty there, so the
        # heartbeat-carried snapshot (the parent's numbers) governs. A
        # village with a LOCAL map entry never consults it: the live
        # local ledger wins over a stale snapshot. The snapshot is keyed
        # by the parent's REGISTRY village id; a spun-out deployment's sim
        # world keeps its own village id ('main'), a different namespace,
        # so the deployment id the village boots with matches too.
        if getattr(_serve, 'VILLAGE_MODE', False):
            remote = getattr(_serve, '_VILLAGE_CUSTOMER_BUDGET', None)
            if isinstance(remote, dict) and remote.get('customerId'):
                deployed = str(getattr(_serve, 'VILLAGE_ID', '') or '')
                if remote.get('villageId') in (deployed, str(village_id)):
                    return remote
        return None
    rec = customers.get(cid)
    return _customer_spend_status_for_record(cid, rec, village_id=village_id)


def _customer_spend_status_for_agent(agent_id):
    """The over-budget status for ONE AGENT's owner (shared tenancy,
    2026-12-24): resolves the customer from the agent binding first, then
    the heartbeat snapshot's per-customer records (a spun-out shared
    village has no local map), then falls back to the village binding via
    `_customer_spend_status` (single-tenant behavior, unchanged). Same
    return shape and the same never-a-false-block contract."""
    import serve as _serve
    cid = _pilot_customer_for_agent(agent_id)
    if cid:
        try:
            rec = _pilot_customer_map()['customers'].get(cid)
        except Exception:
            rec = None
        status = _customer_spend_status_for_record(cid, rec,
                                                   village_id=None)
        if status:
            return status
        return None  # bound but under cap: never fall through to the village gate
    # Unbound agent in village mode: the heartbeat snapshot's per-customer
    # records may still bind this agent (a spun-out shared village's
    # customer map lives on the parent, delivered every beat).
    if getattr(_serve, 'VILLAGE_MODE', False):
        for remote in (getattr(_serve, '_VILLAGE_CUSTOMER_BUDGETS', None)
                       or []):
            if not isinstance(remote, dict):
                continue
            if str(agent_id) in (remote.get('agents') or []):
                # The parent delivers every bound record; only an
                # over-budget one is a block (the parent's flag mirrors
                # its own under-cap None contract).
                if not remote.get('overBudget'):
                    return None
                deployed = str(getattr(_serve, 'VILLAGE_ID', '') or '')
                if remote.get('villageId') in (deployed, 'main'):
                    return remote
    return None


def _customer_spend_status_for_record(cid, rec, village_id=None):
    """The over-budget predicate for one resolved customer record: None
    under cap, the status dict at/over cap. Used by the village-keyed
    status and the agent-keyed one alike."""
    import serve as _serve
    if not isinstance(rec, dict) or str(rec.get('status') or 'active') != 'active':
        return None
    try:
        cap = float(rec.get('budgetMonthUsd'))
    except (TypeError, ValueError):
        return None
    if cap <= 0:
        return None
    try:
        ledger = _serve._spend_ledger_read()
    except Exception:
        return None
    used = _customer_month_used(ledger, cid)
    if used < cap:
        return None
    return {'customerId': cid, 'name': rec.get('name') or cid,
            'villageId': str(village_id or rec.get('villageId') or ''),
            'cap': cap, 'used': used}


# ---------------------------------------------------------------------------
# Revenue (the income side) and deliverables. Both are operator- or
# pipeline-driven records against the customer; neither touches the state
# blob, and both tables live in the same isolated accounting store the
# receipts table uses.
# ---------------------------------------------------------------------------


def _ensure_pilot_tables(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS pilot_customer_revenue (
        id TEXT PRIMARY KEY,
        customer_id TEXT,
        amount_usd TEXT NOT NULL,
        kind TEXT,
        note TEXT,
        created_at REAL NOT NULL
    )''')
    conn.execute('''CREATE TABLE IF NOT EXISTS pilot_customer_deliverables (
        id TEXT PRIMARY KEY,
        customer_id TEXT,
        path TEXT,
        sha256 TEXT,
        agent_id TEXT,
        created_at REAL NOT NULL
    )''')
    conn.execute('''CREATE INDEX IF NOT EXISTS idx_pilot_revenue_c
        ON pilot_customer_revenue (customer_id, created_at)''')


def _record_customer_revenue(customer_id, amount, kind=None, note=None):
    """Book INBOUND money against a customer (an invoice we issued, a paid
    subscription renewal). Operator-entered by design: no payment rails in
    the pilot. Returns the row id, or None when the record was refused."""
    import serve as _serve
    try:
        amt = float(amount)
    except (TypeError, ValueError):
        return None
    if not customer_id or amt < 0:
        return None
    rid = uuid.uuid4().hex
    with _serve._db() as conn:
        _ensure_pilot_tables(conn)
        conn.execute(
            '''INSERT INTO pilot_customer_revenue
               (id, customer_id, amount_usd, kind, note, created_at)
               VALUES (?, ?, ?, ?, ?, ?)''',
            (rid, str(customer_id), f'{amt:.2f}',
             str(kind or 'invoice')[:40], str(note or '')[:400], time.time()))
    return rid


def _customer_revenue_total(customer_id):
    """Lifetime booked revenue for one customer; 0.0 on any failure."""
    import serve as _serve
    try:
        with _serve._db() as conn:
            _ensure_pilot_tables(conn)
            rows = conn.execute(
                'SELECT amount_usd FROM pilot_customer_revenue WHERE customer_id = ?',
                (str(customer_id),)).fetchall()
        return round(sum(float(r[0]) for r in rows), 2)
    except Exception:
        return 0.0


def _list_customer_revenue(customer_id, limit=50):
    import serve as _serve
    with _serve._db() as conn:
        _ensure_pilot_tables(conn)
        rows = conn.execute(
            '''SELECT id, amount_usd, kind, note, created_at
               FROM pilot_customer_revenue WHERE customer_id = ?
               ORDER BY created_at DESC LIMIT ?''',
            (str(customer_id), int(limit))).fetchall()
    return [{'id': r[0], 'amountUsd': float(r[1]), 'kind': r[2],
             'note': r[3], 'createdAt': r[4]} for r in rows]


def _record_customer_deliverable(customer_id, path, content, agent_id=None):
    """Record a hashed deliverable the customer received (hooked by the
    library write path for the customer's namespace). The hash is the
    audit anchor: what the customer has, forever matches `sha256`, so a
    later dispute about "what exactly was delivered" ends at one row."""
    import serve as _serve
    if not customer_id:
        return None
    try:
        digest = hashlib.sha256((content or '').encode('utf-8')).hexdigest()
        rid = uuid.uuid4().hex
        with _serve._db() as conn:
            _ensure_pilot_tables(conn)
            conn.execute(
                '''INSERT INTO pilot_customer_deliverables
                   (id, customer_id, path, sha256, agent_id, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)''',
                (rid, str(customer_id), str(path)[:400], digest,
                 str(agent_id or '')[:64], time.time()))
        return {'id': rid, 'sha256': digest}
    except Exception:
        return None


def _list_customer_deliverables(customer_id, limit=100):
    import serve as _serve
    with _serve._db() as conn:
        _ensure_pilot_tables(conn)
        rows = conn.execute(
            '''SELECT id, path, sha256, agent_id, created_at
               FROM pilot_customer_deliverables WHERE customer_id = ?
               ORDER BY created_at DESC LIMIT ?''',
            (str(customer_id), int(limit))).fetchall()
    return [{'id': r[0], 'path': r[1], 'sha256': r[2], 'agentId': r[3],
             'createdAt': r[4]} for r in rows]


def _pilot_customers_view():
    """One operational view of every pilot customer: their village, budget,
    month-to-date spend against it, revenue booked, deliverables, and the
    month boundary the numbers roll on. Pure read; used by GET /api/pilot/customers."""
    import serve as _serve
    try:
        customers = _pilot_customer_map()['customers']
    except Exception:
        customers = {}
    try:
        ledger = _serve._spend_ledger_read()
    except Exception:
        ledger = {}
    out = []
    for cid, rec in customers.items():
        if not isinstance(rec, dict):
            continue
        out.append({
            'id': str(cid),
            'name': rec.get('name') or str(cid),
            'villageId': rec.get('villageId'),
            'status': rec.get('status') or 'active',
            'budgetMonthUsd': rec.get('budgetMonthUsd'),
            'monthUsed': _customer_month_used(ledger, cid),
            'revenueTotal': _customer_revenue_total(cid),
            'deliverableCount': len(_list_customer_deliverables(cid, limit=1000)),
            'createdAt': rec.get('createdAt'),
        })
    out.sort(key=lambda c: c['id'])
    return out
