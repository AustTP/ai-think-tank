"""The parent control plane's village registry (2026-11-06).

One row per village PROCESS the parent knows about: id, name, API base,
and the heartbeat bookkeeping that turns "the village process is alive"
into an observable fact instead of an assumption.

  * POST /api/villages/registry   -- register a village (the village_new
    tool calls it right after creating the village's DB).
  * POST /api/villages/{id}/heartbeat -- the village worker's minute
    pulse; carries counts and alert lines, which land in the chief of
    staff's mailbox (org intake -- the one channel a village needs).
  * GET  /api/villages/registry   -- operator view: every village, its
    last heartbeat, and a staleness verdict (>5 min = STALE).

Auth: heartbeat takes the shared THINK_TANK_PARENT_TOKEN (the village
holds the same secret in its own .env); register and the registry view
take the player session like the rest of the operator surface.
"""
import json
import os
import sqlite3
import time

from fastapi import Request
from fastapi.responses import JSONResponse

_PARENT_TOKEN_ENV = 'THINK_TANK_PARENT_TOKEN'
_REGISTRY_STALE_S = 5 * 60


def _ensure_village_registry_table():
    # Called lazily by every handler: at parts-exec/import time the test
    # harness has not pointed DB_PATH at its temp database yet, so an
    # import-time DDL would create the table in the WRONG database.
    with _db() as conn:
        conn.execute(
            'CREATE TABLE IF NOT EXISTS villages_registry ('
            ' id TEXT PRIMARY KEY, name TEXT, api_base TEXT,'
            ' created_at REAL, last_heartbeat_at REAL, last_status TEXT)')
        conn.execute(
            'CREATE INDEX IF NOT EXISTS idx_villages_registry_hb'
            ' ON villages_registry (last_heartbeat_at)')
        # G4 kill switch (2026-12-23): a DISABLED village gets no relay
        # cards and no directives, and its heartbeat reply carries
        # enabled=false so its own sim pauses. ''/'0'/NULL = enabled.
        for col in ('launchd_label', 'db_url', 'disabled', 'customer_id'):
            try:
                conn.execute(f'ALTER TABLE villages_registry'
                             f' ADD COLUMN {col} TEXT')
            except Exception:
                pass  # column already exists


def _village_customer_id(village_id):
    """The customer id that owns a village per the registry, or None.
    The estate binding (2026-12-24): a customer may own MULTIPLE
    villages; the registry row is the authoritative village -> owner
    map for access decisions (visits, manifests, credentials)."""
    _ensure_village_registry_table()
    try:
        with _db() as conn:
            row = conn.execute(
                'SELECT customer_id FROM villages_registry WHERE id = ?',
                (str(village_id or ''),)).fetchone()
        return str(row[0]) if row and row[0] else None
    except Exception:
        return None


def _bind_village_customer(village_id, customer_id):
    """Stamp one village's owning customer into the registry row.
    Best-effort: a binding failure is reported, never fatal to the beat
    that calls it."""
    _ensure_village_registry_table()
    try:
        with _db() as conn:
            conn.execute(
                'UPDATE villages_registry SET customer_id = ? WHERE id = ?',
                (str(customer_id or '') or None, str(village_id or '')))
        return None
    except Exception as exc:
        return str(exc)


def _village_disabled(village_id):
    """True when the village's registry row carries a truthy `disabled`
    flag. Unknown row / unavailable store reads as ENABLED: the absence of
    a disabled decision never blocks a healthy village."""
    from serve import _ensure_registry_columns
    try:
        with _db() as conn:
            row = conn.execute(
                'SELECT disabled FROM villages_registry WHERE id = ?',
                (village_id,)).fetchone()
        if not row:
            return False
        return str(row[0] or '').strip().lower() in ('1', 'true', 'yes', 'on')
    except Exception:
        return False


def _set_village_disabled(village_id, disabled):
    from serve import _ensure_registry_columns
    with _db() as conn:
        _ensure_registry_columns()
        cur = conn.execute(
            'UPDATE villages_registry SET disabled = ? WHERE id = ?',
            ('1' if disabled else '0', village_id))
        return cur.rowcount > 0


def _heartbeat_token_ok(request: Request) -> bool:
    # os.environ first, then the repo .env (the codebase convention: a key
    # added to .env after boot still counts without a restart).
    expected = (os.environ.get(_PARENT_TOKEN_ENV)
                or _load_env().get(_PARENT_TOKEN_ENV, ''))
    if not expected:
        return False  # no token configured: no heartbeat trust at all
    supplied = (request.headers.get('X-Parent-Token') or '').strip()
    return supplied == expected


def _village_row_exists(conn, vid):
    return conn.execute(
        'SELECT 1 FROM villages_registry WHERE id = ?', (vid,)).fetchone()


@app.post('/api/villages/registry')
async def register_village(request: Request):
    from serve import verify_session, SESSION_COOKIE_NAME, log_action
    authed = verify_session(request.cookies.get(SESSION_COOKIE_NAME))
    # The village_new tool is operator tooling holding the same shared
    # secret the village heartbeat uses -- it registers without a browser
    # session.
    if not authed and not _heartbeat_token_ok(request):
        return JSONResponse({'error': 'player session required'},
                            status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    _ensure_village_registry_table()
    vid = str((body or {}).get('id') or '').strip()
    name = str((body or {}).get('name') or '').strip() or vid
    api_base = str((body or {}).get('apiBase') or '').strip().rstrip('/')
    if not vid or not api_base:
        return JSONResponse(
            {'error': 'id and apiBase are required'}, status_code=400)
    launchd_label = str((body or {}).get('launchdLabel') or '').strip()
    db_url = str((body or {}).get('dbUrl') or '').strip()
    _ensure_registry_columns()
    with _db() as conn:
        conn.execute(
            'INSERT INTO villages_registry (id, name, api_base,'
            ' created_at, launchd_label, db_url, last_heartbeat_at,'
            ' last_status) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL)'
            ' ON CONFLICT(id) DO UPDATE SET name = excluded.name,'
            ' api_base = excluded.api_base,'
            ' launchd_label = COALESCE(NULLIF(excluded.launchd_label, \'\'),'
            ' villages_registry.launchd_label),'
            ' db_url = COALESCE(NULLIF(excluded.db_url, \'\'),'
            ' villages_registry.db_url)',
            (vid, name, api_base, time.time(), launchd_label, db_url))
    log_action('player', 'village_registered',
               {'id': vid, 'name': name, 'apiBase': api_base},
               authorized=True)
    return {'ok': True, 'id': vid, 'name': name, 'apiBase': api_base}


def _write_village_beat(village_id, status, body):
    """One registry-beat transaction: the UPDATE on villages_registry plus
    the wholesale replacement of the per-village directory tables."""
    with _db() as conn:
        if not _village_row_exists(conn, village_id):
            return JSONResponse(
                {'error': f'unknown village {village_id}'}, status_code=404)
        conn.execute(
            'UPDATE villages_registry SET last_heartbeat_at = ?,'
            ' last_status = ? WHERE id = ?',
            (time.time(), json.dumps(status), village_id))
        # The cross-village directory: who lives in this village right now.
        conn.execute(
            'CREATE TABLE IF NOT EXISTS villages_agents ('
            ' village_id TEXT NOT NULL, agent_id TEXT NOT NULL,'
            ' name TEXT, role TEXT, room TEXT, updated_at REAL,'
            ' PRIMARY KEY (village_id, agent_id))')
        agents = body.get('agents') if isinstance(body, dict) else None
        if isinstance(agents, list):
            conn.execute('DELETE FROM villages_agents WHERE village_id = ?',
                         (village_id,))
            for a in agents[:60]:
                if not isinstance(a, dict) or not a.get('id'):
                    continue
                conn.execute(
                    'INSERT INTO villages_agents (village_id, agent_id,'
                    ' name, role, room, updated_at) VALUES (?, ?, ?, ?, ?, ?)',
                    (village_id, str(a.get('id')), str(a.get('name') or ''),
                     str(a.get('role') or ''), str(a.get('room') or ''),
                     time.time()))
        # The active-work manifest (2026-12-24, operator cross-village
        # visibility): who is on what right now, one snapshot row set per
        # beat, replaced wholesale like the agents directory. At hundreds
        # of villages this table IS the who-is-doing-what answer; a stale
        # beat is the honest "village stopped reporting" signal.
        work = body.get('work') if isinstance(body, dict) else None
        conn.execute(
            'CREATE TABLE IF NOT EXISTS villages_work ('
            ' village_id TEXT NOT NULL, agent_id TEXT NOT NULL,'
            ' task_id TEXT NOT NULL, title TEXT, task_type TEXT,'
            ' status TEXT, started_at_ms REAL, updated_at REAL,'
            ' PRIMARY KEY (village_id, agent_id, task_id))')
        conn.execute('DELETE FROM villages_work WHERE village_id = ?',
                     (village_id,))
        if isinstance(work, list):
            for w in work[:25]:
                if not isinstance(w, dict) \
                        or not w.get('agentId') or not w.get('taskId'):
                    continue
                try:
                    started = float(w.get('startedAtMs') or 0) or None
                except (TypeError, ValueError):
                    started = None
                conn.execute(
                    'INSERT INTO villages_work (village_id, agent_id,'
                    ' task_id, title, task_type, status, started_at_ms,'
                    ' updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                    (village_id, str(w.get('agentId'))[:64],
                     str(w.get('taskId'))[:64],
                     str(w.get('title') or '')[:120],
                     str(w.get('taskType') or '')[:32],
                     str(w.get('status') or '')[:24],
                     started, time.time()))
    return None


# DEV-553: concurrent beats mix the villages_registry UPDATE with wholesale
# DELETE+INSERT replacements of the directory tables; opposing lock orders
# between two beats (or a beat and a registry reader) deadlock the write.
# Retry a bounded number of times with a short backoff; when every attempt
# fails, the caller logs a diagnostic naming the wedged write and answers
# 503 instead of surfacing a 500 loop or holding any lock.
_HEARTBEAT_WRITE_ATTEMPTS = 3


def _heartbeat_write_with_retry(write):
    import sqlite3
    last_exc = None
    for attempt in range(_HEARTBEAT_WRITE_ATTEMPTS):
        try:
            return write()
        except sqlite3.OperationalError as exc:
            last_exc = exc
            if attempt < _HEARTBEAT_WRITE_ATTEMPTS - 1:
                time.sleep(0.2 * (attempt + 1))
    raise last_exc


@app.post('/api/villages/{village_id}/heartbeat')
async def village_heartbeat(village_id: str, request: Request):
    if not _heartbeat_token_ok(request):
        return JSONResponse({'error': 'bad village token'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict) or not body.get('ok'):
        # Keep the village's own error line: a failing beat must be
        # diagnosable from the parent's registry view alone.
        status = {'ok': False, 'seenAt': time.time(),
                  'error': str(body.get('error') or '')[:200] if
                  isinstance(body, dict) else ''}
    else:
        status = {'ok': True, 'seenAt': time.time(),
                  'openTasks': body.get('openTasks'),
                  'queued': body.get('queued'),
                  'alerts24h': body.get('alerts24h')}
    _ensure_village_registry_table()
    try:
        response = _heartbeat_write_with_retry(
            lambda: _write_village_beat(village_id, status, body))
    except sqlite3.OperationalError as exc:
        print(f'[village-registry] heartbeat write wedged after bounded '
              f'retry ({_HEARTBEAT_WRITE_ATTEMPTS} attempts): '
              f'village={village_id} err={exc}', flush=True)
        return JSONResponse(
            {'error': 'registry write wedged; beat not recorded'},
            status_code=503)
    if response is not None:
        return response
    # Org intake: alert lines ride the heartbeat into the chief of staff's
    # mailbox -- the channel that keeps a village process from being an
    # island when it needs org-level help.
    alerts = body.get('alerts') or []
    if isinstance(alerts, list) and alerts:
        try:
            state = _state_begin()
            if state:
                theo = (state.get('agents') or {}).get('theo')
                if isinstance(theo, dict):
                    box = theo.setdefault('mailbox', [])
                    for line in alerts[:3]:
                        box.append({
                            'text': f"Village {village_id} reports: {line}",
                            'read': False,
                            'ts': int(time.time() * 1000),
                        })
                    del box[:-200]
                    save_state_to_db(state)
        except Exception:
            pass  # intake is best-effort; the heartbeat itself already landed
    # Kill switch rides the same reply the village already waits on: a
    # disabled village's loop sees enabled=false and pauses its own sim
    # (105_village_mode) -- the parent's doors are closed anyway.
    # The customer budget status rides the same reply (G5, spun-out
    # villages): the village's gate enforces the parent's numbers because
    # its own state has no pilotCustomers map. None means no active
    # customer or under budget -- never a false block.
    try:
        budget = _customer_spend_status(village_id)
    except Exception:
        budget = None
    # Shared tenancy (2026-12-24): a SHARED village hosts several
    # customers' workers, so the reply also carries per-customer records
    # (each with its agents binding) for the village's agent-keyed gate.
    # Records whose budget is unset or under cap are still delivered (the
    # village's own gate re-checks under-cap itself); over-cap ones
    # already say so.
    budgets = []
    try:
        from integrations.bank import (
            _pilot_customer_map, _customer_month_used, _spend_ledger_read)
        customers = _pilot_customer_map()['customers']
        for cid, rec in customers.items():
            if not isinstance(rec, dict) \
                    or str(rec.get('villageId') or '') != str(village_id):
                continue
            agents = [str(a).strip() for a in (rec.get('agents') or [])
                      if isinstance(a, str) and a.strip()]
            if not agents:
                continue  # single-tenant binding: `customerBudget` covers it
            try:
                cap = float(rec.get('budgetMonthUsd'))
            except (TypeError, ValueError):
                continue
            try:
                ledger_read = _spend_ledger_read()
                used = _customer_month_used(ledger_read, cid)
            except Exception:
                used = 0.0
            budgets.append({
                'customerId': cid,
                'name': rec.get('name') or cid,
                'villageId': str(village_id),
                'cap': cap,
                'used': used,
                'agents': agents,
                'overBudget': bool(cap > 0 and used >= cap
                                   and str(rec.get('status') or 'active') == 'active'),
            })
    except Exception:
        budgets = []
    return {'ok': True, 'enabled': not _village_disabled(village_id),
            'customerBudget': budget, 'customerBudgets': budgets}


@app.get('/api/villages/registry')
async def village_registry_view(request: Request):
    from serve import verify_session, SESSION_COOKIE_NAME
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'player session required'},
                            status_code=401)
    now = time.time()
    rows = []
    _ensure_village_registry_table()
    with _db() as conn:
        for r in conn.execute(
                'SELECT id, name, api_base, created_at, last_heartbeat_at,'
                ' last_status, disabled FROM villages_registry ORDER BY id'):
            hb = r[4]
            disabled = str(r[6] or '').strip().lower() in ('1', 'true', 'yes', 'on')
            rows.append({
                'id': r[0], 'name': r[1], 'apiBase': r[2],
                'createdAt': r[3],
                'lastHeartbeatAt': hb,
                'secondsSinceHeartbeat': (now - hb) if hb else None,
                'liveness': ('alive' if hb and now - hb < _REGISTRY_STALE_S
                             else 'STALE'),
                'status': json.loads(r[5]) if r[5] else None,
                'disabled': disabled,
                'enabled': not disabled,
            })
    return {'villages': rows, 'staleAfterS': _REGISTRY_STALE_S}


def _village_heartbeat_test_hooks():
    return None
