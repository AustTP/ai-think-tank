# Repo work pipeline (operator, 2026-12-30): the tank's whole work contract
# -- issue -> feature branch -> PR -> change request -> two-agent approval ->
# merge only on green CI -- now applies to ANY repo on the operator
# allowlist, not just the tank's own code. The structure mirrors
# selfedit_parts/40_part.py's PR contract for the tank repo:
#   building -> awaiting_validator -> awaiting_admin -> awaiting_ci
#     -> merged | failed
# A worker card executor clones an allowlisted repo, cuts a tank/ branch,
# commits, pushes, and opens the PR (agent tool actions in the repo tool);
# this module owns everything after the push: the approval chain (validator
# director, then the chief of staff -- identical chain, operator decision),
# the CI-gated squash-merge sweep, and close-on-red. Nothing here touches the
# tank's own dormancy windows: external repos do not run the tank, so there
# is no dormancy -- the CR is about approval + merge governance. Parent
# process only (a village never touches the owner's GitHub account).

import json
import re
import secrets
import time


def _repo_work_allowlist():
    # Same operator allowlist the issue chain uses (stitched sibling 372).
    return _issue_repo_allowlist()


_REPO_WORK_TTL_S = 30 * 86400
_REPO_WORK_MERGE_WAIT_S = 30 * 60  # same PR-wait budget as the tank's own PRs
_REPO_WORK_POLL_S = 60.0


def _repo_work_base_branches():
    """Operator-configured per-repo PR base branches (GITHUB_REPO_BASE_BRAN
    CHES, JSON object {"owner/repo": "dev"}). Repos with an environment flow
    (feature -> dev -> test/stage -> prod) name their integration branch and
    every work PR targets it; a repo without an entry falls back to its own
    default branch. The operator owns the map -- an agent never picks the
    branch changes merge into."""
    raw = (_load_env().get('GITHUB_REPO_BASE_BRANCHES') or '').strip()
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return {str(repo).strip(): str(base).strip()
            for repo, base in (data or {}).items()
            if str(repo).strip() and re.fullmatch(
                r'[A-Za-z0-9][A-Za-z0-9._/-]{0,100}', str(base).strip())}


def _ensure_repo_work_table(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS repo_work (
        id TEXT PRIMARY KEY,
        issue_key TEXT,
        repo TEXT NOT NULL,
        branch TEXT NOT NULL,
        status TEXT NOT NULL,
        pr_url TEXT,
        pr_number INTEGER,
        commit_sha TEXT,
        changed_files TEXT,
        validator TEXT,
        validator_status TEXT,
        validator_note TEXT,
        admin_agent TEXT,
        admin_status TEXT,
        admin_note TEXT,
        created_by TEXT,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        error TEXT,
        base_branch TEXT
    )''')
    # Work orders opened before the base-branch column existed: their PR
    # base was the repo's default branch (the only v1 behavior).
    cols = [r[1] for r in conn.execute('PRAGMA table_info(repo_work)')]
    if 'base_branch' not in cols:
        conn.execute('ALTER TABLE repo_work ADD COLUMN base_branch TEXT')


def _repo_work_row(conn, work_id):
    conn.row_factory = None
    return conn.execute(
        'SELECT id, issue_key, repo, branch, status, pr_url, pr_number, '
        'commit_sha, changed_files, validator, validator_status, '
        'validator_note, admin_agent, admin_status, admin_note, created_by, '
        'created_at, error, base_branch FROM repo_work WHERE id = ?',
        (work_id,)).fetchone()


def _row_dict(row):
    keys = ('id', 'issue_key', 'repo', 'branch', 'status', 'pr_url',
            'pr_number', 'commit_sha', 'changed_files', 'validator',
            'validator_status', 'validator_note', 'admin_agent',
            'admin_status', 'admin_note', 'created_by', 'created_at',
            'error', 'base_branch')
    out = dict(zip(keys, row))
    if out.get('changed_files'):
        try:
            out['changed_files'] = json.loads(out['changed_files'])
        except (TypeError, ValueError):
            pass
    return out


def _repo_work_state():
    # Read-only governance view (archive_merge='none'): the approval gates
    # only need the roster/authority tiers, never a state write.
    try:
        return get_state_from_db(archive_merge='none') or {}
    except Exception:  # noqa: BLE001 -- governance check must never crash the rung
        return {}


def repo_work_open(repo, issue_key=None, branch=None, base_branch=None,
                   by='player'):
    """Register a work order: one tank/ branch on one allowlisted repo.
    Refuses any repo the operator has not named. The PR base is the
    operator's per-repo configuration (or the repo's default branch) --
    callers may only PASS an already-resolved base, never choose one."""
    repo = (repo or '').strip()
    if repo not in _repo_work_allowlist():
        allow = _repo_work_allowlist()
        return False, {'error': f'repo {repo!r} is not allowlisted -- '
                                f'operator-managed repos: {", ".join(allow)}'}
    branch = (branch or '').strip()
    if not branch:
        base = (issue_key or 'work').strip() or 'work'
        branch = 'tank/' + base.lower().replace('_', '-')
    # A pushed ref must be a plain branch name: never starts with '-', no
    # whitespace/control characters (the repo tool's ref rule).
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,100}', branch):
        return False, {'error': 'branch must be a plain branch name '
                                '(no options, no spaces)'}
    base_branch = (base_branch or '').strip() or None
    if base_branch and not re.fullmatch(
            r'[A-Za-z0-9][A-Za-z0-9._/-]{0,100}', base_branch):
        return False, {'error': 'base_branch must be a plain branch name '
                                '(no options, no spaces)'}
    work_id = 'rwk-' + secrets.token_hex(5)
    now = time.time()
    with _db() as conn:
        _ensure_repo_work_table(conn)
        conn.execute(
            'INSERT INTO repo_work (id, issue_key, repo, branch, status, '
            'created_by, created_at, updated_at, base_branch) VALUES '
            '(?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (work_id, issue_key, repo, branch, 'building', (by or '')[:120],
             now, now, base_branch))
    log_action(None, 'repo_work_opened',
               {'repo': repo, 'branch': branch, 'base': base_branch,
                'issue': issue_key, 'by': by}, authorized=True)
    return True, {'ok': True, 'id': work_id, 'repo': repo, 'branch': branch,
                  'baseBranch': base_branch}


def repo_work_record_push(work_id, pr_url, pr_number, commit_sha,
                          changed_files=None, by='agent'):
    """The executor's tool action reports the pushed branch + opened PR; the
    change request enters the approval chain."""
    with _db() as conn:
        _ensure_repo_work_table(conn)
        row = _repo_work_row(conn, work_id)
        if not row:
            return False, {'error': 'unknown work id'}
        if row[4] not in ('building', 'awaiting_validator'):
            return False, {'error': f'work is {row[4]!r}, not open for a push'}
        conn.execute(
            "UPDATE repo_work SET status = 'awaiting_validator', pr_url = ?, "
            'pr_number = ?, commit_sha = ?, changed_files = ?, updated_at = ? '
            'WHERE id = ?',
            (pr_url, pr_number, commit_sha,
             json.dumps(list(changed_files or [])) if changed_files else None,
             time.time(), work_id))
    log_action(None, 'repo_work_pushed',
               {'pr': pr_url, 'sha': (commit_sha or '')[:12], 'by': by},
               authorized=True)
    return True, {'ok': True, 'id': work_id, 'status': 'awaiting_validator'}


def repo_work_validate(work_id, agent_id, approved, note=''):
    """The validator director's decision (first rung of the two-agent chain).
    Only a supervisor (director), regional VP, or the village chief may
    validate; the admin is excluded so the two rungs stay independent, the
    same exclusion the tank's own request-time check enforces."""
    agent_id = (agent_id or '').strip()
    if not agent_id:
        return False, {'error': 'an agent id is required'}
    state = _repo_work_state()
    if (governance.admin_change_request_enabled(state)
            and _is_admin(state, agent_id)):
        return False, {'error': 'the admin approves separately -- the '
                                'validator rung must be an independent '
                                'director or VP'}
    if not governance.is_change_request_validator(state, agent_id):
        return False, {'error': 'only a supervisor (director), a regional '
                                'VP, or the village chief may validate repo '
                                'work'}
    with _db() as conn:
        _ensure_repo_work_table(conn)
        row = _repo_work_row(conn, work_id)
        if not row:
            return False, {'error': 'unknown work id'}
        status = row[4]
        if status != 'awaiting_validator':
            return False, {'error': f'work is {status!r}, not awaiting a '
                                    'validator'}
        conn.execute(
            'UPDATE repo_work SET validator = ?, validator_status = ?, '
            'validator_note = ?, status = ?, updated_at = ? WHERE id = ?',
            (agent_id, 'approved' if approved else 'denied',
             (note or '')[:600],
             'awaiting_admin' if approved else 'denied', time.time(),
             work_id))
    log_action(None, 'repo_work_validated',
               {'by': agent_id, 'approved': bool(approved),
                'note': (note or '')[:200]}, authorized=True)
    if not approved:
        _repo_work_close_pr(work_id, 'validator denied')
        return True, {'ok': True, 'id': work_id, 'status': 'denied'}
    return True, {'ok': True, 'id': work_id, 'status': 'awaiting_admin'}


def repo_work_admin_approve(work_id, agent_id, approved, note=''):
    """The chief of staff's independent push approval (second rung). Only
    the admin agent may rung it."""
    agent_id = (agent_id or '').strip()
    if not agent_id:
        return False, {'error': 'an agent id is required'}
    if not _is_admin(_repo_work_state(), agent_id):
        return False, {'error': 'only the chief of staff (the admin) may '
                                'approve the admin rung'}
    with _db() as conn:
        _ensure_repo_work_table(conn)
        row = _repo_work_row(conn, work_id)
        if not row:
            return False, {'error': 'unknown work id'}
        if row[4] != 'awaiting_admin':
            return False, {'error': f'work is {row[4]!r}, not awaiting the '
                                    'admin approval'}
        conn.execute(
            'UPDATE repo_work SET admin_agent = ?, admin_status = ?, '
            'admin_note = ?, status = ?, updated_at = ? WHERE id = ?',
            (agent_id, 'approved' if approved else 'denied',
             (note or '')[:600],
             'awaiting_ci' if approved else 'denied', time.time(), work_id))
    log_action(None, 'repo_work_admin',
               {'by': agent_id, 'approved': bool(approved),
                'note': (note or '')[:200]}, authorized=True)
    if not approved:
        _repo_work_close_pr(work_id, 'admin denied')
        return True, {'ok': True, 'id': work_id, 'status': 'denied'}
    return True, {'ok': True, 'id': work_id, 'status': 'awaiting_ci'}


def _repo_work_close_pr(work_id, reason):
    """Best-effort PR close on a denied/failed work order; missing gh or an
    already-closed PR is fine."""
    try:
        import subprocess
        with _db() as conn:
            row = _repo_work_row(conn, work_id)
        if not row or not row[5]:
            return
        proc = subprocess.run(
            ['gh', 'pr', 'close', str(row[6]), '--repo', row[2],
             '--comment', reason[:400]], capture_output=True, timeout=60)
        if proc.returncode != 0:
            log_action(None, 'repo_work_close_failed',
                       {'reason': (proc.stderr or b'').decode()[-200:]},
                       authorized=False)
    except Exception as exc:
        log_action(None, 'repo_work_close_failed',
                   {'reason': str(exc)[:200]}, authorized=False)


def _repo_work_pr_checks(repo, pr_number):
    """(ok, err) for one PR's CI state on repo: the head commit's combined
    status AND its check runs must both be green. A repo with no configured
    checks reports green -- there, the two-agent approval is the gate."""
    data, err = _github_call(
        'GET', f'https://api.github.com/repos/{repo}/pulls/{pr_number}')
    if err:
        return None, err
    sha = (data.get('head') or {}).get('sha')
    if not sha:
        return None, 'PR has no head sha'
    status, err = _github_call(
        'GET', f'https://api.github.com/repos/{repo}/commits/{sha}/status')
    if err:
        return None, err
    state = (status or {}).get('state') or 'pending'
    if state == 'failure':
        return False, 'combined status: failure'
    checks, err = _github_call(
        'GET',
        f'https://api.github.com/repos/{repo}/commits/{sha}/check-runs'
        '?per_page=100')
    if err:
        return None, err
    runs = (checks or {}).get('check_runs') or []
    failing = [r.get('name') for r in runs
               if (r.get('status') == 'completed'
                   and r.get('conclusion') not in ('success', 'skipped',
                                                   'neutral'))]
    pending = [r.get('name') for r in runs if r.get('status') != 'completed']
    if failing:
        return False, 'failing checks: ' + ', '.join(failing[:5])
    if pending:
        return None, 'checks pending: ' + ', '.join(pending[:5])
    if state == 'pending':
        return None, 'combined status pending'
    return True, None


def repo_work_merge_sweep_once(now=None):
    """One sweep over open work orders: merge awaiting_ci orders whose PR is
    green, close red ones, and time out stale waits. Returns writes made."""
    now = time.time() if now is None else now
    if not _repo_work_allowlist() or not GITHUB_TOKEN:
        return 0
    writes = 0
    with _db() as conn:
        _ensure_repo_work_table(conn)
        conn.row_factory = None
        rows = conn.execute(
            "SELECT id, repo, pr_number, created_at, updated_at, status "
            'FROM repo_work WHERE status IN '
            "('building', 'awaiting_validator', 'awaiting_admin', "
            "'awaiting_ci')").fetchall()
    for row in rows:
        work_id, repo, pr_number, created, updated, status = row
        if status in ('awaiting_ci',):
            ok, err = _repo_work_pr_checks(repo, pr_number)
            if ok is None and err and 'pending' not in str(err):
                # Unverifiable (rate limit, network): not green, never guessed.
                if now - updated > _REPO_WORK_MERGE_WAIT_S:
                    _repo_work_fail(work_id,
                                    f'CI unverifiable past the wait budget: '
                                    f'{err}')
                    writes += 1
                continue
            if ok is None and err and 'pending' in str(err):
                if now - updated > _REPO_WORK_MERGE_WAIT_S:
                    _repo_work_fail(work_id, f'CI wait timeout: {err}')
                    writes += 1
                continue
            if ok is False:
                _repo_work_fail(work_id, f'CI red: {err}')
                writes += 1
                continue
            # Green + both approvals: squash-merge.
            data, err = _github_call(
                'PUT', f'https://api.github.com/repos/{repo}/pulls/'
                       f'{pr_number}/merge',
                {'merge_method': 'squash',
                 'commit_title': f'tank: merge {work_id}'})
            if err:
                _repo_work_fail(work_id, f'merge failed: {err}')
            else:
                with _db() as conn:
                    conn.execute(
                        "UPDATE repo_work SET status = 'merged', "
                        'updated_at = ?, error = NULL WHERE id = ?',
                        (time.time(), work_id))
                log_action(None, 'repo_work_merged',
                           {'repo': repo, 'pr': pr_number},
                           authorized=True)
                _repo_work_post_merge(repo, work_id)
            writes += 1
            continue
        # Approval waits also time out (validator/admin never came back).
        if now - updated > _REPO_WORK_MERGE_WAIT_S:
            _repo_work_fail(work_id, f'{status} wait timeout')
            writes += 1
    return writes


def _repo_work_fail(work_id, reason):
    # Guarded update: a sweep racing a denial must not overwrite a terminal
    # status (denied/merged) with failed.
    with _db() as conn:
        cur = conn.execute(
            "UPDATE repo_work SET status = 'failed', error = ?, "
            'updated_at = ? WHERE id = ? AND status NOT IN '
            "('merged', 'denied', 'failed')",
            (reason[:600], time.time(), work_id))
    if (cur.rowcount or 0) == 0:
        return
    _repo_work_close_pr(work_id, reason)
    log_action(None, 'repo_work_failed', {'reason': reason[:300]},
               authorized=False)


# ---------------------------------------------------------------------------
# Post-merge activity (operator, 2026-12-30): a merge into a repo the tank's
# runtime depends on may need the runtime refreshed -- villages run the tank
# repo through a bind mount and only pick up new code when their container
# restarts. GITHUB_REPO_POST_MERGE (JSON {"owner/repo": ["action", ...]})
# names the actions per repo; NOTHING runs for a repo the operator has not
# configured. Known actions live in _REPO_WORK_POST_MERGE; an unknown name
# is skipped and logged, never guessed.

_REPO_WORK_POST_MERGE_EXIT_DELAY_S = 2.0


def _repo_work_docker(argv, timeout):
    """The docker subprocess seam (tests stub this)."""
    import subprocess
    return subprocess.run(argv, capture_output=True, timeout=timeout)


def _repo_work_post_merge_actions():
    raw = (_load_env().get('GITHUB_REPO_POST_MERGE') or '').strip()
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return {str(repo).strip(): [str(a).strip() for a in actions
                                if str(a).strip()]
            for repo, actions in (data or {}).items()
            if str(repo).strip() and isinstance(actions, list)}


def _repo_work_post_merge(repo, work_id):
    actions = _repo_work_post_merge_actions().get(repo) or []
    if not actions:
        return
    # restart-tank kills this process; it always runs LAST so every other
    # action and the log row land first.
    ordered = [a for a in actions if a != 'restart-tank']
    if 'restart-tank' in actions:
        ordered.append('restart-tank')
    results = {}
    for action in ordered:
        handler = _REPO_WORK_POST_MERGE.get(action)
        if handler is None:
            results[action] = 'unknown action (skipped)'
            continue
        try:
            results[action] = handler()
        except Exception as exc:  # noqa: BLE001 -- one action never blocks the rest
            results[action] = f'failed: {exc}'
    log_action(None, 'repo_work_post_merge',
               {'repo': repo, 'work': work_id, 'results': results},
               authorized=True)
    return results


def _repo_work_restart_villages():
    """docker restart every RUNNING ai-village-* container on every fleet
    host.     A stopped container stays stopped; a fleet host whose docker
    endpoint is unreachable is recorded and never guessed at."""
    restarted, failed, hosts = [], [], []
    for host_name, entry in (_fleet_hosts() or {}).items():
        endpoint = (entry or {}).get('docker')
        if not endpoint or endpoint == 'local':
            argv = ['docker', 'ps', '--format', '{{.Names}}',
                    '--filter', 'name=ai-village-']
        else:
            argv = ['docker', '-H', endpoint, 'ps', '--format',
                    '{{.Names}}', '--filter', 'name=ai-village-']
        out = _repo_work_docker(argv, timeout=30)
        if out.returncode != 0:
            hosts.append(f'{host_name}: docker ps failed: '
                         f'{(out.stderr or b"").decode("utf-8", "replace")[-150:]}')
            continue
        names = [line.strip() for line in
                 out.stdout.decode('utf-8', 'replace').splitlines()
                 if line.strip() and line.strip().startswith('ai-village-')]
        if not names:
            continue
        for name in names:
            prefix = [] if (not endpoint or endpoint == 'local') \
                else ['-H', endpoint]
            proc = _repo_work_docker(['docker', *prefix, 'restart', name],
                                     timeout=180)
            if proc.returncode == 0:
                restarted.append(name)
            else:
                failed.append(f'{name}: '
                              f'{(proc.stderr or b"").decode("utf-8", "replace")[-120:]}')
    parts = []
    if restarted:
        parts.append('restarted ' + ', '.join(restarted))
    if failed:
        parts.append('FAILED: ' + '; '.join(failed))
    if hosts:
        parts.append('unreachable: ' + '; '.join(hosts))
    return ('; '.join(parts) or 'no running villages found (nothing to '
            'restart)')


def _repo_work_restart_tank():
    """The merged code lives in this process too: exit so systemd's
    Restart=always brings the parent back on the new code (the watchdog
    hard-exit pattern). Skipped under the test sandbox; the exit is
    scheduled on a short timer so the sweep's log row lands first."""
    if _state_io_test_mode():
        return 'skipped (test sandbox)'
    import threading

    def _exit_soon():
        time.sleep(_REPO_WORK_POST_MERGE_EXIT_DELAY_S)
        _sim_watchdog_exit(70)
    threading.Thread(target=_exit_soon, daemon=True).start()
    return f'process exit scheduled in {_REPO_WORK_POST_MERGE_EXIT_DELAY_S:.0f}s'


_REPO_WORK_POST_MERGE = {
    'restart-villages': _repo_work_restart_villages,
    'restart-tank': _repo_work_restart_tank,
}


async def _repo_work_merge_loop():
    while True:
        await asyncio.sleep(_REPO_WORK_POLL_S)
        try:
            await asyncio.to_thread(repo_work_merge_sweep_once)
        except Exception as exc:  # noqa: BLE001
            print(f'[repo-work] sweep failed: {exc}', flush=True)


# ---------------------------------------------------------------------------
# HTTP surface. The player surface mirrors the operator gate; the agent
# surface follows 220_create_issue.py's ELI-40 pattern (a key's owner is the
# principal). The approval rungs follow /api/selfedit/validate's shape
# (agentId in the body, X-Agent-Key in the header) and the GOVERNANCE lives
# in the core functions above -- the endpoints never decide authority.

@app.post('/api/repowork')
async def repo_work_open_ep(request: Request):
    """Open a repo work order: one tank/ branch on one allowlisted repo."""
    authed, actor = _operator_gate(request)
    if not authed:
        requester = _resolve_requester(request)
        if requester and requester != 'player':
            authed, actor = True, requester
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    ok, payload = await asyncio.to_thread(
        repo_work_open, (body.get('repo') or '').strip(),
        (body.get('issueKey') or '').strip() or None,
        (body.get('branch') or '').strip() or None, by=actor)
    return JSONResponse(payload, status_code=200 if ok else 400)


@app.post('/api/repowork/{work_id}/push')
async def repo_work_push_ep(request: Request, work_id: str):
    """A card executor reports the pushed branch and opened PR; the change
    request enters the approval chain."""
    authed, actor = _operator_gate(request)
    if not authed:
        requester = _resolve_requester(request)
        if requester and requester != 'player':
            authed, actor = True, requester
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    ok, payload = await asyncio.to_thread(
        repo_work_record_push, work_id,
        (body.get('prUrl') or '').strip(),
        body.get('prNumber') if isinstance(body.get('prNumber'), int)
        else None,
        (body.get('commitSha') or '').strip(),
        body.get('changedFiles') if isinstance(body.get('changedFiles'),
                                               list) else None,
        by=actor)
    return JSONResponse(payload, status_code=200 if ok else 400)


@app.post('/api/repowork/{work_id}/validate')
async def repo_work_validate_ep(request: Request, work_id: str):
    """The validator director's rung (same contract as /api/selfedit/validate)."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    agent_id = (body.get('agentId') or 'unknown')
    authorized = verify_agent_key(agent_id,
                                  request.headers.get('X-Agent-Key'))
    if not authorized:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    ok, payload = await asyncio.to_thread(
        repo_work_validate, work_id, agent_id, bool(body.get('approved')),
        body.get('note') if isinstance(body.get('note'), str) else '')
    return JSONResponse(payload, status_code=200 if ok else 400)


@app.post('/api/repowork/{work_id}/admin')
async def repo_work_admin_ep(request: Request, work_id: str):
    """The chief of staff's rung (second, independent approval)."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    agent_id = (body.get('agentId') or 'unknown')
    authorized = verify_agent_key(agent_id,
                                  request.headers.get('X-Agent-Key'))
    if not authorized:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    ok, payload = await asyncio.to_thread(
        repo_work_admin_approve, work_id, agent_id,
        bool(body.get('approved')),
        body.get('note') if isinstance(body.get('note'), str) else '')
    return JSONResponse(payload, status_code=200 if ok else 400)


@app.get('/api/repowork/list')
async def repo_work_list_ep(request: Request):
    """Open (non-terminal) work orders, newest first -- how a card executor
    or an approver finds the ids. A player session or a valid agent key."""
    authed, _actor = _operator_gate(request)
    if not authed and not _resolve_requester(request):
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    with _db() as conn:
        _ensure_repo_work_table(conn)
        conn.row_factory = None
        rows = conn.execute(
            "SELECT id, issue_key, repo, branch, status, pr_url, "
            'created_by, created_at, updated_at, error FROM repo_work '
            "WHERE status IN ('building', 'awaiting_validator', "
            "'awaiting_admin', 'awaiting_ci') ORDER BY created_at DESC "
            'LIMIT 200').fetchall()
    out = [{'id': r[0], 'issueKey': r[1], 'repo': r[2], 'branch': r[3],
            'status': r[4], 'prUrl': r[5], 'createdBy': r[6],
            'createdAt': r[7], 'updatedAt': r[8], 'error': r[9]}
           for r in rows]
    return JSONResponse({'work': out, 'count': len(out)})
