"""Operator kill switch + agent quarantine (2026-12-23, readiness G4, G8).

Two controls that did not exist before this part:

  * VILLAGE KILL SWITCH. `villages_registry.disabled` flips a village off
    at every door that matters: the parent refuses its relay cards
    (195) and serves no directives from its outbox (195), the heartbeat
    reply carries enabled=false so the village's own sim pauses itself
    (105_village_mode), and the org view shows the state (194).
  * AGENT QUARANTINE. `state['agents'][id]['quarantined']` plus a full
    credential wipe (the same revoke_agent_credentials sweep a fire
    uses) so a quarantined agent gets no assignment, honors no pin
    (170), and can present no standing key.

Public surface:
  POST /api/ops/villages/{id}/disable   {reason}
  POST /api/ops/villages/{id}/enable
  POST /api/ops/agents/{id}/quarantine  {reason}
  POST /api/ops/agents/{id}/unquarantine
  POST /api/ops/agents/{id}/revoke-key

Every mutation here is CONFIRMATION-GATED (confirmations.gate, 428 flow)
when REQUIRE_CONFIRMATION_FOR_EXECUTION holds: the G8 finding that no
mutating endpoint ever asked for a confirmation closes specifically for
the two most destructive controls the org has. /api/ops/ is unreachable
by agent api_call policy by construction, and the operator gate requires
a player session.
"""
import time

from fastapi import Request
from fastapi.responses import JSONResponse

from core.confirmations import (  # noqa: F401 -- exec-namespace names
    gate_finish,
)


def _quarantine_record_set(agent, actor, reason):
    agent['quarantined'] = {
        'by': actor or 'player',
        'reason': str(reason or '')[:400],
        'atMs': int(time.time() * 1000),
    }


def _quarantine_record_clear(agent):
    agent.pop('quarantined', None)


@app.post('/api/ops/villages/{village_id}/disable')
async def ops_village_disable(village_id: str, request: Request):
    return await _ops_village_set_state(village_id, request, True)


@app.post('/api/ops/villages/{village_id}/enable')
async def ops_village_enable(village_id: str, request: Request):
    return await _ops_village_set_state(village_id, request, False)


async def _ops_village_set_state(village_id: str, request: Request, disable: bool):
    from serve import (SESSION_COOKIE_NAME, log_action, verify_session,
                       _village_disabled, _ensure_village_registry_table)
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'player session required'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    _ensure_village_registry_table()
    action = 'villageDisable' if disable else 'villageEnable'
    confirmation_error, confirmation_id = _confirmation_gate_or_response(
        body if isinstance(body, dict) else {}, 'player', action,
        {'villageId': village_id}, {'disabled': disable})
    if confirmation_error:
        return confirmation_error
    try:
        from serve import _set_village_disabled
        ok = _set_village_disabled(village_id, disable)
    except Exception as exc:
        return JSONResponse({'error': f'registry write failed: {exc}'},
                            status_code=500)
    if not ok:
        return JSONResponse({'error': f'unknown village: {village_id}'},
                            status_code=404)
    log_action('player', 'village_kill_switch',
               {'villageId': village_id, 'disabled': disable,
                'reason': str((body or {}).get('reason') or '')[:300]},
               authorized=True)
    gate_finish(confirmation_id)
    return JSONResponse({'ok': True, 'villageId': village_id,
                         'disabled': disable,
                         'note': ('relay cards + directives refused; heartbeats '
                                  'reply enabled=false (village self-pauses)')
                         if disable else 'village re-enabled'})


@app.post('/api/ops/agents/{agent_id}/quarantine')
@_state_writer
async def ops_agent_quarantine(agent_id: str, request: Request):
    return await _ops_agent_quarantine_set(agent_id, request, True)


@app.post('/api/ops/agents/{agent_id}/unquarantine')
@_state_writer
async def ops_agent_unquarantine(agent_id: str, request: Request):
    return await _ops_agent_quarantine_set(agent_id, request, False)


async def _ops_agent_quarantine_set(agent_id: str, request: Request, quarantine: bool):
    from serve import log_action
    authed, actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}
    state = _state_begin()
    if not state:
        return JSONResponse({'error': 'state unavailable'}, status_code=503)
    agent = (state.get('agents') or {}).get(agent_id)
    if not isinstance(agent, dict):
        return JSONResponse({'error': f'unknown agent: {agent_id}'},
                            status_code=404)
    action = 'agentQuarantine' if quarantine else 'agentUnquarantine'
    confirmation_error, confirmation_id = _confirmation_gate_or_response(
        body, actor, action, {'agentId': agent_id},
        {'reason': body.get('reason') or ''})
    if confirmation_error:
        return confirmation_error
    if quarantine:
        _quarantine_record_set(agent, actor, body.get('reason'))
        note = 'no assignments or pins; standing credentials revoked'
    else:
        _quarantine_record_clear(agent)
        note = 'eligible again; credentials re-mint on first authorized use'
    try:
        save_state_to_db(state)
    finally:
        pass
    if quarantine:
        # Credentials go at quarantine time: the flag alone stops FUTURE
        # assignments but an exposed standing key would still pass
        # verify_agent_key until the flag was consulted everywhere.
        try:
            revoke_agent_credentials(agent_id)
        except Exception as exc:
            log_action(actor, 'agent_quarantine_revoke_error',
                       {'agentId': agent_id, 'error': str(exc)[:200]},
                       authorized=True)
    log_action(actor, action,
               {'agentId': agent_id, 'reason': body.get('reason') or ''},
               authorized=True)
    gate_finish(confirmation_id)
    return JSONResponse({'ok': True, 'agentId': agent_id,
                         'quarantined': quarantine, 'note': note})


@app.post('/api/ops/agents/{agent_id}/revoke-key')
async def ops_agent_revoke_key(agent_id: str, request: Request):
    from serve import log_action
    authed, actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}
    confirmation_error, confirmation_id = _confirmation_gate_or_response(
        body, actor, 'agentRevokeKey', {'agentId': agent_id}, {})
    if confirmation_error:
        return confirmation_error
    from serve import _db
    with _db() as conn:
        conn.execute('DELETE FROM agent_keys WHERE agent_id = ?', (agent_id,))
    log_action(actor, 'agent_key_revoked', {'agentId': agent_id},
               authorized=True)
    gate_finish(confirmation_id)
    return JSONResponse({'ok': True, 'agentId': agent_id,
                         'note': 'standing key deleted (re-mints on next '
                                 'authorized use)'})
