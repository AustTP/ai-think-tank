"""Operator undoable cancel for QUEUED work cards (Command pattern).

The live-card cancel endpoint (397) covers tasks that already exist in the
task forest. A card still sitting in state['workQueue'] had no sanctioned
path: operators dropped one with ad-hoc out-of-process state edits, which
are invisible to the running server until restart and leave no action-log
entry. These endpoints make the operation first-class.

A cancel removes the card from the queue and parks the full card object in
state['cancelledWorkQueue'] under a ticket. The ticket is the undo handle:
restore puts the identical object back (minus the cancel status fields), so
the decision is reversible and auditable. Both endpoints are player-session
or director/admin gated, wrapped in @_state_writer, and log an action with
the actor, reason, and the complete original card.

Queue entries carry no stable id (see 010_external_write_once.py:454), so
the cancel takes a list index and an optional `expect` map. The map must
match the card at that index (title/id/requestId/phase/teamId are the usual
keys); a stale board that shifted between read and click gets a 409 with
the current values instead of cancelling the wrong card.
"""
import time as _wq_time

_CANCELLED_WORK_QUEUE_KEY = 'cancelledWorkQueue'
_CANCELLED_WORK_QUEUE_CAP = 100


def _wq_append_event(item, kind, detail, actor):
    hist = item.setdefault('history', [])
    if not isinstance(hist, list):
        hist = item['history'] = []
    hist.append({
        'ts': int(_wq_time.time() * 1000),
        'kind': kind,
        'by': actor,
        'detail': (detail or '')[:400],
    })


def _wq_snapshot(item, keys):
    return {k: item.get(k) for k in keys}


@app.post('/api/work-queue/{index}/cancel')
@_state_writer
async def cancel_queued_work_card(index: int, request: Request):
    """Cancel a card still in the work queue: remove it, park the full
    object under a ticket in cancelledWorkQueue, and log the actor and
    reason. `expect` (optional) must match the card at that index before
    anything is mutated. Restoring with the ticket is an exact undo."""
    authed, actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    reason = str(body.get('reason') or '').strip()[:300] or (
        'operator cancelled queued card')
    expect = body.get('expect')
    if expect is not None and not isinstance(expect, dict):
        return JSONResponse({'error': 'expect must be an object'}, status_code=400)
    state = _state_begin()
    if not state:
        return JSONResponse({'error': 'state unavailable'}, status_code=503)
    queue = state.get('workQueue')
    if not isinstance(queue, list):
        return JSONResponse({'error': 'workQueue unavailable'}, status_code=503)
    if index < 0 or index >= len(queue):
        return JSONResponse({'error': f'workQueue index out of range: {index}',
                             'queueLength': len(queue)}, status_code=404)
    item = queue[index]
    if not isinstance(item, dict):
        return JSONResponse({'error': f'workQueue[{index}] is not a card'}, status_code=409)
    if str(item.get('status') or '') in ('cancelled', 'done', 'abandoned'):
        return JSONResponse({'error': f'workQueue[{index}] is already '
                                      f'{item.get("status")}'}, status_code=409)
    if expect:
        current = _wq_snapshot(item, expect.keys())
        for key, value in expect.items():
            if str(current.get(key) or '') != str(value or ''):
                return JSONResponse({'error': f'expect[{key}] does not match '
                                              f'workQueue[{index}]',
                                     'index': index, 'current': current,
                                     'expected': expect}, status_code=409)
    cancelled = state.get(_CANCELLED_WORK_QUEUE_KEY)
    if not isinstance(cancelled, list):
        cancelled = state[_CANCELLED_WORK_QUEUE_KEY] = []
    now_ms = int(_wq_time.time() * 1000)
    ticket = f'wqc-{now_ms}-{len(cancelled)}'
    original = dict(item)
    item['status'] = 'cancelled'
    item['cancelledAt'] = now_ms
    item['cancelledBy'] = actor
    item['cancelledReason'] = reason
    item['note'] = reason
    item['cancelTicket'] = ticket
    _wq_append_event(item, 'operator_queue_cancel', reason, actor)
    queue.pop(index)
    cancelled.append(item)
    while len(cancelled) > _CANCELLED_WORK_QUEUE_CAP:
        cancelled.pop(0)
    state['workQueue'] = queue
    state[_CANCELLED_WORK_QUEUE_KEY] = cancelled
    save_state_to_db(state)
    log_action(actor, 'work_queue_card_cancel', {
        'ticket': ticket, 'index': index, 'actor': actor, 'reason': reason,
        'title': original.get('title'), 'requestId': original.get('requestId'),
        'phase': original.get('phase'), 'teamId': original.get('teamId'),
        'card': original,
    }, authorized=True)
    return JSONResponse({'ok': True, 'ticket': ticket, 'index': index,
                         'title': original.get('title'), 'reason': reason,
                         'queueLength': len(queue)})


@app.post('/api/work-queue/restore')
@_state_writer
async def restore_queued_work_card(request: Request):
    """Undo a queued-card cancel by ticket. The parked card is restored
    byte-for-byte from the ticket record (cancel status fields removed, an
    audit event appended) and put back at the tail of the work queue."""
    authed, actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    ticket = str(body.get('ticket') or '').strip()
    if not ticket:
        return JSONResponse({'error': 'ticket required'}, status_code=400)
    reason = str(body.get('reason') or '').strip()[:300] or (
        'operator restored cancelled queued card')
    state = _state_begin()
    if not state:
        return JSONResponse({'error': 'state unavailable'}, status_code=503)
    cancelled = state.get(_CANCELLED_WORK_QUEUE_KEY)
    if not isinstance(cancelled, list):
        return JSONResponse({'error': 'no cancelled queued cards'}, status_code=404)
    found = next((i for i, c in enumerate(cancelled)
                  if isinstance(c, dict) and c.get('cancelTicket') == ticket), None)
    if found is None:
        return JSONResponse({'error': f'unknown cancel ticket: {ticket}'}, status_code=404)
    item = dict(cancelled.pop(found))
    for key in ('status', 'cancelledAt', 'cancelledBy', 'cancelledReason',
                'note', 'cancelTicket'):
        item.pop(key, None)
    _wq_append_event(item, 'operator_queue_restore', reason, actor)
    queue = state.get('workQueue')
    if not isinstance(queue, list):
        queue = state['workQueue'] = []
    queue.append(item)
    state[_CANCELLED_WORK_QUEUE_KEY] = cancelled
    save_state_to_db(state)
    log_action(actor, 'work_queue_card_restore', {
        'ticket': ticket, 'actor': actor, 'reason': reason,
        'title': item.get('title'), 'requestId': item.get('requestId'),
        'phase': item.get('phase'), 'teamId': item.get('teamId'),
        'queueIndex': len(queue) - 1,
    }, authorized=True)
    return JSONResponse({'ok': True, 'ticket': ticket,
                         'index': len(queue) - 1,
                         'title': item.get('title'), 'reason': reason,
                         'queueLength': len(queue)})
