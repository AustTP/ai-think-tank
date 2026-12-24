"""Fleet surface (80k redesign S3 slice 1, 2026-12-24).

One read-only view of every tenant village: liveness, kill-switch state,
container + env-file presence, and the owning pilot customer's budget
position, so fleet health stops being a psql-and-docker scavenger hunt.
The 2026-12-23 assessment's fourth bottleneck was monitoring that routes
every failure through one chat thread; this is the substrate its per-
tenant routing rides on (alerts wiring is the next slice).

GET /api/ops/fleet -- operator session required; read-only, so no
confirmation gate (the gate covers mutations only, per 201's G8 scope).
"""
import json
import os
import time

from fastapi import Request
from fastapi.responses import JSONResponse

_REGISTRY_STALE_S = 5 * 60


def _fleet_container_present(name):
    """Best-effort: a host without docker access reports None, never a
    false negative."""
    try:
        return _container_exists(name)
    except Exception:
        return None


def _fleet_env_file_present(vid):
    try:
        return os.path.exists(os.path.join(_village_env_dir(),
                                           f'.env.village-{vid}'))
    except Exception:
        return None


def _fleet_health(row, container_present, customer):
    if row['disabled']:
        return 'disabled'
    if row['liveness'] != 'alive':
        return 'stale-heartbeat'
    if customer and customer.get('budgetMonthUsd') is not None \
            and customer.get('monthUsed', 0.0) >= \
            customer['budgetMonthUsd']:
        return 'over-budget'
    if container_present is False:
        return 'no-container'
    return 'ok'


def _fleet_village_row(r, customers_by_village, now):
    """One registry row -> the fleet's per-tenant record (shared by the
    view endpoint and the alert loop, so the dashboard and the alerts
    can never disagree about what health means)."""
    vid = r[0]
    hb = r[4]
    disabled = str(r[6] or '').strip().lower() in \
        ('1', 'true', 'yes', 'on')
    status = None
    try:
        status = json.loads(r[5]) if r[5] else None
    except Exception:
        status = None
    # A db_url on the row means the village owns a database
    # (provisioned); an env file without one is a container-
    # managed village registered by the old tool flow (the
    # pilotdemo shape). Only those two get a docker probe.
    row = {
        'id': vid,
        'name': r[1],
        'apiBase': r[2],
        'createdAt': r[3],
        'lastHeartbeatAt': hb,
        'secondsSinceHeartbeat': (now - hb) if hb else None,
        'liveness': ('alive' if hb and now - hb < _REGISTRY_STALE_S
                     else 'STALE'),
        'status': status,
        'disabled': disabled,
        'source': ('provisioned' if r[7] else
                   'container-managed'
                   if _fleet_env_file_present(vid)
                   else 'registry-only'),
    }
    # Legacy sim villages (no db_url, no env file) never had a
    # container: the docker probe is skipped there, reporting
    # None rather than a misleading false negative.
    container_present = (
        _fleet_container_present(f'ai-village-{vid}')
        if row['source'] != 'registry-only' else None)
    customer = customers_by_village.get(vid)
    row['containerPresent'] = container_present
    row['envFilePresent'] = _fleet_env_file_present(vid) \
        if row['source'] != 'registry-only' else None
    row['customer'] = ({
        'id': customer['id'],
        'name': customer['name'],
        'budgetMonthUsd': customer.get('budgetMonthUsd'),
        'monthUsed': customer.get('monthUsed'),
        'status': customer.get('status'),
    } if customer else None)
    row['health'] = _fleet_health(row, container_present, customer)
    return row


@app.get('/api/ops/fleet')
async def ops_fleet_view(request: Request):
    from serve import SESSION_COOKIE_NAME, verify_session
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'player session required'},
                            status_code=401)
    try:
        customers_by_village = {}
        for c in _pilot_customers_view():
            if c.get('villageId'):
                customers_by_village[c['villageId']] = c
    except Exception:
        customers_by_village = {}

    now = time.time()
    rows = []
    _ensure_village_registry_table()
    with _db() as conn:
        for r in conn.execute(
                'SELECT id, name, api_base, created_at, last_heartbeat_at,'
                ' last_status, disabled, db_url FROM villages_registry'
                ' ORDER BY id'):
            rows.append(_fleet_village_row(r, customers_by_village, now))
    return JSONResponse({'villages': rows,
                         'staleAfterS': _REGISTRY_STALE_S,
                         'generatedAt': now})


@app.get('/api/ops/fleet/work')
async def ops_fleet_work_view(request: Request):
    """Who is working on what, across every village (2026-12-24, the
    Southwest-style central feed): one SELECT over the heartbeat-carried
    snapshots. Operator session required -- this is the operator's
    visibility instrument, not a customer surface; a buyer's village view
    stays inside their village."""
    from serve import SESSION_COOKIE_NAME, verify_session
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'player session required'},
                            status_code=401)
    now = time.time()
    _ensure_village_registry_table()
    villages = {}
    out = []
    with _db() as conn:
        conn.execute(
            'CREATE TABLE IF NOT EXISTS villages_work ('
            ' village_id TEXT NOT NULL, agent_id TEXT NOT NULL,'
            ' task_id TEXT NOT NULL, title TEXT, task_type TEXT,'
            ' status TEXT, started_at_ms REAL, updated_at REAL,'
            ' PRIMARY KEY (village_id, agent_id, task_id))')
        for r in conn.execute(
                'SELECT id, name, last_heartbeat_at, disabled'
                ' FROM villages_registry ORDER BY id'):
            hb_age = (now - r[2]) if r[2] else None
            villages[r[0]] = {
                'villageId': r[0], 'name': r[1],
                'heartbeatAgeS': round(hb_age, 1) if hb_age is not None
                else None,
                'stale': bool(hb_age is None or hb_age > _REGISTRY_STALE_S),
                'disabled': bool(r[3]),
                'activeWork': [],
            }
        for w in conn.execute(
                'SELECT village_id, agent_id, task_id, title, task_type,'
                ' status, started_at_ms, updated_at FROM villages_work'
                ' ORDER BY village_id, agent_id, task_id'):
            v = villages.get(w[0])
            if not v:
                continue
            v['activeWork'].append({
                'agentId': w[1], 'taskId': w[2], 'title': w[3],
                'taskType': w[4], 'status': w[5],
                'startedAtMs': w[6],
                'ageS': round(now - w[7], 1) if w[7] else None,
            })
    for v in sorted(villages.values(), key=lambda x: x['villageId']):
        out.append(v)
    return JSONResponse({'villages': out,
                         'staleAfterS': _REGISTRY_STALE_S,
                         'generatedAt': now})
