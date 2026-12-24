"""Village-worker mode (2026-11-06).

`serve.py --village=<id>` runs this process as ONE village against its OWN
database (THINK_TANK_DB_URL), reporting to the parent control plane
(THINK_TANK_PARENT_URL) by heartbeat. The operator's architecture:

    parent DB  -- org level: chief of staff, regional VP, bank, governance,
                  the village registry, the operator console.
    village DB -- one per village: that village's agents, teams, tasks,
                  wiki, sim tick. A village process dying never touches
                  another village.

This part installs the village-mode behaviors and NOTHING ELSE when the
main deployment runs (VILLAGE_MODE false: zero effect).

Gates in village mode:
  * the operator console (/login, the player-session surface) and the
    admin endpoints are REFUSED -- the parent is the operator surface;
  * agent-key routes stay open (the village's own workers need them).

Heartbeat (every minute, fire-and-forget): task/agent counts, sim
liveness, and any UNRESOLVED health alerts, posted to the parent's
registry endpoint with the shared THINK_TANK_PARENT_TOKEN. The parent
drops alert lines into the chief of staff's mailbox -- the org intake a
village cannot reach on its own.
"""
import asyncio
import json
import os
import time
import urllib.request

from fastapi import Request
from fastapi.responses import JSONResponse

from serve import VILLAGE_MODE, VILLAGE_ID, PARENT_URL

_HEARTBEAT_INTERVAL_S = 60


def _village_refuse_operator_surface():
    """In village mode the player console and admin endpoints do not exist:
    the parent process is the single operator surface."""
    if not VILLAGE_MODE:
        return

    @app.middleware('http')
    async def _village_gate(request: Request, call_next):
        path = request.url.path
        if path == '/login' or path.startswith('/api/admin') \
                or (path.startswith('/api/villages')
                    and not path.startswith('/api/villages-self')):
            return JSONResponse(
                {'error': 'this is a village worker; the operator surface '
                          'lives on the parent process'}, status_code=404)
        return await call_next(request)


_village_refuse_operator_surface()


def _village_heartbeat_agents():
    """The village's people, for the parent's cross-village directory
    (who lives here, what room they work in). Powers visiting and
    cross-village mail routing."""
    try:
        from serve import get_state_from_db
        state = get_state_from_db(archive_merge='none')
        out = []
        for row in (state.get('agentRoster') or []):
            if not isinstance(row, dict) or not row.get('id'):
                continue
            agent = (state.get('agents') or {}).get(row['id']) or {}
            out.append({
                'id': row['id'],
                'name': row.get('name') or row['id'],
                'role': row.get('role') or '',
                'room': agent.get('inRoom') or '',
            })
        return out[:60]
    except Exception:
        return []


def _village_heartbeat_payload():
    """A compact liveness + pressure snapshot from this village's own DB."""
    try:
        with _db() as conn:
            row = conn.execute(
                'SELECT blob FROM kv_state WHERE id=1').fetchone()
            alerts = conn.execute(
                'SELECT count(*) FROM health_alerts WHERE ts > ?',
                (time.time() - 24 * 3600,)).fetchone()
            state = json.loads(row[0]) if row else {}
            tasks = dict(state.get('tasks') or {})
            # task_live (2026-11-27): the blob carries no tasks once the
            # live rows are authoritative -- a raw-blob count would read 0
            # forever (the agents-count blind spot). Rows win over the
            # legacy blob copy, same authority as the reads. The query
            # MUST stay inside the _db() block: the wrapper closes the
            # connection on exit (live 2026-12-20: the merge after the
            # block ran on a closed handle and was silently skipped).
            try:
                for tid, b in conn.execute('SELECT id, blob FROM task_live'):
                    tasks[tid] = json.loads(b)
            except Exception:
                pass
        open_tasks = sum(
            1 for t in tasks.values()
            if isinstance(t, dict)
            and t.get('status') not in ('done', 'cancelled', 'abandoned'))
        # The active-work manifest (2026-12-24, operator cross-village
        # visibility): who is on what right now. Rides the SAME heartbeat
        # POST as the agents directory -- one beat, one channel, snapshot
        # semantics (the parent replaces each village's rows every beat).
        # Bounded: 25 active rows, short titles. A stale beat on the
        # parent's side is the honest signal, never a false "idle".
        active = []
        for tid, t in tasks.items():
            if not isinstance(t, dict):
                continue
            st = str(t.get('status') or '')
            if st not in ('walking', 'working', 'repairing', 'needs_review'):
                continue
            aid = t.get('assignedTo')
            if not aid:
                continue
            active.append({
                'agentId': str(aid),
                'taskId': str(tid),
                'title': str(t.get('title') or '')[:80],
                'taskType': str(t.get('taskType') or ''),
                'status': st,
                'startedAtMs': t.get('createdAt') or None,
            })
            if len(active) >= 25:
                break
        return {
            'ok': True,
            'villageId': VILLAGE_ID,
            'ts': time.time(),
            'openTasks': open_tasks,
            'queued': len(state.get('workQueue') or []),
            'alerts24h': alerts[0] if alerts else 0,
            'activeWorkCount': len(active),
            'work': active,
        }
    except Exception as exc:  # noqa: BLE001 -- a heartbeat must never crash
        return {'ok': False, 'villageId': VILLAGE_ID, 'ts': time.time(),
                'error': str(exc)[:200]}


def _village_due_visitors():
    """Visiting agents whose return time has come due, from the local
    live blobs (_visitReturnAt is stamped on arrival)."""
    import time as _time
    due = []
    try:
        from serve import _db
        with _db() as conn:
            rows = conn.execute(
                'SELECT id, blob FROM live_agent').fetchall()
        for rid, blob in rows:
            try:
                rat = (json.loads(blob) or {}).get('_visitReturnAt')
            except Exception:
                continue
            if rat and _time.time() * 1000 >= rat:
                due.append(rid)
    except Exception:
        pass
    return due


async def _village_fire_returns():
    """Walk due visitors home: fire the parent's return-visitor and do
    NOT await a response -- the parent stops THIS process to perform the
    surgery, so the loop simply resumes after the restart."""
    import urllib.request
    for agent_id in _village_due_visitors()[:3]:
        try:
            req = urllib.request.Request(
                f'{PARENT_URL}/api/villages/{VILLAGE_ID}/return-visitor',
                data=json.dumps({'agentId': agent_id}).encode(),
                method='POST',
                headers={'Content-Type': 'application/json',
                         'X-Parent-Token':
                         os.environ.get('THINK_TANK_PARENT_TOKEN') or ''})
            await asyncio.to_thread(urllib.request.urlopen, req, None, 10)
        except Exception:
            pass  # the parent owns the return from here


def _village_flush_spend_outbox(token):
    """Empty the village's priced-call outbox into the parent's customer
    ledger (G5 for spun-out villages). One POST per beat; on any failure
    the outbox is kept so the next beat retries. A capped drain bounds a
    pathological backlog; older calls beyond the cap are dropped (the
    village's own ledger still has them)."""
    import serve as _serve
    outbox = getattr(_serve, '_VILLAGE_SPEND_OUTBOX', None)
    if not outbox:
        return 0
    batch = list(outbox)[:500]
    del outbox[:len(batch)]
    try:
        req = urllib.request.Request(
            f'{PARENT_URL}/api/villages/{VILLAGE_ID}/spend',
            data=json.dumps({'calls': batch}).encode(),
            method='POST',
            headers={'Content-Type': 'application/json',
                     'X-Parent-Token': token})
        with urllib.request.urlopen(req, timeout=10):
            pass
        return len(batch)
    except Exception:
        # Refill what we drained so nothing is silently lost on a
        # transient parent error (at the head, preserving order).
        outbox[:0] = batch
        return 0


async def _village_heartbeat_loop():
    import urllib.request
    # os.environ first, then the repo .env (194's _heartbeat_token_ok
    # convention: a key added to .env after boot still counts without a
    # restart). A village launched without the env var keeps working off
    # the same file the parent validates against.
    token = (os.environ.get('THINK_TANK_PARENT_TOKEN')
             or _load_env().get('THINK_TANK_PARENT_TOKEN', ''))
    while True:
        await asyncio.sleep(_HEARTBEAT_INTERVAL_S)
        if not PARENT_URL:
            continue
        await _village_fire_returns()
        # G4 kill switch, read on the SAME beat (no second POST): the
        # parent's heartbeat reply carries enabled=false when the operator
        # disabled this village. The pause flag lives on the serve module
        # where the sim's assignment break (_credits_pause_blocks_assignment)
        # and automation_paused read it: the village stops assigning and
        # stops minting cards, no local state write needed. A failed or
        # dead-parent beat keeps the previous flag (fail-open at the
        # village, fail-closed at the parent's doors).
        try:
            body = json.dumps(
                {**_village_heartbeat_payload(),
                 'agents': _village_heartbeat_agents()}).encode()
            req = urllib.request.Request(
                f'{PARENT_URL}/api/villages/{VILLAGE_ID}/heartbeat',
                data=body, method='POST',
                headers={'Content-Type': 'application/json',
                         'X-Parent-Token': token})
            with await asyncio.to_thread(
                    urllib.request.urlopen, req, None, 10) as resp:
                reply = json.loads(await asyncio.to_thread(resp.read))
            import serve as _serve
            _serve._VILLAGE_PARENT_PAUSE = \
                (reply or {}).get('enabled') is False
            # The parent's per-customer budget status for THIS village
            # (G5, spun-out villages): the village's own state has no
            # pilotCustomers map, so its gate falls back to this snapshot.
            # Same staleness as the pause flag: at most one beat.
            _serve._VILLAGE_CUSTOMER_BUDGET = \
                (reply or {}).get('customerBudget') or None
            # Shared tenancy (2026-12-24): per-customer records with their
            # agents bindings, for the village's agent-keyed gate.
            _serve._VILLAGE_CUSTOMER_BUDGETS = \
                (reply or {}).get('customerBudgets') or []
        except Exception:
            pass  # the parent being down must never take the village down
        _village_flush_spend_outbox(token)
        # Consume the parent -> village outbox: org directives for THIS
        # village's people (chief-of-staff replies, routing decisions).
        # At-most-once: the parent deletes rows as it serves them.
        try:
            req = urllib.request.Request(
                f'{PARENT_URL}/api/villages/{VILLAGE_ID}/inbox',
                headers={'X-Parent-Token': token})
            resp = await asyncio.to_thread(
                urllib.request.urlopen, req, None, 10)
            items = json.loads(await asyncio.to_thread(resp.read)).get(
                'items') or []
            if items:
                _village_deliver_inbox(items)
        except Exception:
            pass


def _village_deliver_inbox(items):
    """Deliver org->village mail into local agents' mailboxes. Runs in the
    village process only; never wakes or blocks the sim."""
    try:
        from serve import _state_begin, _state_abort, save_state_to_db
        state = _state_begin()
        if not state:
            return
        try:
            agents = state.get('agents') or {}
            changed = False
            import time as _time
            now_ms = int(_time.time() * 1000)
            for item in items:
                agent = agents.get(item.get('to') or '')
                if not isinstance(agent, dict):
                    continue  # unknown recipient: dropped (parent was told)
                box = agent.setdefault('mailbox', [])
                box.append({
                    'kind': item.get('kind') or 'directive',
                    'read': False,
                    'ts': now_ms,
                    'text': f'Chief of staff (org): {item.get("text")}',
                })
                del box[:-200]
                changed = True
            if changed:
                save_state_to_db(state)
        finally:
            _state_abort()
    except Exception:
        pass


if VILLAGE_MODE:
    # The heartbeat rides the app's OWN lifespan (wrapped, not replaced):
    # @app.on_event is deprecated and conflicts with the custom lifespan
    # the app was built with -- the wrapper below composes with it and
    # keeps the heartbeat task's lifetime tied to the server's.
    import contextlib

    _village_orig_lifespan = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def _village_lifespan(app_):
        hb_task = asyncio.create_task(_village_heartbeat_loop())
        try:
            async with _village_orig_lifespan(app_):
                yield
        finally:
            hb_task.cancel()

    app.router.lifespan_context = _village_lifespan
