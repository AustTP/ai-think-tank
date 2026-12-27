# Compliance gate API (2026-12-27): the HTTP surface for the deploy gate
# (core/compliance_gate.py). The tank's review checklist grades work; this
# endpoint family converts grades into a SHIPPING decision the same way the
# resale gate does for client-bound content -- fail-closed, before the
# irreversible action, not after.
#
#   POST /api/compliance/signoff         operator records a human sign-off
#   POST /api/compliance/forget-signoff  operator withdraws a sign-off
#   POST /api/compliance/check           gate verdict for one release
#   POST /api/compliance/deploy-proposal gate first; only a PASS registers
#                                        the 'deploy' confirmation proposal
#
# OPERATOR-gated (same gate as the clearance and registry endpoints: a
# player session, or a director/admin agent). The gate decision binds the
# release's checklist + review grades supplied by the CALLER -- the caller
# (player UI, operator script) reads them from the card it wants to ship;
# the server re-runs the deterministic evaluation so the decision, not the
# caller's summary, is what stands. Human requirements resolve from the
# durable sign-off store, never from the request body.
#
# deploy-proposal never deploys anything itself: on a pass it registers a
# two-phase confirmation (core/confirmations.py) that the operator confirms
# with an exact phrase; execution binds the same payload hash, so a changed
# release cannot ride an old approval.

from core import compliance_gate as compliance
from core.confirmations import propose as confirmations_propose


@app.post('/api/compliance/signoff')
async def compliance_signoff(request: Request):
    """Record an operator sign-off on one release requirement. Body:
    {releaseId, requirementKey, by?, note?}. `by` defaults to the gate
    actor. Latest-wins: re-signing replaces the previous entry."""
    authed, actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 -- malformed body is a refusal
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    release_id = (body.get('releaseId') or '').strip()
    key = (body.get('requirementKey') or '').strip()
    by = (body.get('by') or '').strip() or actor
    note = (body.get('note') or '').strip()
    if not release_id or not key:
        return JSONResponse({'error': 'releaseId and requirementKey '
                                      'are required'}, status_code=400)
    try:
        row = compliance.signoff(release_id, key, by, note)
    except Exception as error:  # noqa: BLE001 -- store refusal, not a pass
        return JSONResponse({'error': str(error)[:200]}, status_code=400)
    return JSONResponse({'signoff': row})


@app.post('/api/compliance/forget-signoff')
async def compliance_forget_signoff(request: Request):
    """Withdraw an operator sign-off (re-open the requirement). Body:
    {releaseId, requirementKey}."""
    authed, actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 -- malformed body is a refusal
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    release_id = (body.get('releaseId') or '').strip()
    key = (body.get('requirementKey') or '').strip()
    if not release_id or not key:
        return JSONResponse({'error': 'releaseId and requirementKey '
                                      'are required'}, status_code=400)
    compliance.forget(release_id, key)
    return JSONResponse({'forgotten': True, 'releaseId': release_id,
                         'requirementKey': key, 'actor': actor})


@app.post('/api/compliance/check')
async def compliance_check(request: Request):
    """Run the gate over one release. Body: {releaseId, checklist,
    grades}. Human requirements resolve from the recorded sign-off store;
    code/jev requirements resolve from the grades list (the review
    grader's shape). Returns the fail-closed verdict with every open
    requirement and its reason."""
    authed, _actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 -- malformed body is a refusal
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    release_id = (body.get('releaseId') or '').strip()
    if not release_id:
        return JSONResponse({'error': 'releaseId is required'},
                            status_code=400)
    checklist = body.get('checklist') or []
    grades = body.get('grades') or []
    try:
        decision = compliance.evaluate(checklist, grades,
                                       compliance.signoffs_for(release_id),
                                       allow_empty=bool(body.get('allowEmpty')))
    except Exception as error:  # noqa: BLE001 -- malformed inputs FAIL CLOSED
        return JSONResponse({'error': f'gate refused: {str(error)[:200]}'},
                            status_code=400)
    return JSONResponse({'releaseId': release_id, **decision})


@app.post('/api/compliance/deploy-proposal')
async def compliance_deploy_proposal(request: Request):
    """The deploy gate itself: run the gate, and ONLY on a pass register
    the 'deploy' confirmation proposal. Body: {releaseId, checklist,
    grades, note?, ttlS?}. The proposal's target carries the releaseId so
    the confirmation payload hash binds the exact release. A blocked gate
    returns 409 with every open requirement; nothing is proposed."""
    authed, actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 -- malformed body is a refusal
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    release_id = (body.get('releaseId') or '').strip()
    if not release_id:
        return JSONResponse({'error': 'releaseId is required'},
                            status_code=400)
    checklist = body.get('checklist') or []
    grades = body.get('grades') or []
    try:
        decision = compliance.evaluate(checklist, grades,
                                       compliance.signoffs_for(release_id),
                                       allow_empty=bool(body.get('allowEmpty')))
    except Exception as error:  # noqa: BLE001 -- malformed inputs FAIL CLOSED
        return JSONResponse({'error': f'gate refused: {str(error)[:200]}'},
                            status_code=400)
    if not decision['ok']:
        return JSONResponse({'error': 'compliance gate blocked',
                             'releaseId': release_id,
                             'open': decision['open'],
                             'total': decision['total']},
                            status_code=409)
    note = (body.get('note') or '').strip()[:500]
    target = {'releaseId': release_id}
    args = {'releaseId': release_id, 'proposedBy': actor,
            'note': note}
    try:
        proposal = confirmations_propose('deploy', target, args, actor,
                                         ttl_s=int(body.get('ttlS') or 0)
                                         or None)
    except Exception as error:  # noqa: BLE001 -- a proposal failure is not a pass
        return JSONResponse({'error': f'confirmation refused: '
                                      f'{str(error)[:200]}'},
                            status_code=400)
    return JSONResponse({'proposal': proposal, 'gate': decision,
                         'releaseId': release_id})
