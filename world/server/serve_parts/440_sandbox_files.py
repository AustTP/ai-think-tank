"""Deterministic sandbox file reads (2026-12-17, atel-derived).

Eleven days of action_log showed the same shell rituals typed hundreds of
times through the agentic /api/execute channel: a budget-aware context
dump 508 times by 14 different agents, a phantom-asset probe 130 times,
and dozens of single-file `[ -f ]` existence checks -- every one paying a
sandbox boot, a Jev classification, and a full agent round trip for what
is a pure deterministic read of the agent's own workspace. This endpoint
does that read on the HOST (the workspace directory is a plain host dir),
so the orchestrators and agents get the identical answer with zero docker,
zero classification, and zero model involvement. Read-only: nothing here
writes, and the walk never leaves the sandbox directory.
"""
_BUDGET_EXCERPT_KEEP = 6000
_BUDGET_EXCERPT_EDGE = 24000

import glob  # the stitched serve namespace imports os/time in 00_header; glob is local here


def _sandbox_budget_walk(sandbox_dir, budget=15000, patterns=None, priorities=None):
    """The exact semantics the 508-run shell loop had, as a function:
    include whole files until the budget is exhausted; an oversize file
    (> _BUDGET_EXCERPT_EDGE bytes) is head+tail excerpted with an explicit
    omission note; a file that would blow the budget is skipped WHOLE with
    a clear note -- never truncated mid-content. `priorities` are named
    files read FIRST (the 10_body_02 port read those whole before the
    general glob walk)."""
    budget = max(0, min(int(budget or 15000), SANDBOX_MAX_OUTPUT))
    globs = patterns if patterns else ('*.html', '*.js', '*.css', '*.py', '*.md')
    paths = []
    for pat in globs:
        paths.extend(sorted(glob.glob(os.path.join(sandbox_dir, pat))))
    seen = set()
    ordered = []
    for p in (priorities or []):
        cand = os.path.normpath(os.path.join(sandbox_dir, p))
        if (cand.startswith(os.path.normpath(sandbox_dir) + os.sep)
                and cand not in seen and os.path.isfile(cand)):
            seen.add(cand)
            ordered.append(cand)
    for p in paths:
        if p not in seen and os.path.isfile(p) and not os.path.islink(p):
            seen.add(p)
            ordered.append(p)
    total = 0
    parts = []
    for p in ordered:
        rel = os.path.relpath(p, sandbox_dir)
        try:
            size = os.path.getsize(p)
        except OSError:
            continue
        if size <= _BUDGET_EXCERPT_EDGE:
            if total + size > budget:
                parts.append(f'--- {rel} --- (skipped, over context budget)')
                continue
            with open(p, 'r', errors='replace') as f:
                text = f.read(_BUDGET_EXCERPT_EDGE)
            parts.append(f'--- {rel} ---\n{text}')
            total += len(text.encode('utf-8', errors='replace'))
        else:
            if total + 12000 > budget:
                parts.append(f'--- {rel} --- (skipped, over context budget)')
                continue
            with open(p, 'r', errors='replace') as f:
                head = f.read(_BUDGET_EXCERPT_KEEP)
            with open(p, 'r', errors='replace') as f:
                f.seek(max(0, size - _BUDGET_EXCERPT_KEEP))
                tail = f.read(_BUDGET_EXCERPT_KEEP)
            parts.append(f'--- {rel} --- (oversize: {size} bytes; head+tail excerpts, middle omitted)')
            parts.append(head + '\n[... ' + str(size - 12000) + ' bytes omitted ...]\n' + tail)
            total += 12000
    return '\n'.join(parts)


def _sandbox_files_existence(sandbox_dir, paths):
    """Existence mode for the old `[ -f p ] && echo PYEXISTS:p` probes and
    the phantom-asset check: exact per-path exists/bytes, relative to the
    sandbox root, traversal refused."""
    out = []
    for raw in (paths or [])[:64]:
        p = str(raw or '').strip()
        target = os.path.normpath(os.path.join(sandbox_dir, p))
        inside = (target == os.path.normpath(sandbox_dir)
                  or target.startswith(os.path.normpath(sandbox_dir) + os.sep))
        exists = inside and not os.path.islink(target) and os.path.isfile(target)
        try:
            size = os.path.getsize(target) if exists else None
        except OSError:
            size = None
        out.append({'path': p, 'exists': bool(exists), 'bytes': size})
    return out


def _sandbox_files_listing(sandbox_dir):
    """Top-level `ls -la` equivalent: entries with kind and size. The two
    `ls -la` context summaries (365 identical execute runs) only wanted a
    file inventory for the model, not permissions theater."""
    out = []
    try:
        entries = sorted(os.scandir(sandbox_dir), key=lambda e: e.name)
    except OSError:
        return out
    for e in entries:
        try:
            if e.is_file(follow_symlinks=False):
                out.append({'name': e.name, 'kind': 'file',
                            'bytes': e.stat(follow_symlinks=False).st_size})
            elif e.is_dir(follow_symlinks=False):
                out.append({'name': e.name, 'kind': 'dir'})
        except OSError:
            continue
    return out


@app.post('/api/sandbox/files')
async def sandbox_files(request: Request):
    if not EXECUTION_ENABLED:
        return JSONResponse({'error': 'Agent execution is disabled (AGENT_EXECUTION_ENABLED=false in .env)'}, status_code=403)
    body = await request.json()
    agent_id = body.get('agentId', 'unknown')
    if not _actor_is_authorized(request, agent_id):
        return JSONResponse({'error': 'a valid agent key for agentId is required'}, status_code=401)
    if not check_rate_limit(agent_id):
        return JSONResponse({'error': 'rate limited'}, status_code=429)
    try:
        sandbox_dir = _sandbox_dir_for(_village_sandbox_id(
            agent_id, body.get('sandboxId') or 'sandbox-unknown'))
    except (ValueError, RuntimeError) as e:
        return JSONResponse({'error': str(e)}, status_code=400)
    paths = body.get('paths')
    if paths is not None and not (isinstance(paths, list)
                                  and all(isinstance(p, str) for p in paths)):
        return JSONResponse({'error': 'paths must be a list of strings'}, status_code=400)
    patterns = body.get('patterns')
    if patterns is not None and not (isinstance(patterns, list)
                                     and all(isinstance(p, str) for p in patterns)
                                     and all('/' not in p and '..' not in p for p in patterns)):
        return JSONResponse({'error': 'patterns must be sandbox-relative glob strings'}, status_code=400)
    priorities = body.get('priorities')
    if priorities is not None and not (isinstance(priorities, list)
                                       and all(isinstance(p, str) for p in priorities)):
        return JSONResponse({'error': 'priorities must be a list of strings'}, status_code=400)
    budget = body.get('budgetBytes') or 15000
    t0 = time.monotonic()
    if paths:
        files = await asyncio.to_thread(_sandbox_files_existence, sandbox_dir, paths)
        result = {'allowed': True, 'sandboxId': body.get('sandboxId'),
                  'mode': 'existence', 'files': files,
                  'now': int(time.time()),
                  'nowIso': time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime()) + ' UTC'}
        log_action(agent_id, 'sandbox_files', {
            'sandboxId': body.get('sandboxId'), 'mode': 'existence',
            'paths': len(files),
            'exists': sum(1 for f in files if f['exists']),
            'ms': round((time.monotonic() - t0) * 1000, 1)},
            authorized=True)
        return JSONResponse(result)
    if body.get('list'):
        entries = await asyncio.to_thread(_sandbox_files_listing, sandbox_dir)
        result = {'allowed': True, 'sandboxId': body.get('sandboxId'),
                  'mode': 'list', 'entries': entries,
                  'now': int(time.time()),
                  'nowIso': time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime()) + ' UTC'}
        log_action(agent_id, 'sandbox_files', {
            'sandboxId': body.get('sandboxId'), 'mode': 'list',
            'entries': len(entries),
            'ms': round((time.monotonic() - t0) * 1000, 1)},
            authorized=True)
        return JSONResponse(result)
    context = await asyncio.to_thread(_sandbox_budget_walk, sandbox_dir, budget,
                                      patterns, priorities)
    result = {'allowed': True, 'sandboxId': body.get('sandboxId'),
              'mode': 'context', 'context': context, 'bytes': len(context),
              'now': int(time.time()),
              'nowIso': time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime()) + ' UTC'}
    log_action(agent_id, 'sandbox_files', {
        'sandboxId': body.get('sandboxId'), 'mode': 'context',
        'bytes': len(context),
        'ms': round((time.monotonic() - t0) * 1000, 1)},
        authorized=True)
    return JSONResponse(result)
