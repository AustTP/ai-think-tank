# Device bridge (operator, 2026-12-18): the tank's hands reach the
# operator's own machines through a call-home connector, NOT an inbound
# tunnel. The Mac runs world/tools/freefall_connector.py, which polls the
# tank over Tailscale and relays commands to a persistent `freefall mcp`
# (stdio) subprocess. The Mac always initiates the connection.
#
# Authority model (same philosophy as the news desk, 426):
# - observe: an agent can only see the operator's screen when its assigned
#   card lists `device_observe` in approvedTools -- the commit-tier grant in
#   core/tool_policy.py is the sanction. Screen FRAMES never cross the
#   bridge: the connector extracts text + a frame digest only.
# - act: operator-session-only in v1. Every queued act rides Freefall's own
#   safety gate on the Mac (confirmations for sends/deletes/payments still
#   apply there); the bridge adds the authority check, it does not replace
#   that gate.
# - The device token authorizes poll/results for its one device. It never
#   leaves the server except through the register response.

import uuid

_DEVICE_POLL_TIMEOUT_S = 25.0
_DEVICE_CLAIM_TTL_S = 120.0


def _device_ensure():
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('''CREATE TABLE IF NOT EXISTS devices (
            id TEXT PRIMARY KEY, token TEXT, kind TEXT, capabilities TEXT,
            status TEXT, last_seen REAL, created_at REAL)''')
        conn.execute('''CREATE TABLE IF NOT EXISTS device_commands (
            id TEXT PRIMARY KEY, device_id TEXT, kind TEXT, payload TEXT,
            status TEXT, result TEXT, requested_by TEXT, task_ref TEXT,
            created_at REAL, claimed_at REAL, done_at REAL)''')


def _device_enqueue(kind, device_id, payload, requested_by, task_ref=None):
    """One queued command. Returns the command id or an error string."""
    if kind not in ('observe', 'act', 'stop'):
        return None, "kind must be observe, act or stop"
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        device = conn.execute('SELECT * FROM devices WHERE id = ?',
                              (device_id,)).fetchone()
    if device is None:
        return None, f'unknown device "{device_id}"'
    caps = json.loads(device['capabilities'] or '[]')
    if kind == 'act' and 'act' not in caps:
        return None, 'device does not grant act'
    command_id = uuid.uuid4().hex
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('''INSERT INTO device_commands
            (id, device_id, kind, payload, status, requested_by, task_ref,
             created_at) VALUES (?, ?, ?, ?, 'pending', ?, ?, ?)''',
            (command_id, device_id, kind, json.dumps(payload or {}),
             requested_by, task_ref, time.time()))
    log_action(requested_by, 'device_command_queued',
               {'deviceId': device_id, 'kind': kind,
                'commandId': command_id, 'taskRef': task_ref},
               authorized=(requested_by == 'player'))
    return command_id, None


def _device_wait_result(command_id, timeout_s=_DEVICE_POLL_TIMEOUT_S):
    """Poll the queue for a finished command. Used by the executor thread;
    bounded so a dead connector degrades to a typed message, not a hang."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        with _db() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                'SELECT status, result FROM device_commands WHERE id = ?',
                (command_id,)).fetchone()
        if row is None:
            return {'ok': False, 'error': 'command vanished'}
        if row['status'] == 'done':
            try:
                return json.loads(row['result'] or '{}')
            except (TypeError, ValueError):
                return {'ok': False, 'error': 'unparseable device result'}
        if row['status'] in ('failed', 'expired'):
            return {'ok': False, 'error': f"command {row['status']}"}
        time.sleep(0.25)
    return {'ok': False, 'error': 'device did not answer in time '
                                   '(connector offline?)'}


def _device_from_request(request):
    token = request.headers.get('x-device-token', '')
    if not token:
        return None
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute('SELECT * FROM devices WHERE token = ?',
                           (token,)).fetchone()
    return row


@app.post('/api/device/register')
async def device_register(request: Request):
    """Operator registers a call-home device (once, from the operator
    session). Returns the device token exactly once; re-registering rotates
    it and the old token dies with the row update."""
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'operator session required'}, status_code=403)
    body = await request.json()
    device_id = str(body.get('deviceId') or '').strip()[:60]
    kind = str(body.get('kind') or 'macos-freefall')[:40]
    caps = [str(c)[:20] for c in (body.get('capabilities') or ['observe'])]
    if not device_id:
        return JSONResponse({'error': 'deviceId required'}, status_code=400)
    token = uuid.uuid4().hex + uuid.uuid4().hex
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('''INSERT INTO devices
            (id, token, kind, capabilities, status, last_seen, created_at)
            VALUES (?, ?, ?, ?, 'registered', NULL, ?)
            ON CONFLICT(id) DO UPDATE SET token = excluded.token,
                kind = excluded.kind, capabilities = excluded.capabilities,
                status = 'registered' ''',
            (device_id, token, kind, json.dumps(caps), time.time()))
    log_action('player', 'device_registered',
               {'deviceId': device_id, 'kind': kind, 'capabilities': caps},
               authorized=True)
    return JSONResponse({'ok': True, 'deviceId': device_id, 'token': token,
                         'note': 'store this token on the device; it '
                                 'authorizes poll/results for this device '
                                 'only and is not retrievable again'})


@app.get('/api/device/status')
async def device_status(request: Request):
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'operator session required'}, status_code=403)
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        devices = [dict(r) for r in
                   conn.execute('SELECT id, kind, capabilities, status, '
                                'last_seen FROM devices').fetchall()]
        pending = {r['device_id']: r['n'] for r in conn.execute(
            "SELECT device_id, COUNT(*) AS n FROM device_commands "
            "WHERE status IN ('pending','claimed') GROUP BY device_id"
        ).fetchall()}
        recent = [dict(r) for r in conn.execute(
            '''SELECT id, device_id, kind, status, requested_by, task_ref,
                      created_at, done_at FROM device_commands
               ORDER BY created_at DESC LIMIT 20''').fetchall()]
    for d in devices:
        d['capabilities'] = json.loads(d.get('capabilities') or '[]')
        d['pending'] = pending.get(d['id'], 0)
        d['ageLastSeenMin'] = (None if not d.get('last_seen') else
                               int((time.time() - d['last_seen']) / 60))
    return JSONResponse({'devices': devices, 'recent': recent})


@app.get('/api/device/poll')
async def device_poll(request: Request):
    device = _device_from_request(request)
    if device is None:
        return JSONResponse({'error': 'device token required'}, status_code=403)
    now = time.time()
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('UPDATE devices SET last_seen = ?, status = ? '
                     'WHERE id = ?', (now, 'active', device['id']))
        conn.execute('''UPDATE device_commands SET status = 'expired'
                        WHERE device_id = ? AND status = 'claimed'
                        AND claimed_at < ?''',
                     (device['id'], now - _DEVICE_CLAIM_TTL_S))
        pending = [dict(r) for r in conn.execute(
            '''SELECT id, kind, payload, requested_by, task_ref
               FROM device_commands WHERE device_id = ? AND status = 'pending'
               ORDER BY created_at LIMIT 8''', (device['id'],)).fetchall()]
        for cmd in pending:
            conn.execute("UPDATE device_commands SET status = 'claimed', "
                         'claimed_at = ? WHERE id = ?',
                         (now, cmd['id']))
    for cmd in pending:
        cmd['payload'] = json.loads(cmd.get('payload') or '{}')
    return JSONResponse({'commands': pending})


@app.post('/api/device/results')
async def device_results(request: Request):
    device = _device_from_request(request)
    if device is None:
        return JSONResponse({'error': 'device token required'}, status_code=403)
    body = await request.json()
    results = body.get('results') or []
    if not isinstance(results, list) or len(results) > 16:
        return JSONResponse({'error': 'results must be a list of <=16'},
                            status_code=400)
    stored = 0
    for entry in results:
        command_id = str(entry.get('commandId') or '')
        ok = bool(entry.get('ok'))
        payload = entry.get('payload')
        if not isinstance(payload, (dict, str)):
            payload = {'raw': payload}
        blob = json.dumps({'ok': ok, **(payload if isinstance(payload, dict)
                                         else {'text': payload})})[:20000]
        with _db() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT status FROM device_commands WHERE id = ? "
                'AND device_id = ?', (command_id, device['id'])).fetchone()
            if row is None or row['status'] not in ('claimed', 'pending'):
                continue
            conn.execute('''UPDATE device_commands
                            SET status = ?, result = ?, done_at = ?
                            WHERE id = ?''',
                         ('done' if ok else 'failed', blob, time.time(),
                          command_id))
            stored += 1
    return JSONResponse({'ok': True, 'stored': stored})


@app.post('/api/device/request')
async def device_request(request: Request):
    """Operator-initiated observe/act (player session). Agent-initiated
    observe goes through the device_observe tool, which is commit-tier."""
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'operator session required'}, status_code=403)
    body = await request.json()
    kind = str(body.get('kind') or 'observe')
    command_id, error = _device_enqueue(
        kind, str(body.get('deviceId') or ''), body, 'player')
    if error:
        return JSONResponse({'error': error}, status_code=400)
    result = await asyncio.to_thread(_device_wait_result, command_id)
    return JSONResponse({'ok': True, 'commandId': command_id,
                         'result': result})


@app.post('/api/device/agent/observe')
async def device_agent_observe(request: Request):
    """The device_observe tool's loopback path. The tool is commit-tier
    (core/tool_policy.py): an agent only gets here on a card whose
    approvedTools name it, i.e. an explicit operator grant. The agent key
    authenticates the caller; the grant already sanctioned the capability."""
    agent_id = (request.query_params.get('agentId') or '').strip()
    presented = request.headers.get('X-Agent-Key') or ''
    authed = bool(agent_id) and verify_agent_key(agent_id, presented) is True
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    question = str((body or {}).get('question') or '')[:300]
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        device = conn.execute(
            "SELECT id FROM devices WHERE status = 'active' "
            "AND capabilities LIKE '%observe%' ORDER BY last_seen DESC"
        ).fetchone()
    if device is None:
        return JSONResponse({
            'error': 'no registered device online (the operator must run the '
                     'connector on their machine and register it first)'},
            status_code=409)
    command_id, error = _device_enqueue(
        'observe', device['id'], {'question': question}, agent_id)
    if error:
        return JSONResponse({'error': error}, status_code=400)
    result = await asyncio.to_thread(_device_wait_result, command_id)
    return JSONResponse({'ok': bool(result.get('ok')),
                         'commandId': command_id, 'result': result})


_device_ensure()
