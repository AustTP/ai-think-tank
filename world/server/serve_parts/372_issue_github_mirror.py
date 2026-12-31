# GitHub issue mirror (operator direction, 2026-12-30): every issue the tank
# files in its internal Jira-style tracker is ALSO opened as a real GitHub
# issue on the watched repo, and the GitHub side follows the tank's status
# transitions (done/closed -> the GitHub issue closes with a comment;
# reopened -> it reopens). The mirror deliberately does NOT touch the tank's
# state blob: the key->GitHub mapping lives in a small side table here, the
# sweep reads state read-only, and every GitHub write is exactly-once through
# the external_writes ledger -- so a restart, a rate limit, or a crash can
# never double-create an issue and no blob writer ever races this one.
# GitHub is not a source of truth for the tank: filing in the tank UI or via
# an agent stays the only way work enters the pipeline. The mirror is an
# owner-facing window, which is why it is PARENT-process only (a village
# worker must never touch the owner's GitHub account).

import json
import time


def _issue_mirror_repo():
    return (_load_env().get('GITHUB_WATCH_REPO') or '').strip()


def _issue_repo_allowlist():
    """Repos the tank may open issues on (operator, 2026-12-30: the issue
    chain is repo-generic). GITHUB_ISSUE_REPOS is a comma-separated
    operator-managed allowlist; when unset, the default watch repo stands
    alone -- agents can never point issues at a repo the operator has not
    named."""
    raw = (_load_env().get('GITHUB_ISSUE_REPOS') or '').strip()
    repos = [r.strip() for r in raw.split(',') if r.strip()]
    default = _issue_mirror_repo()
    if default and default not in repos:
        repos.append(default)
    return repos


def _team_repo_map():
    """Operator-configured teamId -> repo defaults (GITHUB_REPO_BY_TEAM,
    JSON object), so work a team files about another repo's code lands on
    that repo without every filer having to remember the slug."""
    raw = (_load_env().get('GITHUB_REPO_BY_TEAM') or '').strip()
    try:
        data = json.loads(raw) if raw else {}
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def _mirror_repo_for(issue):
    """The GitHub repo this issue's mirror belongs to: the filer's explicit
    `githubRepo` wins, then the team's configured default, then the tank's
    own watch repo. Never falls back to ANY repo the operator has not
    allowlisted."""
    repo = (issue.get('githubRepo') or '').strip()
    if repo:
        return repo
    team = (issue.get('teamId') or '').strip()
    repo = (_team_repo_map().get(team) or '').strip()
    if repo:
        return repo
    return _issue_mirror_repo()


_ISSUE_MIRROR_LABEL = 'think-tank'
_ISSUE_MIRROR_INTERVAL_S = 120.0


def _ensure_gh_mirror_table(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS gh_issue_mirror (
        issue_key TEXT PRIMARY KEY,
        gh_number INTEGER NOT NULL,
        gh_url TEXT NOT NULL,
        gh_state TEXT NOT NULL,
        gh_title TEXT,
        repo TEXT,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    )''')
    # Issues mirrored before the repo column existed: they belong to the
    # default watch repo.
    cols = [r[1] for r in conn.execute('PRAGMA table_info(gh_issue_mirror)')]
    if 'repo' not in cols:
        conn.execute('ALTER TABLE gh_issue_mirror ADD COLUMN repo TEXT')


def _mirror_title(issue):
    key = issue.get('key') or 'issue'
    headline = (issue.get('title') or issue.get('summary') or '').strip()
    return f'[{key}] {headline}'[:220]


def _mirror_body(issue):
    lines = [f'**Tank issue:** `{issue.get("key")}` '
             f'({issue.get("type") or "?"}, team `{issue.get("teamId")}`)',
             '', (issue.get('summary') or '').strip(), '']
    description = issue.get('description')
    if isinstance(description, dict):
        story = (description.get('userStory') or '').strip()
        if story:
            lines += ['### User story', story, '']
        criteria = description.get('acceptanceCriteria') or []
        if criteria:
            lines.append('### Acceptance criteria')
            lines += [f'- {c}' for c in criteria]
            lines.append('')
        never = description.get('never') or []
        if never:
            lines.append('### NEVER')
            lines += [f'- {n}' for n in never]
            lines.append('')
    elif isinstance(description, str) and description.strip():
        lines += ['### Description', description.strip(), '']
    reporter = issue.get('reporterId') or 'player'
    lines.append(f'_Reported by {reporter} in the think tank; filed '
                 f'automatically. This mirror follows the tank: closing the '
                 f'tank issue closes this GitHub issue._')
    return '\n'.join(lines)[:60000]


def _gh_issue_labels(issue):
    labels = [_ISSUE_MIRROR_LABEL]
    team = (issue.get('teamId') or '').strip()
    if team:
        labels.append(f'team-{team}')
    kind = (issue.get('type') or '').strip()
    if kind:
        labels.append(f'type-{kind}')
    return labels[:8]


def _mirror_skip_reason(issue):
    """Why an issue must NOT become a GitHub issue, or None when it should
    (operator review, 2026-12-30: the public repos were filling with
    report-artifact issues). Only real WORK items belong there:

    - a spike's deliverable is a report, a meeting's is minutes, a task's
      is a note, a question's is an answer report -- all live in the
      tracker and the Library, not as GitHub issues;
    - the scan/audit lanes' report-artifact titles self-identify with a
      leading '#' -- skipped whatever their deliverable;
    - the type's own deliverable default fills a missing field (an issue
      filed before the deliverable column existed).

    The filter gates CREATION only: an issue that already has a mirror
    keeps its status sync, and an explicitly 'code' deliverable mirrors
    whatever the type is."""
    type_name = (issue.get('type') or '').strip().lower()
    deliverable = (issue.get('deliverable') or '').strip().lower()
    if not deliverable:
        try:
            import sim as _sim
            deliverable = (_sim._DELIVERABLE_BY_ISSUE_TYPE.get(type_name)
                           or 'code')
        except Exception:
            deliverable = 'code'
    if deliverable != 'code':
        return f'deliverable {deliverable!r} is not code'
    if str(issue.get('title') or '').lstrip().startswith('#'):
        return 'report-artifact title (leading #)'
    return None


def _mirror_one_issue(issue_key, issue):
    """Create the GitHub issue for one tank issue. Exactly-once through the
    external_writes ledger, so sweeps and restarts can never double-create.
    The target repo is the filer's explicit `githubRepo`, the team's
    configured default, or the tank's own watch repo (operator, 2026-12-30:
    the issue chain is repo-generic). Returns (github_dict, error)."""
    repo = _mirror_repo_for(issue)
    if not repo:
        return None, 'no repo configured'
    body = {'title': _mirror_title(issue), 'body': _mirror_body(issue),
            'labels': _gh_issue_labels(issue)}
    result, err, _replayed = external_write_once(
        'issue_github_mirror', issue_key,
        lambda: _gh_issue_create(repo, body), ttl_s=30 * 86400)
    if err:
        return None, err
    result['repo'] = repo
    return result, None


def _gh_issue_create(repo, body):
    data, err = _github_call(
        'POST', f'https://api.github.com/repos/{repo}/issues', body)
    if err:
        return None, err
    return ({'number': data.get('number'),
             'url': data.get('html_url'),
             'state': data.get('state') or 'open'}), None


def _gh_issue_set_state(number, state, comment=None, repo=None):
    repo = (repo or _issue_mirror_repo()).strip()
    if comment:
        _github_call(
            'POST',
            f'https://api.github.com/repos/{repo}/issues/{number}/comments',
            {'body': comment[:20000]})
    data, err = _github_call(
        'PATCH', f'https://api.github.com/repos/{repo}/issues/{number}',
        {'state': state})
    if err:
        return err
    return None


def _issue_github_mirror_once(now=None):
    """One mirror sweep over the tank's issues. Read-only on the state blob
    (the key->GitHub mapping lives in the side table), so it can never race
    a whole-blob save. Returns the number of GitHub writes it made."""
    now = time.time() if now is None else now
    if not _issue_repo_allowlist() or not GITHUB_TOKEN:
        return 0
    state = get_state_from_db('none') or {}
    issues = state.get('issues') or {}
    if not isinstance(issues, dict):
        return 0
    with _db() as conn:
        _ensure_gh_mirror_table(conn)
        conn.row_factory = None
        known = {r[0]: {'number': r[1], 'state': r[2], 'repo': r[3]}
                 for r in conn.execute(
                     'SELECT issue_key, gh_number, gh_state, repo '
                     'FROM gh_issue_mirror').fetchall()}
    writes = 0
    for key, issue in issues.items():
        if not isinstance(issue, dict) or not key:
            continue
        status = (issue.get('status') or 'open').strip().lower()
        if status not in ('open', 'in_progress', 'done', 'closed'):
            continue
        want = 'closed' if status in ('done', 'closed') else 'open'
        gh = known.get(key)
        if gh is None:
            if want == 'closed':
                continue  # a terminal issue predating the mirror stays history
            skip_reason = _mirror_skip_reason(issue)
            if skip_reason:
                # Exactly-once record so the sweep never re-logs a decided
                # skip, and the operator can see why a key never appeared.
                def _record_skip():
                    log_action(None, 'issue_mirror_skipped',
                               {'key': key, 'reason': skip_reason},
                               authorized=False)
                    return {'skipped': skip_reason}, None
                external_write_once('issue_github_mirror_skip', key,
                                    _record_skip, ttl_s=30 * 86400)
                continue
            result, err = _mirror_one_issue(key, issue)
            if err:
                if 'already in progress' in str(err):
                    continue
                log_action(None, 'issue_mirror_failed',
                           {'key': key, 'error': str(err)[:200]},
                           authorized=False)
                continue
            if not result or not result.get('number'):
                continue
            with _db() as conn:
                conn.execute(
                    'INSERT OR REPLACE INTO gh_issue_mirror (issue_key, '
                    'gh_number, gh_url, gh_state, gh_title, repo, '
                    'created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                    (key, result['number'], result.get('url') or '',
                     'open', _mirror_title(issue),
                     result.get('repo') or _mirror_repo_for(issue),
                     now, now))
            log_action(None, 'issue_mirrored',
                       {'key': key, 'number': result['number'],
                        'url': result.get('url')}, authorized=True)
            writes += 1
            continue
        if gh['state'] != want:
            comment = None
            if want == 'closed':
                comment = (f'Tank issue `{key}` reached `{status}`; the '
                           'mirror closes this GitHub issue. '
                           '(_think-tank issue mirror_)')
            err = _gh_issue_set_state(gh['number'], want, comment,
                                      repo=gh.get('repo'))
            if err:
                log_action(None, 'issue_mirror_status_failed',
                           {'key': key, 'error': str(err)[:200]},
                           authorized=False)
                continue
            with _db() as conn:
                conn.execute('UPDATE gh_issue_mirror SET gh_state = ?, '
                             'updated_at = ? WHERE issue_key = ?',
                             (want, now, key))
            log_action(None, 'issue_mirror_status',
                       {'key': key, 'number': gh['number'], 'state': want,
                        'from': gh['state']},
                       authorized=True)
            writes += 1
    return writes


def _issue_reopen_requeue(state, key, issue):
    """The action an operator reopen demands (operator, 2026-12-31): a
    fresh backlog request carrying the issue's own contract, so the owning
    scrum master re-grooms it into a real card -- a reopen must never just
    flip a status and end there."""
    req = {
        'id': f'iss-{key}',
        'filedBy': 'player',
        'title': issue.get('title') or issue.get('summary') or key,
        'issueTitle': issue.get('title') or None,
        'room': 'pressoffice',
        'reason': (f'Operator reopened GitHub issue for `{key}`; the '
                   'closure was judged wrong or premature. Re-groom this '
                   'card from its contract.'),
        'filedAt': int(time.time() * 1000),
        'status': 'pending',
        'origin': 'issue_reopened',
        'issueKey': key,
        'teamId': issue.get('teamId'),
        'issueType': issue.get('type') or 'bug',
        'deliverable': issue.get('deliverable'),
        'assignedTo': issue.get('assignedTo') or None,
        'approvedTools': issue.get('approvedTools'),
        'lane': issue.get('lane'),
        'githubRepo': issue.get('githubRepo'),
        'userStory': issue.get('userStory'),
        'acceptanceCriteria': issue.get('acceptanceCriteria'),
        'never': issue.get('never'),
    }
    state.setdefault('backlogRequests', []).append(req)
    try:
        import sim as _sim
        _sim.kick_refinement_now(state, issue.get('teamId'),
                                 int(time.time() * 1000))
    except Exception as exc:  # noqa: BLE001 -- the request is queued regardless
        log_action(None, 'issue_reopen_kick_failed',
                   {'key': key, 'error': str(exc)[:150]}, authorized=False)


_ISSUE_REOPEN_INTERVAL_S = 600.0
_ISSUE_REOPEN_LOOKBACK_S = 14 * 86400


def _issue_reopen_check_once(now=None):
    """Reverse sync (operator, 2026-12-31): the mirror is tracker->GitHub,
    but an operator can reopen a GitHub issue directly. Every 10 minutes,
    check the mirrors WE closed recently whose tracker issue is still
    terminal; a GitHub-side reopen reopens the tracker issue, re-queues the
    work, and logs the row the ops panel reads as rework. Read-only against
    GitHub for every issue that is still closed, so the common case costs
    one cheap GET per mirror."""
    now = time.time() if now is None else now
    if not _issue_repo_allowlist() or not GITHUB_TOKEN:
        return 0
    state = get_state_from_db('none') or {}
    issues = state.get('issues') or {}
    if not isinstance(issues, dict):
        return 0
    with _db() as conn:
        _ensure_gh_mirror_table(conn)
        rows = conn.execute(
            "SELECT issue_key, gh_number, repo FROM gh_issue_mirror "
            "WHERE gh_state = 'closed' AND updated_at > ? "
            'ORDER BY issue_key', (now - _ISSUE_REOPEN_LOOKBACK_S,)).fetchall()
    reopened = 0
    for key, number, repo in rows:
        issue = issues.get(key)
        if not isinstance(issue, dict):
            continue
        status = (issue.get('status') or 'open').strip().lower()
        if status not in ('done', 'closed'):
            continue  # tracker already open; nothing to sync
        data, err = _github_call(
            'GET', f'https://api.github.com/repos/{repo}/issues/{number}')
        if err or not isinstance(data, dict):
            continue
        if (data.get('state') or 'closed') == 'closed':
            continue
        # GitHub says open, tracker says terminal: the operator acted.
        changed, err2 = _mirror_reopen_tracker(key, issue)
        if err2:
            log_action(None, 'issue_mirror_reopen_failed',
                       {'key': key, 'number': number,
                        'error': str(err2)[:200]}, authorized=False)
            continue
        log_action(None, 'issue_mirror_reopened',
                   {'key': key, 'number': number, 'from': status,
                    'requeued': bool(changed)}, authorized=True)
        reopened += 1
    return reopened


def _mirror_reopen_tracker(key, issue):
    """Reopen one tracker issue through the sanctioned writer and re-queue
    its work, in ONE save (the request append happens before it). Returns
    (changed, error)."""
    import sim as _sim
    state = _state_begin()
    if not state:
        return False, 'state unavailable'
    try:
        live = (state.get('issues') or {}).get(key)
        if not isinstance(live, dict):
            return False, f'unknown issue: {key}'
        if (live.get('status') or 'open').strip().lower() not in ('done',
                                                                  'closed'):
            return False, None  # someone else reopened it first; nothing to do
        _sim.set_issue_status(state, key, 'open')
        _issue_reopen_requeue(state, key, live)
        save_state_to_db(state)
        return True, None
    finally:
        # The lock taken by _state_begin is released by save on success;
        # _state_abort is idempotent and covers every exception path -- a
        # leaked lock wedges every later state writer (CI run 52873799297).
        _state_abort()


async def _issue_reopen_loop():
    while True:
        await asyncio.sleep(_ISSUE_REOPEN_INTERVAL_S)
        try:
            await asyncio.to_thread(_issue_reopen_check_once)
        except Exception as exc:  # noqa: BLE001
            print(f'[issue-reopen] check failed: {exc}', flush=True)


async def _issue_mirror_loop():
    while True:
        await asyncio.sleep(_ISSUE_MIRROR_INTERVAL_S)
        try:
            await asyncio.to_thread(_issue_github_mirror_once)
        except Exception as exc:  # noqa: BLE001
            print(f'[issue-mirror] sweep failed: {exc}', flush=True)
