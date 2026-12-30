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


_ISSUE_MIRROR_LABEL = 'think-tank'
_ISSUE_MIRROR_INTERVAL_S = 120.0


def _ensure_gh_mirror_table(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS gh_issue_mirror (
        issue_key TEXT PRIMARY KEY,
        gh_number INTEGER NOT NULL,
        gh_url TEXT NOT NULL,
        gh_state TEXT NOT NULL,
        gh_title TEXT,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    )''')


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


def _mirror_one_issue(issue_key, issue):
    """Create the GitHub issue for one tank issue. Exactly-once through the
    external_writes ledger, so sweeps and restarts can never double-create.
    Returns (github_dict, error) with the created issue or the replayed one."""
    repo = _issue_mirror_repo()
    if not repo:
        return None, 'no repo configured'
    body = {'title': _mirror_title(issue), 'body': _mirror_body(issue),
            'labels': _gh_issue_labels(issue)}
    result, err, _replayed = external_write_once(
        'issue_github_mirror', issue_key,
        lambda: _gh_issue_create(repo, body), ttl_s=30 * 86400)
    if err:
        return None, err
    return result, None


def _gh_issue_create(repo, body):
    data, err = _github_call(
        'POST', f'https://api.github.com/repos/{repo}/issues', body)
    if err:
        return None, err
    return ({'number': data.get('number'),
             'url': data.get('html_url'),
             'state': data.get('state') or 'open'}), None


def _gh_issue_set_state(number, state, comment=None):
    repo = _issue_mirror_repo()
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
    repo = _issue_mirror_repo()
    if not repo or not GITHUB_TOKEN:
        return 0
    state = get_state_from_db('none') or {}
    issues = state.get('issues') or {}
    if not isinstance(issues, dict):
        return 0
    with _db() as conn:
        _ensure_gh_mirror_table(conn)
        conn.row_factory = None
        known = {r[0]: {'number': r[1], 'state': r[2]}
                 for r in conn.execute(
                     'SELECT issue_key, gh_number, gh_state '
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
                    'gh_number, gh_url, gh_state, gh_title, created_at, '
                    'updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
                    (key, result['number'], result.get('url') or '',
                     'open', _mirror_title(issue), now, now))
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
            err = _gh_issue_set_state(gh['number'], want, comment)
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
                       {'key': key, 'number': gh['number'], 'state': want},
                       authorized=True)
            writes += 1
    return writes


async def _issue_mirror_loop():
    while True:
        await asyncio.sleep(_ISSUE_MIRROR_INTERVAL_S)
        try:
            await asyncio.to_thread(_issue_github_mirror_once)
        except Exception as exc:  # noqa: BLE001
            print(f'[issue-mirror] sweep failed: {exc}', flush=True)
