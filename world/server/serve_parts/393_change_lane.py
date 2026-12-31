# Change lane (operator, 2026-11-22): the tank's own merge-request pipeline.
# A worker finishes a deliverable=code card (codePublished), the lane turns
# that workspace's HEAD into a tank/<taskId> branch, opens a PR, waits for
# CI, then routes by risk class:
#   docs/tests-only  -> auto-merge on green CI (approval record as a PR
#                       comment; GitHub forbids the author approving formally)
#   code             -> Jev quorum review of the diff. Confident approve
#                       merges; confident deny closes the PR with the reason;
#                       unsure escalates through _director_second_opinion,
#                       which ends in an owner escalation (the existing
#                       token-gated email link) and leaves the PR open.
# Deliberately NOT in v1: branch protection on main (the tank still lands
# hotfixes by direct push; revisit once this lane is the norm). Rollback of
# any merged change is a revert PR through the same lane.
#
# The worker lane that produced tonight's failed loop stays untouched -- this
# lane only lifts VALIDATED completions (codePublished), it never authors.
# Every gate is fail-closed: any error marks the job failed in action_log and
# the sim keeps running.

import asyncio
import json
import re
import subprocess
import time
import urllib.request
import sys
from collections import deque


_CHANGE_LANE_ENABLED = str(
    (_load_env().get('CHANGE_LANE_ENABLED') or '1')).lower() not in ('0', 'false', 'no')
_CHANGE_LANE_MAX_PER_DAY = int(_load_env().get('CHANGE_LANE_MAX_PER_DAY') or 6)
_CHANGE_LANE_CI_TIMEOUT_S = int(_load_env().get('CHANGE_LANE_CI_TIMEOUT_S') or 1800)
# Review resilience (operator direction 2026-11-22): the free model pool
# wobbles; a change request must survive that. Jev retries on HARD failures
# (exception or malformed verdict); a None/unsure verdict is a VALID outcome
# that routes to the director chain unretried. If the review cannot convene
# after all attempts, the PR stays open and the owner is escalated directly.
_CHANGE_LANE_REVIEW_ATTEMPTS = 3
_CHANGE_LANE_RETRY_BACKOFF_S = 60
# Sandbox proof gate: how long the in-sandbox pytest slice may run.
# A value of 0 disables the gate entirely; blank/unset means 600s.
_CHANGE_LANE_LOCAL_TEST_TIMEOUT_S_RAW = str(
    _load_env().get('CHANGE_LANE_LOCAL_TEST_TIMEOUT_S') or '').strip()
_CHANGE_LANE_LOCAL_TEST_TIMEOUT_S = 600 \
    if not _CHANGE_LANE_LOCAL_TEST_TIMEOUT_S_RAW \
    else int(_CHANGE_LANE_LOCAL_TEST_TIMEOUT_S_RAW)
_CHANGE_LANE_REPO = (_load_env().get('GITHUB_WATCH_REPO') or '').strip()
_CHANGE_LANE_TOKEN = (_load_env().get('GITHUB_TOKEN') or '').strip()
# Operator, 2026-12-18: nothing the tank does should be blocked by tests it
# cannot work around. These two fail only under full-suite ordering
# (cross-test shared state; both pass standalone on this VM and in CI), and
# they blocked a real lane job (task-41329: 4721 passed, 2 failed). They are
# deselected from the lane preflight by default; a comma-separated env list
# extends it. Every preflight logs the deselect so the operator sees it.
_CHANGE_LANE_TEST_DESELECT_DEFAULT = (
    'tests/server/test_cross_village.py::Visits::'
    'test_return_refuses_when_not_due_and_closes_when_forced',
    'tests/server/test_serve_integrations.py::ReadOnlyGitPreapproval::'
    'test_plain_read_only_git_runs_without_jev',
)
_CHANGE_LANE_TEST_DESELECT = tuple(
    s.strip() for s in str(_load_env().get('CHANGE_LANE_TEST_DESELECT') or '')
    .split(',') if s.strip()) or _CHANGE_LANE_TEST_DESELECT_DEFAULT

_CHANGE_LANE_QUEUE = deque()
_CHANGE_LANE_ENQ_LOCK = None  # bound lazily; serve_parts share one namespace
_CHANGE_LANE_DAY = ''
_CHANGE_LANE_COUNT = 0

# Machinery tier (operator, 2026-12-19, "self-hosting hole"): changes to the
# tank's own runtime machinery only take effect on a server restart, so a
# merged machinery PR cannot break the RUNNING tank until the NEXT boot --
# exactly the failure a green CI run cannot see. Machinery diffs therefore
# never auto-merge: Jev still reviews, a confident deny still closes, but a
# confident approve only HOLDS the PR open and pages the operator, who
# merges and restarts deliberately. The same tier owns every gate, so it
# covers the CI workflows, the server and core packages, the sandbox
# seeding module, and dependency/container/env files.
_CHANGE_LANE_MACHINERY_PREFIXES = (
    '.github/', 'world/server/', 'world/core/',
    'world/agents/code_workspaces.py',
)
_CHANGE_LANE_MACHINERY_NAMES = {
    'serve.py', 'requirements.txt', 'requirements-dev.txt',
    'dockerfile', 'docker-compose.yml', 'docker-compose.yaml',
    'pytest.ini', 'pyproject.toml', 'setup.cfg', '.env',
}

def _change_lane_is_machinery(paths):
    """True when any changed path is runtime machinery (operator tier)."""
    for raw in paths or []:
        pl = str(raw).strip()
        if pl.startswith('./'):
            pl = pl[2:]
        pl = pl.lower()
        base = pl.rsplit('/', 1)[-1]
        if any(pl.startswith(pref) for pref in _CHANGE_LANE_MACHINERY_PREFIXES):
            return True
        if base in _CHANGE_LANE_MACHINERY_NAMES:
            return True
        if base.endswith('.env'):
            return True
    return False

# Lane pause (operator, 2026-12-19, "regional VP halt power"): a director or
# the player can pause the lane loop; a paused loop leaves its queue intact
# and simply stops popping. The regional VP (director-level, agent key)
# uses POST /api/change-lane/pause to halt throughput when a stage is
# wedged, and resume to release it. Cards may still be cancelled
# individually through the operator-gated /api/tasks/{id}/cancel.
_CHANGE_LANE_PAUSED = False

# Paths that classify a diff as docs/tests-only (auto-merge tier).
_CHANGE_LANE_DOCS = ('README.md', 'CHANGELOG.md', 'DESIGN.md',
                     'BUSINESS-PROCESSES.md', 'SECURITY.md', 'CONTRIBUTING.md',
                     'CONSTITUTION.md', '.env.template', 'docs/')
_CHANGE_LANE_TESTS = ('world/tests/', 'evals/')


def _change_lane_scrub(text):
    if _CHANGE_LANE_TOKEN and text:
        text = text.replace(_CHANGE_LANE_TOKEN, '***')
    return re.sub(r'x-access-token:[^@]+@', 'x-access-token:***@', text or '')


def _change_lane_run(args, timeout=300, cwd=None, env_extra=None):
    """One git subprocess inside a sandbox clone. Never raises; the captured
    output is token-scrubbed. Returns (rc, scrubbed_stdout)."""
    try:
        env = {'GIT_TERMINAL_PROMPT': '0',
               'PATH': '/usr/bin:/bin:/usr/local/bin'}
        if env_extra:
            env.update(env_extra)
        proc = subprocess.run(
            args, capture_output=True, timeout=timeout, cwd=cwd, env=env)
        out = proc.stdout.decode(errors='replace')
        # On failure the diagnostic usually lives on stderr (live 2026-12-11,
        # task-39549: every non-docs lane job blocked with an EMPTY tail
        # because pytest's crash went to stderr and only stdout was
        # captured). On success callers PARSE stdout (rev-list --count,
        # rev-parse, diff --name-only), so stderr only joins a failed run.
        if proc.returncode != 0:
            err = proc.stderr.decode(errors='replace')
            if err.strip():
                out = out + '\n' + err
        return proc.returncode, _change_lane_scrub(out)
    except Exception as e:
        return 1, f'git failed: {e}'


def _change_lane_api(method, path, body=None):
    """One GitHub REST call as the tank's own identity. Never raises.
    Returns (status, data) with data=None on transport failure."""
    if not _CHANGE_LANE_REPO or not _CHANGE_LANE_TOKEN:
        return 0, None
    url = f'https://api.github.com/repos/{_CHANGE_LANE_REPO}{path}'
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        'Authorization': f'token {_CHANGE_LANE_TOKEN}',
        'Accept': 'application/vnd.github+json',
        'User-Agent': 'think-tank-change-lane',
        'Content-Type': 'application/json',
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read() or b'{}')
        except Exception:
            payload = None
        return e.code, payload
    except Exception:
        return 0, None


def change_lane_classify(paths):
    """docs-tier iff EVERY changed path is a doc or test file."""
    if not paths:
        return 'code'
    for path in paths:
        if path.startswith(_CHANGE_LANE_TESTS) or path in _CHANGE_LANE_DOCS \
                or any(path.startswith(p) for p in _CHANGE_LANE_DOCS):
            continue
        return 'code'
    return 'docs'


def _change_lane_sandbox_for(task):
    task_id = task.get('taskId') or task.get('id') or ''
    digits = re.sub(r'\D', '', str(task_id))[-7:]
    base = SANDBOXES_DIR  # absolute (00_header), CWD-independent
    # Fix/QA cards complete in the ROOT STORY's worktree (_review_sandbox_id
    # walks the reviewOf chain back to the story root), so the same id the
    # executor resolved must be probed here too. Before this the lane only
    # looked for story-task-<fix-card-id>, never found it, and every
    # fix-card delivery skipped as "no preserved sandbox workspace found"
    # (live 2026-12-11: 54 of 71 enqueued lane jobs skipped).
    digits_extra = re.sub(r'\D', '', str(task.get('reviewOf') or ''))[-7:]
    candidates = []
    if task.get('sandboxId'):
        candidates.append(os.path.join(base, task['sandboxId']))
    for digits_set in (digits, digits_extra):
        if not digits_set:
            continue
        for prefix in ('story-task-', 'spike-task-', 'story-', 'task-'):
            candidates.append(os.path.join(base, f'{prefix}{digits_set}'))
    for cand in candidates:
        rc, _ = _change_lane_run(['git', 'rev-parse', '--git-dir'],
                                 timeout=15, cwd=cand)
        if rc == 0:
            return cand
    return None


def _change_lane_url():
    if not _CHANGE_LANE_REPO or not _CHANGE_LANE_TOKEN:
        return None
    return (f'https://x-access-token:{_CHANGE_LANE_TOKEN}'
            f'@github.com/{_CHANGE_LANE_REPO}.git')


def _change_lane_on_task_completed(task, agent_id):
    global _CHANGE_LANE_ENQ_LOCK
    if not _CHANGE_LANE_ENABLED:
        return None
    task = task or {}
    deliverable = str(task.get('deliverable') or '').strip().lower()
    if not task.get('codePublished') or deliverable not in ('', 'code'):
        return None
    if not _CHANGE_LANE_REPO or not _CHANGE_LANE_TOKEN:
        log_action(agent_id or 'system', 'change_lane_skipped',
                   {'taskId': task.get('id'),
                    'reason': 'GITHUB_WATCH_REPO or GITHUB_TOKEN unset'},
                   authorized=True)
        return None
    job = {'taskId': task.get('id') or task.get('taskId'),
           'title': (task.get('title') or '')[:160],
           'agent': agent_id or 'unknown',
           'room': task.get('room'),
           'reviewOf': task.get('reviewOf'),
           'deliverableContract': (task.get('deliverableContract')
                                   if isinstance(task.get('deliverableContract'),
                                                 dict) else None),
           'queuedAt': time.time()}
    if not job['deliverableContract']:
        job.pop('deliverableContract')
    if _CHANGE_LANE_ENQ_LOCK is None:
        import threading
        _CHANGE_LANE_ENQ_LOCK = threading.Lock()
    with _CHANGE_LANE_ENQ_LOCK:
        _CHANGE_LANE_QUEUE.append(job)
    log_action(agent_id or 'system', 'change_lane_enqueued',
               {'taskId': job['taskId'], 'title': job['title']}, authorized=True)
    return job


def _change_lane_send_back(job, reason):
    """Self-correction (operator, 2026-12-19, "the tank should notice on its
    own"): a lift the lane blocks or withholds (red CI, missing contract
    file, digest mismatch) is the SAME quality failure class the completion
    gate produces, so it routes through the same send-back machinery: mint
    the standard Fix card pinned to the card's own author (reviewOf), with
    the concrete failure as coaching text. The repair-loop caps and
    pattern suppression in queue_work apply unchanged, so a broken branch
    cannot churn fix cards forever. Best-effort: if state is unavailable,
    the change_lane_* log rows remain the durable record."""
    try:
        import sim as _simkit
        task_id = job.get('taskId')
        author = job.get('agent')
        if not task_id or not author or author == 'unknown':
            return
        state = get_state_from_db()
        if not state:
            return
        instructions = (
            f'Your deliverable "{str(job.get("title") or "")[:120]}" was sent '
            f'back by the change lane. What failed: {str(reason)[:400]}. Fix it '
            'so change-lane CI and review pass, then publish again from the '
            'same workspace.')
        _simkit.queue_work(state, [{
            'title': ('Fix: ' + str(job.get('title') or '')[:130])[:140],
            'room': job.get('room'),
            'instructions': instructions,
            'taskType': 'code',
            'deliverable': 'code',
            'reviewOf': task_id,
            'reviewAuthorId': author,
            'assignedTo': author,
            'priority': 2,  # WORK_PRIORITY['high'] (sim_helpers); lane runs
            # outside the sim namespace, so the literal avoids the import
        }])
        save_state_to_db(state)
        log_action('system', 'change_lane_send_back',
                   {'taskId': task_id, 'author': author,
                    'reason': reason[:160]}, authorized=True)
    except Exception as e:  # noqa: BLE001 -- never break the lifter
        try:
            log_action('system', 'change_lane_send_back_failed',
                       {'taskId': (job or {}).get('taskId'),
                        'reason': str(e)[:160]}, authorized=True)
        except Exception:
            pass


def _change_lane_wait_ci(head_sha):
    """Poll Actions runs for the head sha until every run completed, then
    green iff all conclusions are success. Returns 'green' | 'red' | 'timeout'
    | 'none'."""
    deadline = time.time() + _CHANGE_LANE_CI_TIMEOUT_S
    time.sleep(60)  # workflow registration lag
    while time.time() < deadline:
        status, data = _change_lane_api(
            'GET', f'/actions/runs?head_sha={head_sha}&per_page=20')
        if status == 200 and isinstance(data, dict):
            runs = data.get('workflow_runs') or []
            if runs:
                if all((r.get('status') == 'completed') for r in runs):
                    if all((r.get('conclusion') == 'success') for r in runs):
                        return 'green'
                    return 'red'
            else:
                if time.time() > deadline - _CHANGE_LANE_CI_TIMEOUT_S + 300:
                    return 'none'
        time.sleep(30)
    return 'timeout'


def _change_lane_pr_comment(number, text):
    return _change_lane_api('POST', f'/issues/{number}/comments',
                            {'body': text[:8000]})


# Theo's post-merge duty (operator, 2026-12-31: "following merges of the
# think tank only, the CI pipeline must go green, and we want Theo to
# restart the tank and the affected containers -- the chief of staff should
# live above it"). A code-tier squash merge onto main schedules a daemon
# thread that waits for the MERGE COMMIT's CI to complete green (never the
# PR head's), restarts every running ai-village-* container on the fleet
# (they bind-mount this repo and only pick up merged code on restart), and
# exits the tank process so systemd restarts it on the merged code. A red
# or timed-out run aborts the restart and leaves the decision with the
# operator. Machinery merges never reach this path: lane policy withholds
# them for deliberate operator review, so the operator stays the only one
# who restarts on machinery changes.
_TANK_POST_MERGE_MIN_INTERVAL_S = 300.0
_TANK_POST_MERGE_LAST = {'ts': 0.0, 'pr': None}


def _tank_post_merge(merge_sha, pr, task_id, wait_ci=None,
                     restart_villages=None, restart_tank=None):
    """The duty itself (runs in a daemon thread). wait_ci returns
    'green'|'red'|'timeout'|'none' for the merge commit; the restart
    helpers are the repo-work fleet restart and the watchdog exit seam.
    Returns a short status string for the log row."""
    wait_ci = wait_ci or _change_lane_wait_ci
    restart_villages = restart_villages or _repo_work_restart_villages
    restart_tank = restart_tank or _repo_work_restart_tank
    if not merge_sha:
        return 'no merge sha; skipped'
    if time.time() - _TANK_POST_MERGE_LAST['ts'] < \
            _TANK_POST_MERGE_MIN_INTERVAL_S:
        return (f'skipped: a restart was scheduled for PR '
                f'{_TANK_POST_MERGE_LAST["pr"]} '
                f'{int(_TANK_POST_MERGE_MIN_INTERVAL_S)}s ago; its exit '
                'carries this merge')
    _TANK_POST_MERGE_LAST['ts'] = time.time()
    _TANK_POST_MERGE_LAST['pr'] = pr
    ci = wait_ci(merge_sha)
    if ci != 'green':
        return f'aborted: merge-commit CI is {ci}; operator decides'
    villages = restart_villages()
    exit_result = restart_tank()
    return f'green CI; {villages}; tank exit: {exit_result}'


def _tank_post_merge_schedule(merge_sha, pr, task_id):
    """Spawn the wait-then-restart thread so the lane loop never stalls on
    a 15-20 minute CI run."""
    import threading as _threading
    _threading.Thread(
        target=lambda: _log_tank_post_merge(merge_sha, pr, task_id),
        daemon=True, name=f'tank-post-merge-pr{pr}').start()


def _log_tank_post_merge(merge_sha, pr, task_id):
    try:
        admin = None
        try:
            state = get_state_from_db('none') or {}
            admin = _admin_agent_id(state)
        except Exception:
            pass
        outcome = _tank_post_merge(merge_sha, pr, task_id)
        log_action(admin or 'system', 'tank_post_merge',
                   {'pr': pr, 'mergeSha': merge_sha, 'taskId': task_id,
                    'outcome': outcome}, authorized=True)
    except Exception as exc:  # noqa: BLE001 -- never kill the lane thread
        log_action('system', 'tank_post_merge_failed',
                   {'pr': pr, 'mergeSha': merge_sha,
                    'error': str(exc)[:200]}, authorized=False)


def _change_lane_merge(number, note, job):
    status, data = _change_lane_api(
        'PUT', f'/pulls/{number}/merge',
        {'merge_method': 'squash',
         'commit_title': f"{job['title']} (tank lane, {job['taskId']})"})
    if status == 200:
        _change_lane_pr_comment(number, note[:4000])
        log_action('system', 'change_lane_merged',
                   {'taskId': job['taskId'], 'pr': number}, authorized=True)
        _tank_post_merge_schedule((data or {}).get('sha'), number,
                                  job['taskId'])
        return True
    log_action('system', 'change_lane_failed',
               {'taskId': job['taskId'], 'pr': number, 'stage': 'merge',
                'status': status,
                'reason': str((data or {}).get('message'))[:200]},
               authorized=True)
    return False


def _change_lane_review_with_retry(job, instructions, criteria):
    """Jev quorum with lane-level resilience. Retries only on hard failures
    (exception, malformed verdict); a None/unsure verdict is a VALID outcome
    and routes to the director chain without retry. Returns
    (decision, confidence, available)."""
    for attempt in range(_CHANGE_LANE_REVIEW_ATTEMPTS):
        if attempt:
            time.sleep(_CHANGE_LANE_RETRY_BACKOFF_S)
        try:
            raw, confidence, _cost = _jev_quorum_choice_sync(
                instructions, criteria)
        except Exception as e:  # noqa: BLE001
            log_action('system', 'change_lane_review_retry',
                       {**job, 'attempt': attempt + 1,
                        'reason': str(e)[:160]}, authorized=True)
            continue
        if raw in ('approve', 'deny', 'unsure') or raw is None:
            return raw, confidence, True
        log_action('system', 'change_lane_review_retry',
                   {**job, 'attempt': attempt + 1,
                    'reason': f'malformed verdict {str(raw)[:60]}'},
                   authorized=True)
    return None, None, False


def _change_lane_process(job):
    """Failure containment boundary: a lane job dies with a log row, never a
    traceback that could take a caller with it (the async loop's to_thread
    catches too, but direct callers -- a future admin re-run endpoint --
    deserve the same guarantee)."""
    try:
        _change_lane_process_inner(job)
    except Exception as e:  # noqa: BLE001
        try:
            log_action('system', 'change_lane_failed',
                       {**(job or {}), 'stage': 'worker',
                        'reason': str(e)[:200]}, authorized=True)
        except Exception:
            pass


def _change_lane_shared_workroom_ahead():
    """Commits-ahead count for the shared workroom sandbox, or None.

    Isolated so unit tests can stub it: a bare probe here would read the
    HOST's real sandbox tree during tests (CI 2026-12-11:
    test_no_sandbox_skips saw a real shared sandbox and logged the shared
    reason instead of the generic skip the test pins)."""
    shared = os.path.join(SANDBOXES_DIR, 'workroom-shared')
    if not os.path.isdir(shared):
        return None
    rc_s, out_s = _change_lane_run(
        ['git', '-C', shared, 'rev-list', '--count', 'origin/main..HEAD'])
    if rc_s == 0 and out_s.strip() and out_s.strip() != '0':
        return out_s.strip()
    return None


def _change_lane_bridge_secrets(sandbox):
    """Point a story sandbox's .secret_keys at the host repo's key material.

    Sandbox clones carry no key material (a fresh story tree lacks
    .secret_keys/edek.key), so the 4 server-suite tests that exercise the
    Fernet path fail inside the slice while passing on the host (live
    2026-12-11, task-39701: 4549 passed, 4 failed on the missing key).
    The symlink keeps one copy of the keys and stays out of every commit
    (.gitignore line 12)."""
    repo_keys = os.path.join(os.path.dirname(SANDBOXES_DIR), '.secret_keys')
    link = os.path.join(sandbox, '.secret_keys')
    if os.path.islink(link) or os.path.exists(link):
        return
    if os.path.isdir(repo_keys):
        try:
            os.symlink(repo_keys, link)
        except OSError:
            pass


def _change_lane_process_inner(job):
    global _CHANGE_LANE_DAY, _CHANGE_LANE_COUNT
    today = time.strftime('%Y-%m-%d')
    if _CHANGE_LANE_DAY != today:
        _CHANGE_LANE_DAY = today
        _CHANGE_LANE_COUNT = 0
    # Fast-lane marker (operator, 2026-12-19): a card titled with
    # "[fastlane]" (case-insensitive) skips the daily cap -- machinery-fix
    # cards from the regional VP must not wait behind the day's junk PRs.
    # Every other gate (local slice, CI, review, machinery hold) applies
    # unchanged, and fast-lane jobs never consume cap slots.
    fastlane = '[fastlane]' in str(job.get('title') or '').lower()
    if not fastlane and _CHANGE_LANE_COUNT >= _CHANGE_LANE_MAX_PER_DAY:
        log_action('system', 'change_lane_skipped',
                   {**job, 'reason': f'daily cap {_CHANGE_LANE_MAX_PER_DAY}'},
                   authorized=True)
        return
    sandbox = _change_lane_sandbox_for(job)
    if not sandbox:
        # Story workspaces whose executor fell back to the shared tree
        # commit there instead of an isolated worktree the lane can lift.
        # Never lift that branch wholesale (it mixes several stories'
        # work); name it in the skip record so the operator sees where the
        # deliverable actually went.
        shared_ahead = _change_lane_shared_workroom_ahead()
        if shared_ahead:
            log_action('system', 'change_lane_skipped',
                       {**job, 'reason': 'deliverable is in the shared '
                        'workroom sandbox, which the lane cannot lift '
                        '(mixed-provenance branch)', 'sharedCommits':
                        shared_ahead}, authorized=True)
            return
        log_action('system', 'change_lane_skipped',
                   {**job, 'reason': 'no preserved sandbox workspace found'},
                   authorized=True)
        return
    url = _change_lane_url()
    rc, out = _change_lane_run(['git', '-C', sandbox, 'fetch', '--no-tags',
                                url, 'main:refs/remotes/origin/main'], timeout=120)
    if rc != 0:
        log_action('system', 'change_lane_failed',
                   {**job, 'stage': 'fetch', 'reason': out[-300:]}, authorized=True)
        return
    rc, out = _change_lane_run(['git', '-C', sandbox, 'rev-list', '--count',
                                'origin/main..HEAD'])
    ahead = int(out.strip() or '0') if rc == 0 else -1
    if ahead <= 0:
        log_action('system', 'change_lane_skipped',
                   {**job, 'reason': f'no commits ahead of main ({ahead})'},
                   authorized=True)
        return
    rc_head, head_sha = _change_lane_run(['git', '-C', sandbox, 'rev-parse', 'HEAD'])
    head_sha = head_sha.strip()
    branch = f"tank/{re.sub(r'[^A-Za-z0-9._-]', '-', str(job['taskId']))}"
    # Candidate-commit step (operator, 2026-12-18, "nothing the tank cannot
    # work around"): the diff below only sees COMMITTED changes, but agents
    # legitimately finish a run with edits in the working tree (task-41329:
    # papers.py + tests were untracked, the lane saw an empty candidate and
    # blocked; the completion gate disagreed with the lane, minting a repair
    # loop). So the lane itself commits whatever the working tree holds
    # before diffing. Untracked + modified both count; an empty tree is
    # still an empty candidate.
    rc_st, dirty = _change_lane_run(
        ['git', '-C', sandbox, 'status', '--porcelain'])
    if rc_st == 0 and dirty.strip():
        _change_lane_run(['git', '-C', sandbox, 'add', '-A'])
        # Commit identity (operator hotfix, 2026-12-19): the lane's git
        # env carries no user.*, so the commit silently failed
        # ("Author identity unknown") and the untracked deliverables the
        # step exists for never entered the candidate. Provide it inline.
        rc_c, c_out = _change_lane_run(
            ['git', '-C', sandbox, '-c',
             'user.name=AI Think Tank change lane',
             '-c', 'user.email=change-lane@ai-think-tank.local',
             'commit', '-q', '-m',
             f"candidate change from card {job['taskId']} "
             f"(auto-commit by change lane)"])
        log_action('system', 'change_lane_candidate_commit',
                   {**job, 'committed': rc_c == 0,
                    'reason': c_out[-200:] if rc_c != 0 else ''},
                   authorized=True)
    # Re-derive HEAD after any candidate commit so the diff and the CI
    # poll below see the sha the tree actually carries.
    _rc_h, _h_out = _change_lane_run(
        ['git', '-C', sandbox, 'rev-parse', 'HEAD'])
    if _rc_h == 0 and _h_out.strip():
        head_sha = _h_out.strip()
    # Snapshot-rooted rebuild (operator hotfix, 2026-12-19): sandbox
    # backup snapshots root INDEPENDENT histories, so a branch pushed from
    # them shares no ancestor with main and GitHub cannot even create the
    # pull request (422 Validation Failed, live: tank/task-41661). For
    # connected workspaces the merge-base check below is a no-op.
    # Otherwise rebuild the lift on top of origin/main: apply the
    # workspace's full tree diff as ONE fresh commit on a detached head
    # and lift THAT. The tree diff needs no common ancestor; the rebuilt
    # branch is a normal main-based commit GitHub can diff, test, review,
    # and merge.
    rc_mb, _mb = _change_lane_run(
        ['git', '-C', sandbox, 'merge-base', 'origin/main', 'HEAD'])
    # ALWAYS rebuild (operator hotfix, 2026-12-19, PR 48): even CONNECTED
    # workspaces carried sandbox machinery into the push (the root
    # .secret_keys symlink plus stale registry files, CI red) because the
    # candidate commit stages `git add -A`. Every lift is now rebuilt on
    # top of origin/main from a deliverable-trees-only diff, so every PR
    # is main + exactly what the workspace delivered under world/, docs/,
    # evals/, scripts/, tools/, library/ and nothing else. Connected
    # workspaces diff against their merge-base (their own changes);
    # snapshot-rooted ones diff against origin/main (whole-tree).
    # Deliverable trees mirror the completion gate's allowed trees, so
    # seed drift from outside them (watchdog unit files, old sandbox
    # scripts) can never enter a PR (live 2026-12-19,
    # task-41734/41748/41753).
    if True:
        base_ref = _mb.strip() if (rc_mb == 0 and _mb.strip()) \
            else 'origin/main'
        # --diff-filter drops pure deletions (D): the "deliverables
        # evaporate" machinery bug leaves every sandbox missing
        # library/projects/systemd/*, so the whole-tree diff re-deleted
        # them in junk PRs 49/50/51 (live 2026-12-19, task-41972/41985).
        # The retirement deliverable only adds/modifies files; real
        # deletions must come through a workspace whose diff is taken
        # against its own merge-base, where the filter is a no-op.
        rc_td, tree_diff = _change_lane_run(
            ['git', '-C', sandbox, 'diff', '--binary', '--diff-filter=d',
             base_ref, 'HEAD', '--', 'world/', 'docs/', 'evals/',
             'scripts/', 'tools/', 'library/'])
        if rc_td != 0 or not tree_diff.strip():
            log_action('system', 'change_lane_skipped',
                       {**job, 'reason': 'snapshot-rooted workspace with '
                        'an empty or undiffable tree vs main'},
                       authorized=True)
            return
        diff_path = ('/tmp/lane-lift-'
                     + re.sub(r'[^A-Za-z0-9._-]', '-',
                              str(job['taskId'])) + '.diff')
        with open(diff_path, 'w', encoding='utf-8') as _df:
            _df.write(tree_diff)
        rc_co, co_out = _change_lane_run(
            ['git', '-C', sandbox, 'checkout', '-q', '--detach',
             'origin/main'])
        if rc_co != 0:
            os.remove(diff_path)
            log_action('system', 'change_lane_failed',
                       {**job, 'stage': 'rebuild',
                        'reason': co_out[-200:]}, authorized=True)
            return
        rc_ap, ap_out = _change_lane_run(
            ['git', '-C', sandbox, 'apply', '--binary',
             '--whitespace=nowarn', diff_path])
        if rc_ap != 0:
            os.remove(diff_path)
            log_action('system', 'change_lane_failed',
                       {**job, 'stage': 'rebuild',
                        'reason': ('tree diff no longer applies to main '
                                   '(main moved since the sandbox was '
                                   'seeded)') + ' | ' + ap_out[-160:]},
                       authorized=True)
            return
        _change_lane_run(['git', '-C', sandbox, 'add', '-A'])
        rc_rc, rc_out = _change_lane_run(
            ['git', '-C', sandbox, '-c',
             'user.name=AI Think Tank change lane',
             '-c', 'user.email=change-lane@ai-think-tank.local',
             'commit', '-q', '-m',
             f"lift of workspace for card {job['taskId']} "
             f"(rebuilt on origin/main by change lane)"])
        os.remove(diff_path)
        if rc_rc != 0:
            log_action('system', 'change_lane_failed',
                       {**job, 'stage': 'rebuild',
                        'reason': rc_out[-200:]}, authorized=True)
            return
        _rc_h2, _h_out2 = _change_lane_run(
            ['git', '-C', sandbox, 'rev-parse', 'HEAD'])
        if _rc_h2 == 0 and _h_out2.strip():
            head_sha = _h_out2.strip()
        log_action('system', 'change_lane_rebuilt_on_main',
                   {**job}, authorized=True)
    # Sandbox proof gate (operator direction 2026-11-22, "world model"
    # steal): prove the change INSIDE the sandbox before it touches the
    # remote. The affected pytest slice runs here; a red run means nothing
    # is pushed and no PR opens. Docs-only diffs skip the run. The slice is
    # chosen from the diff's world/tests/ prefix; source diffs default to
    # the server suite.
    # Two-dot tree diff (operator hotfix, 2026-12-19): sandbox backup
    # snapshots root INDEPENDENT histories in story worktrees, so the
    # three-dot form errors with "no merge base", the path list comes back
    # EMPTY, and every job falls into the server-slice fallback where the
    # known cross-test flakes block it (live 2026-12-19, task-41625).
    # Comparing the two TREES needs no common ancestor and yields exactly
    # the deliverable paths for both connected and snapshot-rooted
    # workspaces.
    rc, diff_text = _change_lane_run(
        # Deliverable trees only, mirroring the completion gate's allowed
        # trees, and never the sandbox machinery (operator hotfix,
        # 2026-12-19, PR 48: a connected workspace's tree diff carried the
        # root .secret_keys symlink and stale registry files into the PR
        # and CI flagged it red).
        ['git', '-C', sandbox, 'diff', '--name-only', 'origin/main', 'HEAD',
         '--', 'world/', 'docs/', 'evals/', 'scripts/', 'tools/',
         'library/'])
    paths = [p for p in diff_text.splitlines() if p.strip()]
    risk = change_lane_classify(paths)
    # Deliverable contract (operator, 2026-12-19, fidelity hole): when the
    # card declares a machine-readable contract, the lane enforces it
    # MECHANICALLY before any CI/review spend. Every requested file must
    # appear in the diff, and every declared content digest must match the
    # candidate blob (git show HEAD:<path>, LF files). A violation is a
    # send-back to the author, exactly like a red local slice. Absence of a
    # contract is not a failure -- the contract is opt-in by the request.
    _contract = job.get('deliverableContract') \
        if isinstance(job.get('deliverableContract'), dict) else {}
    _req_files = [p for p in (_contract.get('requestedFiles') or [])
                  if isinstance(p, str) and p.strip()]
    _digests = {str(k): str(v) for k, v in
                (_contract.get('digests') or {}).items()} \
        if isinstance(_contract.get('digests'), dict) else {}
    if _req_files or _digests:
        _paths_set = set(paths)
        _missing = [p for p in _req_files if p not in _paths_set]
        _missing += [p for p in _digests if p not in _paths_set
                     and p not in set(_req_files)]
        if _missing:
            _reason = ('deliverable contract: requested file(s) missing '
                       'from the diff: ' + ', '.join(_missing[:6]))
            if not fastlane:
                _CHANGE_LANE_COUNT += 1
            log_action('system', 'change_lane_manifest_gap',
                       {**job, 'missing': _missing[:6]}, authorized=True)
            convention_ledger_record(_reason, job.get('agent'))
            _change_lane_send_back(job, _reason)
            return
        import hashlib
        _bad = []
        for _path, _hex in _digests.items():
            if _path not in _paths_set:
                continue  # already caught by the manifest check
            rc_b, blob = _change_lane_run(
                ['git', '-C', sandbox, 'show', f'HEAD:{_path}'], timeout=60)
            _digest = hashlib.sha256(
                blob.encode('utf-8', 'replace')).hexdigest() if rc_b == 0 else ''
            if not _digest or _digest != _hex.lower():
                _bad.append(_path)
        if _bad:
            _reason = ('deliverable contract: content digest mismatch for '
                       + ', '.join(_bad[:6]))
            if not fastlane:
                _CHANGE_LANE_COUNT += 1
            log_action('system', 'change_lane_digest_mismatch',
                       {**job, 'files': _bad[:6]}, authorized=True)
            convention_ledger_record(_reason, job.get('agent'))
            _change_lane_send_back(job, _reason)
            return
    if risk == 'docs':
        log_action('system', 'change_lane_local_tests',
                   {**job, 'skipped': 'docs-only diff'}, authorized=True)
    else:
        slice_dirs = sorted({'/'.join(p.split('/')[:3])
                             for p in paths
                             if p.startswith('world/tests/') and p.count('/') >= 2})
        if not slice_dirs:
            slice_dirs = ['world/tests/server']
        # The slice must run from the sandbox's world/ subtree: the sandbox
        # root carries staged_work's pytest guard (collect_ignore_glob
        # world/*...), so a world/tests/* slice collected from the ROOT
        # finds 0 items and every code-tier job blocked (live 2026-12-11,
        # task-39721: pytest ran green, emitted only warnings, exit 5).
        # From world/ the guard is out of scope and the suite runs with the
        # service venv's deps exactly as CI does.
        slice_cwd = os.path.join(sandbox, 'world')
        slice_args = slice_dirs
        if not os.path.isdir(slice_cwd):
            slice_cwd = sandbox
        else:
            slice_args = [d[len('world/'):] if d.startswith('world/') else d
                          for d in slice_dirs]
            # The sandbox-root conftest (staged_work's guard) is still in
            # the conftest chain from world/ (rootdir is the sandbox root
            # via pytest.ini), and its collect_ignore_glob world/* would
            # kill every directory slice -- live 2026-12-11: a world/ cwd
            # alone still collected 0 items. confcutdir stops conftest
            # loading above the world/ subtree.
            slice_args = slice_args + ['--confcutdir', slice_cwd]
        # Deselect the operator-authorized flake class (--deselect matches
        # a full node id, which depends on pytest's rootdir resolution.
        # The sandbox runs the slice from world/ with pytest.ini at the
        # sandbox ROOT, so collected ids come out as world/tests/... while
        # the stored deselect strings read tests/... -- the old single
        # --deselect matched nothing and the known cross-test flakes
        # blocked every fallback-slice job (live 2026-12-19, task-41625).
        # Pass both spellings; unmatched --deselect ids are ignored.
        for node in _CHANGE_LANE_TEST_DESELECT:
            for full in {node, 'world/' + node if node.startswith('tests/')
                         else node}:
                slice_args = slice_args + ['--deselect', full]
        _change_lane_bridge_secrets(sandbox)
        # AWS-shaped diffs get a loopback moto server for the slice (boot
        # inside the sandbox context, torn down in the finally below).
        aws_proc = None
        aws_env = None
        if _change_lane_diff_is_awsshaped(paths, sandbox):
            aws_proc, aws_url = _change_lane_aws_mock_boot()
            if aws_proc is not None:
                aws_env = {'AWS_ACCESS_KEY_ID': 'testing',
                           'AWS_SECRET_ACCESS_KEY': 'testing',
                           'AWS_DEFAULT_REGION': 'us-east-1',
                           'AWS_ENDPOINT_URL': aws_url,
                           'AWS_ENDPOINT_URL_S3': aws_url,
                           'AWS_ENDPOINT_URL_SQS': aws_url,
                           'AWS_ENDPOINT_URL_DYNAMODB': aws_url}
                log_action('system', 'change_lane_aws_mock_booted',
                           {**job, 'url': aws_url}, authorized=True)
            else:
                log_action('system', 'change_lane_aws_mock_boot_failed',
                           {**job, 'reason': str(aws_url)[:200]},
                           authorized=True)
        # The service venv's interpreter is the one CI mirrors (`python -m
        # pytest` after installing requirements.txt). A literal `python3`
        # under the lane's minimal PATH is the bare system interpreter,
        # which has no pytest at all, so every non-docs job blocked here
        # (live 2026-12-11: 17 blocked_local_tests, empty tails).
        rc_t, tail = _change_lane_run(
            [sys.executable, '-m', 'pytest', '-q', *slice_args],
            timeout=_CHANGE_LANE_LOCAL_TEST_TIMEOUT_S, cwd=slice_cwd,
            env_extra=aws_env)
        if aws_proc is not None:
            _change_lane_aws_mock_teardown()
        if rc_t != 0:
            if not fastlane:
                _CHANGE_LANE_COUNT += 1  # blocked attempt still an attempt
            log_action('system', 'change_lane_blocked_local_tests',
                       {**job, 'slice': slice_dirs,
                        'tail': tail[-400:]}, authorized=True)
            convention_ledger_record(tail[-400:], job.get('agent'))
            return
        log_action('system', 'change_lane_local_tests',
                   {**job, 'slice': slice_dirs,
                    'deselected': list(_CHANGE_LANE_TEST_DESELECT),
                    'note': tail[-160:]}, authorized=True)
    rc, out = _change_lane_run(['git', '-C', sandbox, 'push', url,
                                f'HEAD:refs/heads/{branch}'], timeout=300)
    if rc != 0:
        log_action('system', 'change_lane_failed',
                   {**job, 'stage': 'push', 'reason': out[-300:]}, authorized=True)
        return
    status, pr = _change_lane_api('POST', '/pulls', {
        'title': f"{job['title']} [{job['taskId']}]",
        'head': branch, 'base': 'main',
        'body': (f'Change lane PR from card {job["taskId"]} (agent '
                 f'{job["agent"]}).\n\nDeliverable validated by the coding lane '
                 f'(codePublished). Risk class: **{risk}** '
                 f'({len(paths)} files). CI gates this branch; merge policy '
                 'docs/tests auto-merge, code = Jev + director review.')})
    if status not in (200, 201):
        log_action('system', 'change_lane_failed',
                   {**job, 'stage': 'pr', 'status': status,
                    'reason': str((pr or {}).get('message'))[:200]},
                   authorized=True)
        return
    number = pr.get('number')
    if not fastlane:
        _CHANGE_LANE_COUNT += 1
    log_action('system', 'change_lane_pr_opened',
               {'taskId': job['taskId'], 'pr': number, 'risk': risk,
                'files': len(paths)}, authorized=True)
    verdict_ci = _change_lane_wait_ci(head_sha)
    if verdict_ci != 'green':
        _change_lane_pr_comment(
            number, f'CI verdict: **{verdict_ci}** -- merge withheld by lane '
                    f'policy; a Fix card was minted for the card author.')
        log_action('system', 'change_lane_withheld',
                   {'taskId': job['taskId'], 'pr': number, 'ci': verdict_ci},
                   authorized=True)
        # Self-correction (operator, 2026-12-19, "the tank should notice on
        # its own"): a red CI was previously a log row nobody consumed until
        # the hourly scan. Route it through the same send-back machinery as
        # the completion gate's red pipeline: the author gets a pinned Fix
        # card naming the failing PR.
        _change_lane_send_back(
            job, f'change-lane CI {verdict_ci} on PR #{number}')
        return
    if risk == 'docs':
        _change_lane_merge(number, 'AUTO-MERGE (docs/tests tier): green CI, '
                                   'docs/tests-only diff, lane policy tier 1. '
                                   'Approval record per operator direction '
                                   '2026-11-22.', job)
        return
    # Code tier: Jev quorum over the diff excerpt.
    rc, full_diff = _change_lane_run(
        ['git', '-C', sandbox, 'diff', 'origin/main...HEAD'], timeout=120)
    # Full-diff review (operator, 2026-12-19, fidelity hole 3): the old
    # 6,000-char excerpt had Jev approving 500-line diffs from a preview.
    # The preview cap is now 60,000 chars, and a truncated preview says so
    # in the prompt -- an unseen diff must not earn a confident approve.
    _REVIEW_PREVIEW_CHARS = 60000
    _truncated_preview = len(full_diff) > _REVIEW_PREVIEW_CHARS
    excerpt = full_diff[:_REVIEW_PREVIEW_CHARS]
    if _truncated_preview:
        excerpt += (f'\n\n[diff truncated for review: showing the first '
                    f'{_REVIEW_PREVIEW_CHARS} of {len(full_diff)} characters. '
                    'You have NOT seen the whole change; if what matters could '
                    'be past the cut, answer unsure rather than approve.]')
    instructions = (
        'You are reviewing a pull request the tank produced against its own '
        'repository. Judge whether the change is correct, safe, scoped to its '
        f'stated purpose, and free of secrets. Stated purpose: {job["title"]}. '
        'Fidelity check (operator, 2026-12-19): the diff must actually '
        'implement the stated purpose and deliver the files the task asked '
        'for. A rewrite that silently drops most of the requested machinery, '
        'or a diff that covers only part of the requested deliverable set '
        'without saying so, is NOT a clean approve. The diff follows.\n\n'
        + excerpt)
    criteria = {'approve': 'Correct, safe, scoped; implements the stated '
                           'purpose and the requested deliverable set; no '
                           'secrets or credential material in the diff.',
                'deny': 'Wrong, unsafe, out of scope, leaks secrets, or '
                        'gaming the tests.',
                'unsure': 'Cannot verify from the diff, or the change only '
                          'partially fulfills the stated purpose (missing '
                          'files or a scaled-down implementation) -- a '
                          'director should judge.'}
    decision, confidence, review_available = \
        _change_lane_review_with_retry(job, instructions, criteria)
    if not review_available:
        _change_lane_pr_comment(
            number, 'The review could not convene after '
                    f'{_CHANGE_LANE_REVIEW_ATTEMPTS} attempts (model pool '
                    'unavailable). The PR stays OPEN; an owner decision has '
                    'been requested through the escalation flow.')
        log_action('system', 'change_lane_review_unavailable',
                   {'taskId': job['taskId'], 'pr': number}, authorized=True)
        create_escalation(
            'change lane review unavailable',
            f'PR #{number} (card {job["taskId"]}) could not be reviewed: the '
            f'Jev quorum could not convene after '
            f'{_CHANGE_LANE_REVIEW_ATTEMPTS} attempts. CI is green; the '
            'change waits on a human or a recovered model pool. The PR '
            'stays open.',
            what_checked='Jev quorum: 3 attempts with 60s backoff, all hard-failed',
            look_first=f'PR #{number}',
            agent_id=job.get('agent') or 'system')
        return
    threshold = _effective_safety_confidence()
    machinery = _change_lane_is_machinery(paths)
    if machinery and decision == 'approve' and confidence >= threshold:
        # Machinery tier (operator, 2026-12-19): never auto-merge changes to
        # the tank's own runtime. The change is inert until the next server
        # restart, so the operator merges and restarts deliberately. The PR
        # stays OPEN for that review.
        _change_lane_pr_comment(
            number, f'Jev approved at confidence {confidence:.2f} (>= '
                    f'{threshold:.2f}); CI green. BUT this diff touches the '
                    "tank's own machinery (server/CI/deps/env). Merge "
                    'withheld by lane policy: the operator reviews, merges, '
                    'and restarts deliberately. The PR stays OPEN.')
        log_action('system', 'change_lane_operator_review',
                   {'taskId': job['taskId'], 'pr': number,
                    'machineryFiles': [p for p in paths
                                       if _change_lane_is_machinery([p])][:12]},
                   authorized=True)
        return
    if decision == 'approve' and confidence >= threshold:
        _change_lane_merge(number, f'Jev approved at confidence '
                                   f'{confidence:.2f} (>= {threshold:.2f}); '
                                   f'CI green. Code-tier lane policy.', job)
        return
    if decision == 'deny' and confidence >= threshold:
        _change_lane_api('PATCH', f'/pulls/{number}', {'state': 'closed'})
        _change_lane_pr_comment(number, f'Jev denied at confidence '
                                        f'{confidence:.2f}: the change does not '
                                        f'meet the review bar. PR closed by '
                                        f'lane policy.')
        log_action('system', 'change_lane_closed',
                   {'taskId': job['taskId'], 'pr': number,
                    'jevConfidence': confidence}, authorized=True)
        return
    # Unsure: the director chain owns it; its exhaustion path already
    # escalates to the owner (token-gated link) and returns False.
    ok = _director_second_opinion(
        'system', 'pr_merge', 'pull request',
        f'PR #{number} on {_CHANGE_LANE_REPO}: {job["title"]}',
        f'Tank-authored change; Jev was unsure ({decision} at '
        f'{confidence:.2f}). Diff files: {", ".join(paths[:12])}',
        float(confidence or 0.0))
    if ok:
        _change_lane_merge(number, 'Director chain approved after Jev was '
                                   'unsure; CI green. Code-tier lane policy.',
                           job)
        return
    _change_lane_pr_comment(
        number, 'Neither Jev nor the director chain reached a confident '
                'verdict; an owner decision has been requested through the '
                'escalation flow. The PR stays OPEN pending that decision.')
    log_action('system', 'change_lane_escalated',
               {'taskId': job['taskId'], 'pr': number}, authorized=True)


_CHANGE_LANE_ANOM_LAST = 0.0

# Family thresholds for the trailing-hour anomaly signal. Lane failures are
# rare, so 2 trips the alarm; gate rejections and chain auto-closes are the
# sim's normal churn, so only a storm above the healthy baseline does.
_CHANGE_LANE_ANOM_FAMILIES = {
    'laneFailures': (
        'change_lane_failed', 'change_lane_withheld',
        'change_lane_review_unavailable', 'change_lane_send_back_failed',
    ),  # >= 2
    'gateRejections': ('quality_gate_reject',),        # >= 8
    'chainAutoCloses': ('task_auto_closed',),          # >= 20
    # Pass 16b (auditor lydia, task-48248): the refusal-spawn storm runs
    # entirely outside the detector -- 8 task_completion_refused in the
    # storm hour while every counted family sat at baseline, so the
    # director chain never heard about it. Baseline is ~1-4/hour (72h
    # sample); real storms hit 9 (12-30 01:00) and 23 (12-28 14:00).
    'gateRefusals': ('task_completion_refused',),      # >= 6
}
_CHANGE_LANE_ANOM_THRESHOLDS = {'laneFailures': 2, 'gateRejections': 8,
                                'chainAutoCloses': 20, 'gateRefusals': 6}


def _change_lane_anomaly_check(force=False):
    """Near-real-time anomaly signal (operator, 2026-12-19): runs after every
    processed lane job and at most every 5 minutes otherwise, covering
    failure families that never reach the lane (red-pipeline rejections,
    8-cycle chain deaths). Each family is counted over the trailing hour;
    any family over threshold logs a change_lane_anomaly row (deduped to at
    most one per 30 minutes) naming the counts, so the director chain sees
    the streak minutes after it forms instead of at the next hourly scan."""
    global _CHANGE_LANE_ANOM_LAST
    now = time.time()
    if not force and now - _CHANGE_LANE_ANOM_LAST < 300:
        return
    _CHANGE_LANE_ANOM_LAST = now
    try:
        counts = {}
        with _db() as conn:
            for family, actions in _CHANGE_LANE_ANOM_FAMILIES.items():
                row = conn.execute(
                    "SELECT COUNT(*) FROM action_log WHERE ts >= ? AND action "
                    "IN (%s)" % ','.join('?' * len(actions)),
                    (now - 3600, *actions)).fetchone()
                counts[family] = int(row[0] or 0) if row else 0
            crossed = {f: c for f, c in counts.items()
                       if c >= _CHANGE_LANE_ANOM_THRESHOLDS[f]}
            if not crossed:
                return
            dedupe = conn.execute(
                "SELECT COUNT(*) FROM action_log WHERE ts >= ? AND action = "
                "'change_lane_anomaly'", (now - 1800,)).fetchone()
            if int(dedupe[0] or 0) > 0:
                return
        log_action('system', 'change_lane_anomaly',
                   {'lastHourCounts': counts, 'crossed': sorted(crossed),
                    'advice': 'director chain: inspect the storming family '
                              'in action_log; pause the lane '
                              '(POST /api/change-lane/pause) or cancel wedged '
                              'cards if the chain is stuck'},
                   authorized=True)
    except Exception:
        pass


async def _change_lane_loop():
    while True:
        try:
            job = None
            if not _CHANGE_LANE_PAUSED and _CHANGE_LANE_ENQ_LOCK is not None:
                with _CHANGE_LANE_ENQ_LOCK:
                    if _CHANGE_LANE_QUEUE:
                        job = _CHANGE_LANE_QUEUE.popleft()
            if job:
                try:
                    await asyncio.to_thread(_change_lane_process, job)
                    _change_lane_anomaly_check()
                except Exception as e:  # noqa: BLE001
                    log_action('system', 'change_lane_failed',
                               {**job, 'stage': 'worker',
                                'reason': str(e)[:200]}, authorized=True)
                    _change_lane_anomaly_check()
        except Exception as e:  # noqa: BLE001
            print(f'[change-lane] loop error: {e}', flush=True)
        _change_lane_anomaly_check()
        await asyncio.sleep(20)


@app.post('/api/change-lane/pause')
async def change_lane_pause(request: Request):
    """Regional-VP / operator control (2026-12-19): pause the lane loop.
    A paused loop leaves its queue intact and stops popping; enqueue still
    works, so nothing is lost. Gated like the other operator surfaces:
    player session or a director/admin agent key."""
    authed, actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    reason = str((body or {}).get('reason') or '')[:200]
    global _CHANGE_LANE_PAUSED
    changed = not _CHANGE_LANE_PAUSED
    _CHANGE_LANE_PAUSED = True
    if changed:
        log_action(actor or 'system', 'change_lane_paused',
                   {'actor': actor, 'reason': reason}, authorized=True)
    return JSONResponse({'ok': True, 'paused': True, 'actor': actor,
                         'changed': changed, 'reason': reason})


@app.post('/api/change-lane/resume')
async def change_lane_resume(request: Request):
    """Release a paused lane loop (see /api/change-lane/pause)."""
    authed, actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    global _CHANGE_LANE_PAUSED
    changed = _CHANGE_LANE_PAUSED
    _CHANGE_LANE_PAUSED = False
    if changed:
        log_action(actor or 'system', 'change_lane_resumed',
                   {'actor': actor}, authorized=True)
    return JSONResponse({'ok': True, 'paused': False, 'actor': actor,
                         'changed': changed})


@app.get('/api/change-lane/status')
async def change_lane_status(request: Request):
    """Lane health for the regional VP's polling: pause state, queue depth,
    today's cap usage, and the trailing-hour failure/withheld streak."""
    authed, actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    queued = 0
    if _CHANGE_LANE_ENQ_LOCK is not None:
        with _CHANGE_LANE_ENQ_LOCK:
            queued = len(_CHANGE_LANE_QUEUE)
    streak = 0
    try:
        with _db() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM action_log WHERE ts >= ? AND action IN "
                "('change_lane_failed', 'change_lane_withheld')",
                (time.time() - 3600,)).fetchone()
            streak = int(row[0] or 0) if row else 0
    except Exception:
        streak = -1  # unknown, not zero
    return JSONResponse({'ok': True, 'actor': actor, 'paused':
                         _CHANGE_LANE_PAUSED, 'queued': queued,
                         'todayCount': _CHANGE_LANE_COUNT,
                         'dailyCap': _CHANGE_LANE_MAX_PER_DAY,
                         'failedOrWithheldLastHour': streak})


# --- AWS-shaped proof gate (operator, 2026-11-23, "aws-emulator" direction):
# diffs that read like AWS integration code are proven against a LOOPBACK-ONLY
# moto server booted inside the sandbox for the duration of the pytest slice.


# --- AWS-shaped proof gate (operator, 2026-11-23, "aws-emulator"
# direction): diffs that read like AWS integration code are proven against
# a LOOPBACK-ONLY moto server booted inside the sandbox for the duration
# of the pytest slice. Loopback bind, dummy creds, torn down after the
# run. Best-effort: a failed boot falls back to the plain slice run.
_AWS_SHAPE_PATTERN = re.compile(
    r'(?i)\b(boto3|botocore|s3client|sqsclient|dynamodbclient|'
    r'aws_access_key|s3\.amazonaws|sqs\.amazonaws|dynamodb\.amazonaws)\b')
_AWS_MOCK_HOST = '127.0.0.1'
_AWS_MOCK_PORTS = range(5190, 5210)
_MOTO_PROC = None


def _change_lane_diff_is_awsshaped(paths, sandbox):
    """True when any changed file's bytes mention AWS client shapes."""
    for rel in list(paths or [])[:40]:
        try:
            with open(os.path.join(sandbox, rel), 'rb') as fh:
                blob = fh.read(200000)
            if _AWS_SHAPE_PATTERN.search(blob.decode(errors='replace')):
                return True
        except OSError:
            continue
    return False


def _change_lane_aws_mock_boot():
    """Boots a loopback-only moto server on a free 127.0.0.1 port. Returns
    (proc, base_url) or (None, error). Dummy creds only; the process is
    killed by _change_lane_aws_mock_teardown. **Best-effort: a failed boot
    means the gate falls back to the plain slice run rather than blocking
    an otherwise-provable diff.**"""
    global _MOTO_PROC
    try:
        import socket
        for port in _AWS_MOCK_PORTS:
            with socket.socket() as probe:
                try:
                    probe.bind((_AWS_MOCK_HOST, port))
                except OSError:
                    continue
            _MOTO_PROC = subprocess.Popen(
                [sys.executable, '-m', 'moto.server', '-p', str(port),
                 '-H', _AWS_MOCK_HOST],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env={'AWS_ACCESS_KEY_ID': 'testing',
                     'AWS_SECRET_ACCESS_KEY': 'testing',
                     'AWS_DEFAULT_REGION': 'us-east-1',
                     'PATH': '/usr/bin:/bin:/usr/local/bin'})
            base_url = f'http://{_AWS_MOCK_HOST}:{port}'
            for _ in range(30):
                try:
                    with urllib.request.urlopen(base_url, timeout=2) as r:
                        if r.status == 200:
                            return _MOTO_PROC, base_url
                except Exception:
                    time.sleep(0.3)
            break
        _change_lane_aws_mock_teardown()
        return None, 'moto server did not come up on any loopback port'
    except Exception as e:
        _change_lane_aws_mock_teardown()
        return None, f'aws mock boot failed: {e}'


def _change_lane_aws_mock_teardown():
    """Kills the moto server and resets the handle. Never raises."""
    global _MOTO_PROC
    try:
        if _MOTO_PROC is not None:
            _MOTO_PROC.terminate()
            try:
                _MOTO_PROC.wait(timeout=10)
            except Exception:
                _MOTO_PROC.kill()
    except Exception:
        pass
    _MOTO_PROC = None
