"""Pilot-customer control surface (2026-12-23, readiness G1/G5/G2/G3/G8).

The customer-side endpoints and the model-spend gate that consumes
`integrations.bank`'s customer ledger (bank_parts/40_customers.py), plus the
resale gate the library write path consults for client-bound deliverables.

Endpoints (all operator-session gated, same conventions as 397):
  GET  /api/pilot/customers                     -- ledger view
  POST /api/pilot/customers                     -- create/update {id, name, villageId, budgetMonthUsd, libraryNs}
  POST /api/pilot/customers/{id}/status         -- active|paused
  POST /api/pilot/customers/{id}/revenue        -- book inbound {amount, kind, note}

Gate wiring (call sites insert one line, same shape as the director gate):
  _customer_budget_gate(agent_id, model, service, authorized, lane)

Resale gate (G3/G8), consulted by write_library_file BEFORE a clients/ path
lands: injection flags block outright (the pending_review quarantine remains
the lane for flagged content), the trust-band + long-quote checklist refuses
unlicensable output, and a passed write is hashed into the customer
deliverables ledger (G2).
"""
import hashlib
import uuid

from fastapi import Request
from fastapi.responses import JSONResponse

from integrations.bank import (
    _customer_spend_status,
    _customer_spend_status_for_agent,
    _list_customer_revenue,
    _pilot_customer_map,
    _pilot_customers_view,
    _record_customer_deliverable,
    _record_customer_revenue,
    _record_usage_receipt,
    pilot_customer_cache_invalidate,
)

_CUSTOMER_APP = True  # marker for tests that assert the part exec'd


@app.post('/api/villages/{village_id}/spend')
async def village_spend_receipt(village_id: str, request: Request):
    """A SPUN-OUT village reports its priced calls so the parent's customer
    ledger and budget view cover them too (2026-12-23, G5 for the remote
    case). Each call is recorded as a usage receipt with an idempotency
    key built from the village's own receipt id -- the existing replay
    machinery applies it exactly once and resolves the __customer__
    dimension; no second accounting path is created. Failures keep the
    village's outbox (retry next beat); the village's own ledger stays
    the system of record for its own operations either way."""
    if not _parent_token_ok(request):
        return JSONResponse({'error': 'bad village token'}, status_code=401)
    if not _village_known(village_id):
        return JSONResponse({'error': f'unknown village {village_id}'},
                            status_code=404)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    calls = (body or {}).get('calls') if isinstance(body, dict) else None
    if not isinstance(calls, list) or not calls:
        return JSONResponse({'error': 'calls must be a non-empty list'},
                            status_code=400)
    recorded = 0
    try:
        for call in calls[:500]:
            if not isinstance(call, dict):
                continue
            try:
                cost = float(call.get('cost'))
            except (TypeError, ValueError):
                continue
            if not cost or cost < 0 or cost > 1_000:
                continue
            service = str(call.get('service') or '')[:64]
            if not service:
                continue
            key = str(call.get('key') or '')[:100]
            _record_usage_receipt(
                service, cost, village_id=village_id,
                agent_id=str(call.get('agentId') or '')[:64] or None,
                idempotency_key=(f'village:{village_id}:{key}'
                                 if key else None))
            recorded += 1
    except Exception:
        return JSONResponse({'error': 'receipt storage failed'},
                            status_code=500)
    # Apply what just landed NOW: the boot replay pass runs once per
    # process, so a plain ledger read would leave these receipts unapplied
    # until the next restart. The replay applies only applied=0 rows
    # exactly once, so calling it here is safe and idempotent.
    try:
        from integrations.bank import _replay_usage_receipts
        _replay_usage_receipts()
    except Exception:
        pass  # the next priced call's first-read replay picks them up
    return JSONResponse({'ok': True, 'recorded': recorded})


def _customer_budget_gate(agent_id, model, service, authorized, lane):
    """Per-customer monthly spend gate, same shape and position as
    `_director_budget_gate`: a pilot customer's village runs on the
    customer's OWN monthly budget (state['pilotCustomers'][id]
    .budgetMonthUsd). Once the customer's `__customer__/<id>` ledger bucket
    crosses the budget for the current month, FURTHER model calls for that
    village are refused -- other villages keep working. Returns the 429
    response to return, or None (no customer, budget unset, or under cap).
    Best-effort like every bank gate: an accounting hiccup never blocks.

    Shared tenancy (2026-12-24): in a SHARED village several customers'
    workers coexist, so the gate resolves the customer from the AGENT's
    binding first (`_customer_spend_status_for_agent`); only an unbound
    agent falls through to the village-keyed status (single-tenant
    behavior, unchanged). One renter over budget pauses that renter's
    workers, not the village."""
    if not agent_id:
        return None
    status = None
    try:
        status = _customer_spend_status_for_agent(agent_id)
    except Exception:
        status = None
    if not status:
        try:
            village_id = _sim_village_for_agent(agent_id)
        except Exception:
            village_id = None
        if not village_id:
            return None
        try:
            status = _customer_spend_status(village_id)
        except Exception:
            status = None
    if not status:
        return None
    log_action(agent_id, f'{lane}_customer_budget_blocked',
               {'customerId': status['customerId'], 'model': model,
                'service': service,
                'customerSpendUsd': status['used'],
                'customerBudgetUsd': status['cap']}, authorized=authorized)
    return JSONResponse({
        'error': (f"Customer {status['name']} has used its monthly budget "
                  f"(${status['cap']:.2f}); further model calls for their "
                  f"village are paused until the operator raises the budget."),
        'customerBudgetExhausted': True,
        'customerId': status['customerId'],
        'customerBudgetUsd': status['cap'],
        'customerSpendUsd': status['used'],
    }, status_code=429)


@app.get('/api/pilot/customers')
async def pilot_customers_view(request: Request):
    from serve import SESSION_COOKIE_NAME, log_action, verify_session
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'player session required'}, status_code=401)
    rows = _pilot_customers_view()
    for row in rows:
        row['revenue'] = _list_customer_revenue(row['id'], limit=25)
    return JSONResponse({'customers': rows})


@app.post('/api/pilot/customers')
@_state_writer
async def pilot_customers_register(request: Request):
    from serve import SESSION_COOKIE_NAME, log_action, verify_session
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'player session required'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    cid = str((body or {}).get('id') or '').strip()
    if not cid:
        return JSONResponse({'error': 'id is required'}, status_code=400)
    state = _state_begin()
    if not state:
        return JSONResponse({'error': 'state unavailable'}, status_code=503)
    try:
        customers = state.setdefault('pilotCustomers', {})
        if not isinstance(customers, dict):
            return JSONResponse({'error': 'pilotCustomers is not a map'}, status_code=500)
        now_ms = int(_time.time() * 1000)
        rec = customers.get(cid) if isinstance(customers.get(cid), dict) else {}
        rec['id'] = cid
        if 'name' in body:
            rec['name'] = str(body.get('name') or '').strip() or cid
        if 'villageId' in body:
            rec['villageId'] = str(body.get('villageId') or '').strip()
        if 'libraryNs' in body:
            rec['libraryNs'] = str(body.get('libraryNs') or '').strip()
        if 'agents' in body:
            # Shared-tenancy binding (2026-12-24): the agent ids this
            # customer owns in the village. Each binding moves that
            # agent's spend into THIS customer's ledger bucket and puts
            # the agent under this customer's budget gate; unbound
            # agents keep the village-keyed single-tenant behavior.
            raw_agents = body.get('agents')
            if isinstance(raw_agents, list):
                rec['agents'] = sorted({str(a).strip()[:64]
                                        for a in raw_agents
                                        if isinstance(a, str) and a.strip()})
            elif raw_agents is None:
                rec.pop('agents', None)
            else:
                return JSONResponse({'error': 'agents must be a list of '
                                              'agent ids'}, status_code=400)
        if 'budgetMonthUsd' in body:
            try:
                val = float(body.get('budgetMonthUsd'))
            except (TypeError, ValueError):
                return JSONResponse({'error': 'budgetMonthUsd must be a number'}, status_code=400)
            if val < 0 or val > 10_000:
                return JSONResponse({'error': 'budgetMonthUsd out of range'}, status_code=400)
            rec['budgetMonthUsd'] = round(val, 2)
        rec.setdefault('status', 'active')
        rec.setdefault('createdAt', now_ms)
        customers[cid] = rec
        save_state_to_db(state)
    finally:
        pass
    pilot_customer_cache_invalidate()
    log_action('player', 'pilot_customer_register',
               {'id': cid, 'villageId': rec.get('villageId')},
               authorized=True)
    return JSONResponse({'ok': True, 'customer': rec})


@app.post('/api/pilot/customers/{customer_id}/status')
@_state_writer
async def pilot_customers_status(customer_id: str, request: Request):
    from serve import SESSION_COOKIE_NAME, log_action, verify_session
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'player session required'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    status = str((body or {}).get('status') or '').strip().lower()
    if status not in ('active', 'paused'):
        return JSONResponse({'error': "status must be 'active' or 'paused'"},
                            status_code=400)
    state = _state_begin()
    if not state:
        return JSONResponse({'error': 'state unavailable'}, status_code=503)
    rec = (state.get('pilotCustomers') or {}).get(customer_id)
    if not isinstance(rec, dict):
        return JSONResponse({'error': f'unknown customer: {customer_id}'},
                            status_code=404)
    rec['status'] = status
    save_state_to_db(state)
    pilot_customer_cache_invalidate()
    log_action('player', 'pilot_customer_status',
               {'id': customer_id, 'status': status}, authorized=True)
    return JSONResponse({'ok': True, 'id': customer_id, 'status': status})


@app.post('/api/pilot/customers/{customer_id}/credentials')
async def pilot_customer_credentials_store(customer_id: str,
                                           request: Request):
    """Customer-provided API keys (2026-12-24): the operator stores a key
    the customer handed over, encrypted at rest, SCOPED to that
    customer's estate. Only that customer's bound agents can resolve it
    (`_credential_payload_for_agent`); the tank's own staff are refused;
    the plaintext never lands in logs or digests (the credential store
    never logs values). Values arrive in the request body and are sealed
    immediately."""
    from serve import SESSION_COOKIE_NAME, log_action, verify_session
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'player session required'}, status_code=401)
    state = _state_begin()
    if not state:
        return JSONResponse({'error': 'state unavailable'}, status_code=503)
    try:
        if customer_id not in (state.get('pilotCustomers') or {}):
            _state_abort(state)
            return JSONResponse({'error': f'unknown customer: {customer_id}'},
                                status_code=404)
        _state_abort(state)
    except Exception:
        _state_abort(state)
        raise
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    name = str((body or {}).get('name') or '').strip()[:100]
    service = str((body or {}).get('service') or '').strip()[:64]
    if not name or not service:
        return JSONResponse({'error': 'name and service are required'},
                            status_code=400)
    value = (body or {}).get('value')
    if not isinstance(value, (str, dict)) or not value:
        return JSONResponse({'error': 'value is required (string or '
                                      '{kind, token/username/password})'},
                            status_code=400)
    from serve import _store_credential
    _store_credential(name, service, value, status='active',
                      proposed_by='player', customer_id=customer_id)
    log_action('player', 'pilot_customer_credential_stored',
               {'customerId': customer_id, 'name': name,
                'service': service}, authorized=True)
    return JSONResponse({'ok': True, 'name': name, 'service': service,
                         'customerId': customer_id,
                         'note': 'encrypted at rest; scoped to this '
                                 "customer's estate"})


@app.get('/api/pilot/customers/{customer_id}/credentials')
async def pilot_customer_credentials_view(customer_id: str,
                                          request: Request):
    """Names + services + statuses only -- NEVER values (the same
    contract as the tank's own credential listing)."""
    from serve import SESSION_COOKIE_NAME, verify_session
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'player session required'}, status_code=401)
    state = _state_begin()
    if not state:
        return JSONResponse({'error': 'state unavailable'}, status_code=503)
    try:
        if customer_id not in (state.get('pilotCustomers') or {}):
            _state_abort(state)
            return JSONResponse({'error': f'unknown customer: {customer_id}'},
                                status_code=404)
        _state_abort(state)
    except Exception:
        _state_abort(state)
        raise
    from serve import _list_credentials
    rows = [r for r in _list_credentials()
            if _credential_customer(r['name']) == customer_id]
    return JSONResponse({'customerId': customer_id, 'credentials': rows})


@app.delete('/api/pilot/customers/{customer_id}')
@_state_writer
async def pilot_customers_remove(customer_id: str, request: Request):
    """Operator correction: drop a mis-registered customer. Its revenue
    and deliverable rows stay in Postgres (accounting history is never
    deleted); only the registry record and its budget gate go."""
    from serve import SESSION_COOKIE_NAME, log_action, verify_session
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'player session required'}, status_code=401)
    state = _state_begin()
    if not state:
        return JSONResponse({'error': 'state unavailable'}, status_code=503)
    customers = state.get('pilotCustomers')
    if not isinstance(customers, dict) or customer_id not in customers:
        return JSONResponse({'error': f'unknown customer: {customer_id}'},
                            status_code=404)
    customers.pop(customer_id)
    save_state_to_db(state)
    pilot_customer_cache_invalidate()
    log_action('player', 'pilot_customer_remove', {'id': customer_id},
               authorized=True)
    return JSONResponse({'ok': True, 'removed': customer_id})


@app.post('/api/pilot/customers/{customer_id}/revenue')
async def pilot_customers_revenue(customer_id: str, request: Request):
    from serve import SESSION_COOKIE_NAME, log_action, verify_session
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'player session required'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    try:
        amount = float((body or {}).get('amount'))
    except (TypeError, ValueError):
        return JSONResponse({'error': 'amount must be a number'}, status_code=400)
    if amount <= 0 or amount > 1_000_000:
        return JSONResponse({'error': 'amount out of range'}, status_code=400)
    rid = _record_customer_revenue(
        customer_id, amount, kind=(body or {}).get('kind'),
        note=(body or {}).get('note'))
    if not rid:
        return JSONResponse({'error': 'revenue not recorded'}, status_code=400)
    log_action('player', 'pilot_customer_revenue',
               {'id': customer_id, 'amountUsd': round(amount, 2),
                'kind': (body or {}).get('kind')}, authorized=True)
    return JSONResponse({'ok': True, 'id': rid,
                         'totalUsd': _customer_revenue_total(customer_id)})


# ---------------------------------------------------------------------------
# Resale gate for client-bound deliverables (G2/G3/G8).
# A write into a customer's library namespace passes three doors before it
# lands: injection flags refuse outright (G8 -- the flagged content keeps its
# existing pending_review quarantine path instead), the licensing checklist
# refuses unlicensable output (G3 -- trust bands + long unattributed quotes),
# and a passed write is hashed into the customer's deliverables ledger (G2).
# ---------------------------------------------------------------------------

_CLIENT_NS_SEGMENTS = ('clients',)


def _pilot_client_prefix(rel_path):
    """(engagement_name, prefix) when the path is inside a client
    namespace, else (None, None). Two shapes count: top-level
    `clients/<eng>/...` and a village-nested
    `villages/<vid>/clients/<eng>/...` (the village-namespacing layer)."""
    parts = [p for p in rel_path.split('/') if p]
    if len(parts) >= 3 and parts[0] in _CLIENT_NS_SEGMENTS:
        return parts[1], '/'.join(parts[:2]) + '/'
    if len(parts) >= 5 and parts[0] == 'villages' and parts[2] in _CLIENT_NS_SEGMENTS:
        return parts[3], '/'.join(parts[:4]) + '/'
    return None, None


def _pilot_customer_for_namespace(rel_path):
    """The customer record owning a client-namespace write path, matched by
    an explicit `libraryNs` first (exact path prefix), then by the customer
    id equal to the engagement directory name. None = no ledger for this
    directory (the gate then simply does not apply)."""
    try:
        eng, prefix = _pilot_client_prefix(rel_path)
        if not eng:
            return None
    except Exception:
        return None
    customers = _pilot_customer_map()['customers']
    for cid, rec in customers.items():
        if not isinstance(rec, dict):
            continue
        ns = str(rec.get('libraryNs') or '').strip().strip('/')
        if ns and (rel_path == ns or rel_path.startswith(ns + '/')):
            return cid, rec
    if eng in customers:
        return eng, customers[eng]
    return None


def _pilot_delivery_gate(agent_id, rel_path, content, source, authorized):
    """None = allow the write; a JSONResponse = refuse. Consulted for
    client-namespace paths only, so it adds zero cost anywhere else."""
    if not _pilot_client_prefix(rel_path or '')[0]:
        return None
    owner = _pilot_customer_for_namespace(rel_path)
    if not owner:
        return None
    cid, _rec = owner
    # Door 1 (G8): injection flags on client-bound content BLOCK, regardless
    # of the source marking -- the resale lane must never carry injected
    # instructions to a paying customer. Flagged content belongs in
    # pending_review/ (its existing quarantine), not in the client tree.
    try:
        injection = _external_content_flags(content)
    except Exception:
        injection = {'flags': [], 'score': 0}
    if injection['score']:
        log_action(agent_id, 'resale_gate_injection_blocked',
                   {'path': rel_path, 'customerId': cid,
                    'flags': injection['flags'], 'score': injection['score']},
                   authorized=authorized)
        return JSONResponse({
            'error': ('resale gate: this write carries prompt-injection '
                      'flags and cannot land in a client namespace; save it '
                      'to pending_review/ for operator review instead.'),
            'blockedBy': 'resaleGate',
            'reason': 'injection',
            'customerId': cid,
            'injectionFlags': injection['flags'],
            'injectionScore': injection['score'],
        }, status_code=409)
    if source == 'external':
        # External-sourced content keeps its existing forced pending_review
        # relocation (line above the gate); a client path should never be
        # fed straight from a fetched page.
        return JSONResponse({
            'error': 'resale gate: external-source content cannot be '
                     'delivered to a client namespace; review in '
                     'pending_review/ and re-save as firsthand.',
            'blockedBy': 'resaleGate', 'reason': 'externalSource',
            'customerId': cid,
        }, status_code=409)
    # Door 2 (G3): the licensing checklist. Fail closed: ANY checklist
    # error on a client path refuses the write (an operator can still
    # hand-carry the file; agents cannot bypass).
    try:
        import core.resale_check as _resale
        violations = _resale.resale_check(content, verdict=_url_trust_verdict)
    except Exception as exc:
        log_action(agent_id, 'resale_gate_error',
                   {'path': rel_path, 'customerId': cid, 'error': str(exc)[:200]},
                   authorized=authorized)
        return JSONResponse({
            'error': 'resale gate: licensing checklist could not run; '
                     'refusing the client write (fail closed).',
            'blockedBy': 'resaleGate', 'reason': 'checklistError',
            'customerId': cid,
        }, status_code=409)
    if violations:
        log_action(agent_id, 'resale_gate_checklist_blocked',
                   {'path': rel_path, 'customerId': cid,
                    'violations': violations[:8]}, authorized=authorized)
        return JSONResponse({
            'error': ('resale gate: the licensing checklist refused this '
                      'client-bound write; fix the cited sources/quotes.'),
            'blockedBy': 'resaleGate', 'reason': 'licensing',
            'customerId': cid,
            'violations': violations,
        }, status_code=409)
    return None


def _pilot_record_delivery(agent_id, rel_path, content):
    """Best-effort deliverables-ledger entry for a PASSED client write
    (G2). Never raises into the write path that already succeeded."""
    try:
        if not _pilot_client_prefix(rel_path or '')[0]:
            return
        owner = _pilot_customer_for_namespace(rel_path)
        if not owner:
            return
        cid, _rec = owner
        _record_customer_deliverable(cid, rel_path, content, agent_id)
        log_action(agent_id, 'pilot_deliverable',
                   {'path': rel_path, 'customerId': cid,
                    'sha256': hashlib.sha256(
                        (content or '').encode('utf-8')).hexdigest()},
                   authorized=True)
    except Exception:
        pass
