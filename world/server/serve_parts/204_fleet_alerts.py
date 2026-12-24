"""Fleet alert routing (80k redesign S3 slice 2, 2026-12-24).

The 2026-12-23 assessment's fourth bottleneck: monitoring that routes
every failure through one chat thread. This loop watches the fleet the
way the dashboard does (the same per-tenant health computation as
203_fleet_view, so they can never disagree) and pushes a TENANT-TAGGED
alert on every transition into a bad state, plus the recovery:

  ok -> stale-heartbeat / over-budget / no-container   (warning/critical)
  bad -> ok                                            (info, dashboard-only)

Routing is per tenant via the repo .env: FLEET_ALERT_ROUTE_<VID> is a
comma list of channels ('telegram,email') or 'off'. The default is both
channels -- the same push surface the health loop already uses -- and
'off' silences a tenant entirely (drill villages, retired tenants).
Kill-switch transitions are never alerted: the operator made that
change and the audit log already carries it.

Everything is fail-open: a push or DB failure never breaks the loop,
and the loop only runs in the parent process (a village's own health
alerts already ride its own health loop).
"""
import asyncio
import json
import time

_FLEET_ALERT_INTERVAL_S = None  # env-resolved at first tick (testable)
_FLEET_ALERT_STATE = {}
_BAD_HEALTH = ('stale-heartbeat', 'over-budget', 'no-container')
_FLEET_SEVERITY = {'stale-heartbeat': 'warning',
                   'over-budget': 'critical',
                   'no-container': 'warning'}


def _fleet_alert_interval():
    global _FLEET_ALERT_INTERVAL_S
    if _FLEET_ALERT_INTERVAL_S is None:
        try:
            _FLEET_ALERT_INTERVAL_S = max(
                60, int(_config('FLEET_ALERT_INTERVAL_S') or 300))
        except (TypeError, ValueError):
            _FLEET_ALERT_INTERVAL_S = 300
    return _FLEET_ALERT_INTERVAL_S


def _fleet_alert_route(vid):
    """Per-tenant channel list, env first then the repo .env. Unknown or
    unparsable values fall back to both channels; 'off' silences."""
    raw = (_config(f'FLEET_ALERT_ROUTE_{vid.upper()}') or 'telegram,email')
    val = raw.strip().lower()
    if val == 'off':
        return []
    channels = [c.strip() for c in val.split(',') if c.strip()]
    return [c for c in channels if c in ('telegram', 'email')] or \
        ['telegram', 'email']


def _fleet_push(vid, health, detail):
    """Tenant-tagged push on the tenant's configured channels. Each
    channel is a no-op when unconfigured; nothing here raises."""
    subject = f'[AI Think Tank] Village {vid}: {health}'
    body = detail
    sent = {}
    for channel in _fleet_alert_route(vid):
        if channel == 'email':
            sent['email'] = _send_player_email_sync(subject, body)
        elif channel == 'telegram':
            sent['telegram'] = send_player_telegram_sync(subject, body)
    print(f"[fleet-alert] {vid}: {health} pushed "
          f"{json.dumps(sent) if sent else '(route off)'}", flush=True)
    return sent


def _fleet_persist_alert(vid, severity, message):
    """The same health_alerts stream the dashboard reads, tenant-tagged
    through the category. Best-effort."""
    try:
        with _db() as conn:
            conn.execute(
                'INSERT INTO health_alerts (category, severity, message, ts)'
                ' VALUES (?, ?, ?, ?)',
                (f'village:{vid}', severity, message, time.time()))
    except Exception:
        pass


def _fleet_alert_tick():
    """One sweep: compute health per village, diff against the last
    known state, push + persist transitions. Returns the transitions
    taken (for tests and the startup log). A sweep that cannot even
    read the registry reports no transitions (fail-open; the next tick
    retries) -- a missing baseline is silent, never a false alarm."""
    try:
        return _fleet_alert_tick_inner()
    except Exception:
        return []


def _fleet_alert_tick_inner():
    try:
        customers_by_village = {}
        for c in _pilot_customers_view():
            if c.get('villageId'):
                customers_by_village[c['villageId']] = c
    except Exception:
        customers_by_village = {}
    now = time.time()
    seen = {}
    transitions = []
    _ensure_village_registry_table()
    with _db() as conn:
        rows = conn.execute(
            'SELECT id, name, api_base, created_at, last_heartbeat_at,'
            ' last_status, disabled, db_url FROM villages_registry'
            ' ORDER BY id').fetchall()
    for r in rows:
        try:
            row = _fleet_village_row(r, customers_by_village, now)
        except Exception:
            continue
        vid = row['id']
        seen[vid] = row['health']
        prev = _FLEET_ALERT_STATE.get(vid)
        _FLEET_ALERT_STATE[vid] = {'health': row['health'], 'at': now}
        if prev is None:
            continue  # first observation after boot baselines silently
        old, new = prev['health'], row['health']
        if old == new or new == 'disabled' or old == 'disabled':
            continue
        if new in _BAD_HEALTH:
            severity = _FLEET_SEVERITY[new]
            detail = (f"village {vid} ({row['name']}): {new} "
                      f"(source {row['source']}, "
                      f"api {row['apiBase'] or 'n/a'})")
            if row['customer']:
                detail += (f" -- customer {row['customer']['id']} "
                           f"used ${row['customer']['monthUsed']} of "
                           f"${row['customer']['budgetMonthUsd']}")
            _fleet_push(vid, new, detail)
            _fleet_persist_alert(vid, severity, detail)
            transitions.append((vid, old, new))
        elif old in _BAD_HEALTH and new == 'ok':
            detail = f"village {vid} ({row['name']}): recovered to ok"
            _fleet_persist_alert(vid, 'info', detail)
            transitions.append((vid, old, new))
    return transitions


async def _fleet_alert_loop():
    import serve as _serve
    if getattr(_serve, 'VILLAGE_MODE', False):
        return  # a village's own health loop covers it; parent-only
    while True:
        await asyncio.sleep(_fleet_alert_interval())
        try:
            transitions = await asyncio.to_thread(_fleet_alert_tick)
            if transitions:
                print(f'[fleet-alert] transitions: {transitions}',
                      flush=True)
        except Exception as exc:
            print(f'[fleet-alert] tick failed (fail-open): {exc}',
                  flush=True)
