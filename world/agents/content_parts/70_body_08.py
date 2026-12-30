
_GITHUB_SEARCH_TOOL = {
    'type': 'function',
    'function': {
        'name': 'github_search_code',
        'description': (
            "Search REAL public GitHub code by query (e.g. a library name, a config pattern, a "
            "function). Returns matching repos/files with URLs. Use this to find how real "
            "projects actually do something before copying or referencing a pattern. Search API "
            "is rate-limited harder than the core API (10/min), so keep code searches few."
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'query': {'type': 'string', 'description': 'A GitHub code-search query, e.g. "openrouter in:file language:python".'},
                'limit': {'type': 'integer', 'description': 'Max results to return (default 5, max 10).'},
            },
            'required': ['query'],
        },
    },
}

_GITHUB_TOOL_NAMES = ('github_get_repo', 'github_list_issues', 'github_get_issue', 'github_search_code', 'github_get_ci_run')


def _ci_log_excerpt(text, max_chars=8000):
    """Pull the failing surface of a CI job log: every error/warning line with
    a couple of lines of context, plus the job's tail. Live 2026-12-14: a CI
    fix loop ran all night on guesses because the investigation could not read
    the log (the public run page shows 'Sign in to view logs' to a headless
    fetch and the run list carries only status/conclusion)."""
    lines = (text or '').splitlines()
    if not lines:
        return ''
    hot = [i for i, ln in enumerate(lines)
           if ('##[error]' in ln or '##[warning]' in ln or 'FAILED' in ln
               or 'ERROR:' in ln or 'Error:' in ln or 'error:' in ln
               or 'exit code' in ln or 'FAILED ' in ln)]
    if not hot:
        return '\n'.join(lines[-80:])[:max_chars]
    take = set()
    for i in hot:
        for j in range(max(0, i - 2), min(len(lines), i + 3)):
            take.add(j)
    take.update(range(max(0, len(lines) - 12), len(lines)))
    out = []
    last = None
    for i in sorted(take):
        if last is not None and i - last > 1:
            out.append(f'[{i - last - 1} lines skipped]')
        out.append(lines[i])
        last = i
    return '\n'.join(out)[:max_chars]


def _make_github_tools_executor(agent_id, key):
    """github_get_repo / github_list_issues / github_get_issue / github_search_code
    -- thin wrappers over the shared _serve._api_execute chokepoint (registry-
    driven base URL + server-side credential injection + response wrapping).
    No struck_tools / no spend accrual: read-only, rate-limited (not gated),
    and free like Google."""

    def _owner_repo(args):
        owner = (args.get('owner') or '').strip()
        repo = (args.get('repo') or '').strip()
        return owner, repo

    def _get(url, purpose):
        # The credential and auth come from the registry, injected by
        # _api_execute; the executor only supplies the URL + purpose.
        out = _serve._api_execute(agent_id, key, url, 'GET', None,
                                  {'Accept': 'application/vnd.github+json'}, purpose)
        if out.get('ok') is not True:
            return None, out.get('reason') or out.get('error') or 'failed'
        return out.get('data'), None

    def execute_tool(name, args):
        args = args or {}
        base = _serve._api_base_url('api.github.com')
        q = _serve.urllib.parse.quote
        if name == 'github_get_repo':
            owner, repo = _owner_repo(args)
            if not owner or not repo:
                return 'owner and repo are required'
            data, error = _get(f'{base}/repos/{q(owner, safe="")}/{q(repo, safe="")}', 'read a GitHub repo')
            if error:
                return f'Could not read the repo: {error}'
            return json.dumps({
                'full_name': data.get('full_name'),
                'description': data.get('description'),
                'stars': data.get('stargazers_count'),
                'forks': data.get('forks_count'),
                'language': data.get('language'),
                'topics': data.get('topics'),
                'default_branch': data.get('default_branch'),
                'open_issues': data.get('open_issues_count'),
                'pushed_at': data.get('pushed_at'),
                'html_url': data.get('html_url'),
            }, indent=1)[:4000]
        if name == 'github_list_issues':
            owner, repo = _owner_repo(args)
            if not owner or not repo:
                return 'owner and repo are required'
            state = (args.get('state') or 'open').strip()
            limit = min(int(args.get('limit') or 10), 30)
            data, error = _get(
                f'{base}/repos/{q(owner, safe="")}/{q(repo, safe="")}/issues?state={state}&per_page={limit}',
                'list GitHub issues')
            if error:
                return f'Could not list issues: {error}'
            items = data if isinstance(data, list) else []
            rows = [{'number': it.get('number'), 'title': it.get('title'),
                     'state': it.get('state'), 'labels': [l.get('name') for l in (it.get('labels') or [])],
                     'comments': it.get('comments'), 'html_url': it.get('html_url')}
                    for it in items if 'pull_request' not in it]
            return json.dumps(rows, indent=1)[:4000]
        if name == 'github_get_issue':
            owner, repo = _owner_repo(args)
            number = args.get('issue_number')
            if not owner or not repo or number is None:
                return 'owner, repo, and issue_number are required'
            repo_base = f'{base}/repos/{q(owner, safe="")}/{q(repo, safe="")}'
            data, error = _get(f'{repo_base}/issues/{int(number)}', 'read a GitHub issue')
            if error:
                return f'Could not read the issue: {error}'
            if data.get('pull_request'):
                return f'#{number} is a pull request, not an issue -- use the issues list.'
            comments_data, comments_error = _get(f'{repo_base}/issues/{int(number)}/comments?per_page=20', 'read issue comments')
            comments = []
            if not comments_error and isinstance(comments_data, list):
                comments = [{'user': (c.get('user') or {}).get('login'), 'body': c.get('body')[:1000]}
                            for c in comments_data]
            return json.dumps({
                'number': data.get('number'), 'title': data.get('title'),
                'state': data.get('state'), 'labels': [l.get('name') for l in (data.get('labels') or [])],
                'body': (data.get('body') or '')[:2000], 'html_url': data.get('html_url'),
                'top_comments': comments,
            }, indent=1)[:5000]
        if name == 'github_search_code':
            query = (args.get('query') or '').strip()
            if not query:
                return 'query is required'
            limit = min(int(args.get('limit') or 5), 10)
            data, error = _get(f'{base}/search/code?q={q(query, safe="")}&per_page={limit}', 'search GitHub code')
            if error:
                return f'Could not search code: {error}'
            items = (data or {}).get('items') or []
            rows = [{'repo': ((it.get('repository') or {}).get('full_name')),
                     'path': it.get('path'), 'html_url': it.get('html_url')} for it in items]
            return json.dumps({'total_count': data.get('total_count'), 'matches': rows}, indent=1)[:4000]
        if name == 'github_get_ci_run':
            owner, repo = _owner_repo(args)
            if not owner or not repo:
                return 'owner and repo are required'
            limit = min(int(args.get('limit') or 10), 20)
            sha = (args.get('sha') or '').strip()
            branch = (args.get('branch') or '').strip()
            if sha:
                url = f'{base}/repos/{q(owner, safe="")}/{q(repo, safe="")}/commits/{q(sha, safe="")}/check-runs'
                purpose = 'check CI runs for one commit'
            else:
                url = f'{base}/repos/{q(owner, safe="")}/{q(repo, safe="")}/actions/runs?per_page={limit}'
                if branch:
                    url += f'&branch={q(branch, safe="")}'
                purpose = 'check recent CI runs on a repo/branch'
            data, error = _get(url, purpose)
            if error:
                return f'Could not read CI runs: {error}'
            if sha and isinstance(data, dict):
                runs = [{'id': r.get('id'), 'name': r.get('name'),
                         'status': r.get('status'), 'conclusion': r.get('conclusion'),
                         'sha': (r.get('head_sha') or '')[:12]}
                        for r in ((data.get('check_runs') or [])[:limit])]
            else:
                raw = ((data or {}).get('workflow_runs') or [])[:limit]
                runs = [{'id': r.get('id'), 'workflow': r.get('name'),
                         'status': r.get('status'), 'conclusion': r.get('conclusion'),
                         'branch': r.get('head_branch'),
                         'sha': (r.get('head_sha') or '')[:12],
                         'created': r.get('created_at')} for r in raw]
            result = {'runs': runs}
            # include_log (2026-12-14): status/conclusion alone left the fix
            # loop guessing. Open the failed run's jobs and pull the failing
            # job's log excerpt. All three calls are read-only GETs.
            if args.get('include_log'):
                result['failing_jobs'] = []
                result['log_excerpt'] = None
                if not any(str(r.get('conclusion') or '') == 'failure' for r in runs):
                    # Nothing red in the returned window: a second fetch could
                    # only look at NEWER runs, and a fix premise anchored on an
                    # all-green window is void already. Answer without a call.
                    result['log_excerpt'] = 'no failed run in the returned window'
                else:
                    runs_list_url = f'{base}/repos/{q(owner, safe="")}/{q(repo, safe="")}/actions/runs?per_page=20'
                    if branch:
                        runs_list_url += f'&branch={q(branch, safe="")}'
                    list_data, list_error = _get(runs_list_url, 'list workflow runs to open a failing log')
                    target = None
                    for r in ((list_data or {}).get('workflow_runs') or []):
                        if sha and (r.get('head_sha') or '').startswith(sha):
                            target = r
                            break
                    if target is None:
                        for r in ((list_data or {}).get('workflow_runs') or []):
                            if r.get('conclusion') == 'failure':
                                target = r
                                break
                    if target is None:
                        result['log_excerpt'] = ('no workflow run matched'
                                                 + (f' sha {sha}' if sha else ' with conclusion=failure')
                                                 + ' in the latest 20 runs')
                    else:
                        result['run'] = {'id': target.get('id'), 'url': target.get('html_url'),
                                         'sha': (target.get('head_sha') or '')[:12]}
                        jobs_data, jobs_error = _get(
                            f'{base}/repos/{q(owner, safe="")}/{q(repo, safe="")}/actions/runs/{target.get("id")}/jobs?per_page=20',
                            'list jobs of a failing workflow run')
                        if jobs_error:
                            result['log_excerpt'] = f'jobs fetch failed: {jobs_error}'
                        else:
                            jobs = (jobs_data or {}).get('jobs') or []
                            result['failing_jobs'] = [
                                {'name': j.get('name'), 'conclusion': j.get('conclusion'),
                                 'url': j.get('html_url')}
                                for j in jobs if j.get('conclusion') not in ('success', 'skipped', None)][:3]
                            job = next((j for j in jobs if j.get('conclusion') == 'failure'),
                                       next((j for j in jobs if j.get('conclusion') not in ('success', 'skipped', None)), None))
                            if job is None:
                                result['log_excerpt'] = 'no failed job in this run (it may have been cancelled)'
                            else:
                                logs_out = _serve._api_execute(
                                    agent_id, key,
                                    f'{base}/repos/{q(owner, safe="")}/{q(repo, safe="")}/actions/jobs/{job.get("id")}/logs',
                                    'GET', None, {'Accept': 'text/plain'}, 'read the failing CI job log')
                                if logs_out.get('ok') is not True:
                                    result['log_excerpt'] = ('log fetch failed: '
                                                             + str(logs_out.get('error') or logs_out.get('reason') or 'no body'))
                                elif not logs_out.get('textBody'):
                                    result['log_excerpt'] = 'log fetch returned no body'
                                else:
                                    result['log_excerpt'] = _ci_log_excerpt(logs_out['textBody'])
            return json.dumps(result, indent=1)[:12000]
        raise ValueError(f'unknown tool: {name}')
    return execute_tool


_SPIKE_REPORT_DELIVERABLE_SIGNALS = (
    'library file', 'saved file', 'saved deliverable', 'saved artifact',
    'missing deliverable', 'missing report', 'report is missing',
    'write the file', 'save the file', 'save a file', 'write a report',
    'saved report', 'deliverable is missing', 'artifact is missing',
    # A diagnosis request's remedy is a saved diagnosis document, not a code
    # change. A "Diagnose X" finding filed as bug/code demanded the coding
    # lane's evidence from a diagnosis task whose workers could only write a
    # note -- 83 copies of one family refused at the completion gate in 24h
    # (live 2026-12-03, MAYA-43: "Diagnose blocked audit spike report
    # contract"). The diagnostic WORK still runs; if it uncovers a real code
    # defect, the diagnosis's own finding triage files that as a fresh bug.
    'diagnos', 'root cause',
)

_SPIKE_ISSUE_PROBLEM_SIGNALS = (
    'gap', 'problem', 'missing', 'broken', 'needs', 'fails', 'failed', 'unable',
    'should', 'recommend', 'issue', 'risk', 'limitation', 'error', 'bug',
    'outdated', 'stale', 'vulnerability', 'unmet', 'incomplete', 'crashed',
    'crash', 'not work', 'doesn\'t work', 'can\'t', 'inconsisten', 'incorrect',
    'defect', 'regression', 'worrying', 'concern', 'concerned', 'critical',
)


def _finding_triage_digest(finding, signals, limit=1500):
    text = (finding or '').strip()
    if len(text) <= limit:
        return text, None
    lines = text.splitlines()
    start = 0
    for i, raw in enumerate(lines):
        stripped = raw.strip()
        if not stripped.startswith('##'):
            continue
        label = stripped.lstrip('#').strip().lower()
        if any(k in label for k in ('problem', 'finding', 'issue')):
            start = i
            break
    picked = []
    headline = None
    for raw in lines[start:]:
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        heading = line.startswith('###')
        if heading and headline is None and any(sig in low for sig in signals):
            headline = line.lstrip('#').strip()[:140]
        if heading or line.startswith('**') or any(sig in low for sig in signals):
            picked.append(line[:300])
        if len(picked) >= 12:
            break
    if not picked:
        picked = [line.strip()[:300] for line in lines if line.strip()][:8]
    return '\n'.join(picked)[:limit], headline


def _spike_file_issue_wish(finding, task, name, backlog):
    """W3: does this spike's finding identify a real, actionable gap worth
    filing as an issue, and if so, what should the wish look like?

    Workers have almost no autonomous self-proposal path (file_issue is
    HTTP-endpoint-only). A worker who spots a real gap mid-spike currently has
    no model-driven way to propose it. This is the model-driven probe: run in
    the executor thread against the snapshot, it returns a fileIssue WISH dict
    -- it NEVER files anything itself (file_issue mutates shared state and must
    only run inside the tick's single read-modify-write, in sim.py). The sim
    side resolves the owning team against LIVE state, dedups, and files.

    Cheap first: a deterministic problem-signal pre-filter on the finding
    text. No signal -> 'none' -> no Jev spend at all (most spikes are
    informational and should stay that way -- a spike worker who files on
    every investigation would be spamming the backlog). Only when a signal is
    present do we ask Jev for an explicit file/no-file verdict (file_bug /
    file_story / none / inconclusive -- the fourth option exists because a
    large share of real findings report "could not verify" rather than "all
    fine", and forcing that class into the none-vs-bug binary was the single
    biggest driver of low-confidence triage answers)."""
    # Agent-rules overlay (059_agent_rules): agents can grow the signal
    # vocabulary additively as findings drift; the built-in list is the
    # floor.
    signals = _SPIKE_ISSUE_PROBLEM_SIGNALS + tuple(
        _serve._agent_rules_table('spikeProblemSignals') or ())
    if not (finding or '').strip():
        return None
    haystack = ' '.join((finding or '').split()).lower()
    if not any(sig in haystack for sig in signals):
        return None
    digest, digest_headline = _finding_triage_digest(finding, signals)
    headline = digest_headline or next(
        (line.strip() for line in (finding or '').splitlines() if line.strip()), None)
    if not headline:
        headline = (backlog or '').strip() or 'gap found during spike'  # pragma: no cover -- the empty-finding pre-filter above guarantees a non-blank first line
    prompt = (
        f'{name} just finished a time-boxed spike on "{backlog}" and reported this '
        f'finding:\n\n"{digest[:1500]}"\n\n'
        f'Does this finding identify at least one concrete, real, actionable gap '
        f'-- a bug, a missing capability, a broken integration, or a real '
        f'limitation worth filing as a backlog issue? Or is it just an '
        f'informational investigation into something that is actually fine?')
    decision = _serve._call_openrouter_decision_sync(
        _serve._jev_model(), {'messages': [], 'signals': {}},
        {'choice': {'type': 'choice', 'instructions': prompt,
                    'criteria': {
                        'file_bug': 'Yes -- it names a concrete defect or breakage that should be FIXED (something behaves wrongly or not at all).',
                        'file_story': 'Yes -- it names a real missing capability or gap worth BUILDING or adding (not a defect, but something that should exist).',
                        'none': 'No -- the finding is informational, says things are fine, or only surfaces expected limitations with nothing worth filing.',
                        'inconclusive': 'No -- the finding could not gather enough evidence to say either way (unverified, blocked access, empty workspace): not worth filing until someone re-runs it with working access.'}},
             '_kind': 'finding_triage'})
    choice, confidence, _ = _serve._jev_choice(decision)
    if choice not in ('file_bug', 'file_story'):
        return None
    # Escalate instead of guess (routing rule lane 4, core/jev.py): a
    # low-confidence file_bug/file_story verdict used to mint a backlog card
    # as if it were certain -- pure guess-churn the groomer then had to
    # reject. Below the operator's live confidence floor the finding is NOT
    # filed; it surfaces as an internal signal the RVP's digest scan
    # triages, the same lane every other unsure anomaly takes.
    floor = _serve._effective_safety_confidence()
    if confidence < floor:
        try:
            _serve.log_action('system', 'finding_triage_unsure', {
                'headline': (headline or '')[:160],
                'choice': choice,
                'confidence': round(float(confidence), 3),
                'floor': round(float(floor), 3),
                'taskId': (task or {}).get('id')})
        except Exception:
            pass
        return None
    feature = (task.get('projectLabel') or task.get('productId') or task.get('room') or 'pressoffice') or 'pressoffice'
    title = headline[:140]
    summary = f'{name} ({backlog[:120]}): {headline}'[:300]
    # A finding whose remedy is a saved document is a report card, not a code
    # fix. Mint it as a spike with an explicit report deliverable so the
    # completion gate has a contract it can satisfy (task-417 looped because
    # this became a bug card that could never publish code).
    report_deliverable = any(sig in haystack for sig in _SPIKE_REPORT_DELIVERABLE_SIGNALS)
    # A Jev file_bug verdict names a CONCERN, not a code remedy. The recurring
    # audit-scan findings (an observed machinery behavior like a benign
    # scheduled-item skip, a low-severity pattern note, a "should" style
    # recommendation) cannot publish code, so as bug/code cards they could
    # only loop on missing_saved_deliverable (live 2026-11-30: 27 of 30
    # completion refusals were re-filed [BUG] audit-scan findings whose
    # remedy was verification/report). Route machinery observations and
    # recommendations to the report lane; only findings that demand a real
    # code remedy stay bug/code.
    machinery_observation = any(sig in haystack for sig in (
        'scheduled_item_skipped', 'pattern-suppressed', 'pattern_suppressed',
        'already recovered', 'already resolved', 'already covered', 'benign',
        'no action needed', 'low severity', 'severity: low', '(low)',
        'advisory', 'observation only', 'recommend', 'consider',
        'review whether', 'investigate whether'))
    issue_type = 'bug' if choice == 'file_bug' else 'story'
    deliverable = 'code'
    if report_deliverable or machinery_observation:
        issue_type = 'spike'
        deliverable = 'report'
    return {
        'issueType': issue_type,
        'deliverable': deliverable,
        'summary': summary,
        'title': title,
        'feature': feature,
        'description': (finding or '')[:3000],
        'teamId': task.get('teamId'),
    }


_MEETING_READ_MAX_FILES = 3
_MEETING_READ_TOTAL_BYTES = 512 * 1024
_MEETING_READ_HEAD_BYTES = 48 * 1024
_MEETING_READ_TAIL_BYTES = 24 * 1024
_MEETING_HEADING_RE = re.compile(r'^(#{1,6} \S|\*\*\S)')


def _meeting_outline(text):
    """Heading lines with 1-based line numbers for an elided file: the
    outline is how the scribe knows what EXISTS beyond the shown excerpt.
    Live failure (NORA-172): a 190KB document was truncated at 24KB and the
    panel 'found' that BP-07 and BP-70 were missing -- both sit far past the
    cut. A heading index makes the unseen sections visible as names."""
    lines = []
    for number, line in enumerate(text.splitlines(), start=1):
        if _MEETING_HEADING_RE.match(line):
            lines.append(f'  L{number}: {line.strip()[:110]}')
    return '\n'.join(lines[:120])


def _meeting_read_paths(agenda):
    """The READ: directives a meeting card's agenda carries -- one `READ: <path>`
    line per repository file the scribe must actually read. Bounded: at most
    _MEETING_READ_MAX_FILES distinct paths; duplicates and empties dropped."""
    paths = []
    for line in (agenda or '').splitlines():
        stripped = line.strip()
        if not stripped.upper().startswith('READ:'):
            continue
        path = stripped[5:].strip()
        if path and path not in paths:
            paths.append(path)
        if len(paths) >= _MEETING_READ_MAX_FILES:
            break
    return paths


def _meeting_source_roots():
    """Anchor directories a meeting's READ: paths may resolve against, most
    likely first: the repository root (derived from the serve module's own
    location -- serve.py lives at <repo>/world/serve.py, so the root is two
    levels up) and then the process CWD (which launchd sets to <repo>/world,
    where data/ and fast_lanes.json live). Containment is checked per anchor
    at read time, so a path is only ever read inside one of these roots."""
    roots = []
    serve_file = getattr(_serve, '__file__', None)
    if serve_file:
        repo_root = os.path.dirname(os.path.dirname(
            os.path.abspath(serve_file)))
        if repo_root and os.path.isdir(repo_root):
            roots.append(repo_root)
    cwd = os.getcwd()
    if cwd not in roots:
        roots.append(cwd)
    return roots


def _meeting_source_material(agenda):
    """Expand the agenda's READ: directives into an inline SOURCE MATERIAL
    section the scribe prompt carries. This is the meeting's document access:
    a meeting executor is a single non-tool deliberation, so without this the
    scribe improvises -- the live failure was a review panel inventing tables,
    endpoints, and retry policies no code implements (task-2876). Grounding
    rule: every claim about these files must come from this text or be flagged
    as the panel's opinion. Fail-soft per file; a path is resolved against
    each anchor root and refused if it escapes all of them."""
    paths = _meeting_read_paths(agenda)
    if not paths:
        return ''
    roots = [os.path.realpath(root) for root in _meeting_source_roots()]
    parts = []
    for path in paths:
        read = None
        for root in roots:
            try:
                real = os.path.realpath(os.path.join(root, path))
            except OSError:
                continue
            if real != root and not real.startswith(root + os.sep):
                continue
            try:
                with open(real, 'r', encoding='utf-8',
                          errors='replace') as handle:
                    read = handle.read(_MEETING_READ_TOTAL_BYTES)
                break
            except OSError:
                read = None
                continue
        if read is None:
            # Distinguish the two failure shapes the panel must tell apart:
            # a refused escape vs a path that simply is not there. A path
            # that escaped EVERY anchor is refused; one contained in an
            # anchor but missing is unreadable.
            escaped_everywhere = all(
                not os.path.realpath(os.path.join(root, path)).startswith(
                    root + os.sep)
                for root in roots)
            if escaped_everywhere:
                parts.append(f'--- {path}: refused (outside the repository)')
            else:
                parts.append(f'--- {path}: unreadable '
                             '(No such file or directory)')
            continue
        if len(read) > _MEETING_READ_HEAD_BYTES + _MEETING_READ_TAIL_BYTES:
            # Oversized file: show head + tail plus an OUTLINE of every
            # heading in the WHOLE file, so the panel can see the sections
            # it was not shown and never claims one is missing (NORA-172).
            outline = _meeting_outline(read)
            read = (read[:_MEETING_READ_HEAD_BYTES]
                    + '\n... [MIDDLE ELIDED -- large file; every heading of '
                    'the full file is listed under OUTLINE below. A section '
                    'you cannot see in the excerpt still EXISTS -- judge it '
                    'only from the outline, never claim it is missing] ...\n'
                    + read[-_MEETING_READ_TAIL_BYTES:]
                    + ('\n\nOUTLINE (every heading in the full file):\n'
                       + outline if outline else ''))
            header = f'--- {path} ({_MEETING_READ_TOTAL_BYTES}-byte read cap; TRUNCATED) ---'
        else:
            header = f'--- {path} ---'
        parts.append(f'{header}\n{read}')
    if not parts:
        return ''
    return ('\n\nSOURCE MATERIAL (read from the repository just now; ground '
            'every claim about these files in this text, and flag anything '
            'beyond it explicitly as the panel\'s opinion):\n\n'
            + '\n\n'.join(parts))


# Deterministic panel protocol (operator, 2026-12-16): the legacy meeting
# executor is ONE model call role-playing every attendee, which is
# structurally hallucination-prone -- live, the low band invented papers
# ("Paper 12"), tank components ("Context_Manager"), and owners that exist
# nowhere, and the mid band failed its call outright. The round-based
# protocol instead convenes the panel ONE SPEAKER PER CALL: every turn is
# prompted only as that speaker, sees the real transcript so far, and any
# citation-style id it names is mechanically checked against the READ:
# source (one grounded rewrite, then an explicit ungrounded flag). The
# scribe then writes minutes ONLY from the collected turns, and its own
# citations are validated the same way -- a scribe that keeps inventing
# citations writes nothing rather than a plausible fiction. No single call
# can hallucinate the other attendees, and the mechanical id check keeps
# fabricated references out of the record even when a speaker drifts.
# MEETING_PROTOCOL=rounds (default) | panel (legacy single-call scribe).
_MEETING_TURN_MAX_SPEAKERS = 11
_MEETING_GROUNDING_RE = re.compile(r'\b\d{4}\.\d{4,5}\b')


def _meeting_protocol():
    try:
        return str(_serve._load_env().get(
            'MEETING_PROTOCOL', 'rounds')).strip().lower()
    except Exception:
        return 'rounds'


def _grounding_ids(text):
    """Citation-style ids present in a text (the mechanical grounding set)."""
    return set(_MEETING_GROUNDING_RE.findall(text or ''))


def _meeting_turn_reply(role, speaker_name, facilitator_name, title, agenda,
                        source_block, transcript_text, task_id,
                        attendee_names, optional_ctx, request_ctx,
                        screen_ctx, violation=None):
    """One panel turn: a single model call that may speak ONLY as
    `speaker_name`. role: 'open' (facilitator frames the agenda), 'position'
    (an attendee states their view), 'retry' (a grounded rewrite after a
    fabricated citation), 'scribe' (the minutes, from the transcript only).
    Returns '' on failure -- never raises."""
    if role == 'scribe':
        purpose = (f'Synthesize the meeting minutes from the panel transcript: '
                   f'{title[:160]}')
        max_tokens = 1600
    else:
        purpose = f'Panel speaker turn for a think tank meeting: {title[:160]}'
        # 350 total tokens truncated speaker turns mid-sentence (live
        # 2026-12-21, ELI-78): the meeting tier resolves to REASONING models
        # (groq gpt-oss-120b et al) whose hidden reasoning spends the same
        # cap before any visible text, so a ~120-word position died with
        # several lines still owed. 900 gives a full position plus reasoning
        # headroom on a reasoning model without inviting 350-word essays --
        # the turn prompt still asks for under 150 words.
        max_tokens = 900
    tier_slug = _serve._resolve_model_tier(purpose)
    if not tier_slug:
        return ''
    roster = ', '.join(attendee_names) or '(none)'
    if role == 'scribe':
        minutes_guide = skill_prompts.load_skill_prompt(
            'meeting-minutes', fallback=_MEETING_MINUTES_FALLBACK)
        system = (
            'You are the scribe for a think tank panel meeting. The panel has '
            'already happened: the transcript below contains every turn the '
            'attendees actually spoke, one speaker per turn. Follow this '
            f'playbook:\n\n{minutes_guide}\n\n'
            'Hard rules: use ONLY the transcript; never invent a turn, a '
            'speaker, a paper id, a component, or an owner that is not in it; '
            'every citation you write must appear in the transcript or the '
            'source material.')
        user = (f"Meeting: {title}\n\n{request_ctx}{screen_ctx}"
                f"Agenda:\n{agenda or '(none given)'}"
                f"{source_block}\n\n"
                f"Facilitator: {facilitator_name}\n"
                f"Attendees: {roster}\n"
                + optional_ctx +
                f"Transcript (verbatim turns):\n{transcript_text}\n\n"
                'Write the minutes now.')
    else:
        system = (
            f'You are {speaker_name}, a member of a think tank panel meeting '
            f'facilitated by {facilitator_name}. Speak ONLY as {speaker_name}: '
            "never write another attendee's lines, never invent a speaker "
            'label. Be grounded: cite paper ids ONLY from the SOURCE material '
            'below; if you have nothing to add, reply exactly "(pass)". '
            'Keep it under 150 words.')
        if role == 'open':
            ask = ('You convene the meeting. Frame what the panel must decide '
                   'and in what order, in your own voice.')
        elif role == 'retry':
            ask = ('Rewrite your position, GROUNDED: your previous turn cited '
                   f'{", ".join(sorted(violation or ["it"]))}, which do NOT '
                   'appear in the source. Cite only ids that appear in the '
                   'source, or none.')
        else:
            ask = ('Give YOUR position on the agenda: one thing worth '
                   'integrating (name the concrete tank component it would '
                   'improve), one thing to reject, and one honest skepticism '
                   'line. Respond to what other speakers actually said; do '
                   'not repeat them.')
        user = (f"Meeting: {title}\n\n{request_ctx}{screen_ctx}"
                f"Agenda:\n{agenda or '(none given)'}"
                f"{source_block}\n\n"
                f"Facilitator: {facilitator_name}\n"
                f"Attendees: {roster}\n"
                + optional_ctx +
                (f"Transcript so far:\n{transcript_text}\n\n"
                 if transcript_text else '')
                + ask)
    reply = _plain_completion(tier_slug, [
        {'role': 'system', 'content': system},
        {'role': 'user', 'content': user},
    ], max_tokens, service='meeting', task_id=task_id)
    return (reply or '').strip()


def _meeting_speaking_turn(role, speaker_name, facilitator_name, title, agenda,
                           source_block, transcript_text, task_id,
                           attendee_names, optional_ctx, request_ctx,
                           screen_ctx, grounding):
    """One grounded turn with one mechanical retry: returns (text, ungrounded).
    A turn whose citations are absent from the source gets one rewrite; a
    rewrite that still drifts is returned flagged so the scribe may not use
    it for decisions."""
    reply = _meeting_turn_reply(
        role, speaker_name, facilitator_name, title, agenda, source_block,
        transcript_text, task_id, attendee_names, optional_ctx, request_ctx,
        screen_ctx)
    if not reply:
        return '', False
    bad = _grounding_ids(reply) - grounding
    if not bad:
        return reply, False
    retry = _meeting_turn_reply(
        'retry', speaker_name, facilitator_name, title, agenda, source_block,
        transcript_text, task_id, attendee_names, optional_ctx, request_ctx,
        screen_ctx, violation=bad)
    final = retry if retry else reply
    return final, bool(_grounding_ids(final) - grounding)


def _run_meeting_rounds(task, title, agenda, source_block, facilitator_name,
                        attendee_names, optional_ctx, request_ctx, screen_ctx):
    """Convene the panel one speaker per call and write minutes from the real
    transcript. Returns the card note (transcript + minutes) or None on a
    fail-closed path (the operator directive: never fall back to the
    single-call panel, which is the hallucination risk this replaces)."""
    task_id = task.get('id')
    speakers = [n for n in attendee_names if n != facilitator_name]
    if len(speakers) > _MEETING_TURN_MAX_SPEAKERS:
        speakers = speakers[:_MEETING_TURN_MAX_SPEAKERS]
    grounding = _grounding_ids(source_block)
    lines = []

    def _emit(speaker, text, ungrounded):
        if not text:
            lines.append(f'{speaker}: (no response)')
            return
        lines.append(speaker + ': ' + text + (
            '  [ungrounded citation -- excluded from decisions]'
            if ungrounded else ''))

    # 1. The facilitator opens: what must be decided, in what order.
    text, ungrounded = _meeting_speaking_turn(
        'open', facilitator_name, facilitator_name, title, agenda,
        source_block, '', task_id, attendee_names, optional_ctx,
        request_ctx, screen_ctx, grounding)
    if not text:
        return None
    _emit(facilitator_name, text, ungrounded)
    # 2. Every attendee speaks once, seeing only the real turns so far.
    for name in speakers:
        text, ungrounded = _meeting_speaking_turn(
            'position', name, facilitator_name, title, agenda, source_block,
            '\n\n'.join(lines), task_id, attendee_names, optional_ctx,
            request_ctx, screen_ctx, grounding)
        _emit(name, text, ungrounded)
    spoke = sum(1 for line in lines
                if not line.endswith('(no response)'))
    if spoke < 2:
        return None
    # 3. The scribe writes minutes ONLY from the collected turns; its
    # citations are validated against transcript + source, with one
    # grounded rewrite. A scribe that keeps inventing citations writes
    # nothing (fail-closed) instead of a plausible fiction.
    transcript_text = '\n\n'.join(lines)
    allowed = grounding | _grounding_ids(transcript_text)
    minutes = _meeting_turn_reply(
        'scribe', facilitator_name, facilitator_name, title, agenda,
        source_block, transcript_text, task_id, attendee_names,
        optional_ctx, request_ctx, screen_ctx)
    if not minutes:
        return None
    bad = _grounding_ids(minutes) - allowed
    if bad:
        retry = _meeting_turn_reply(
            'scribe', facilitator_name, facilitator_name, title, agenda,
            source_block, transcript_text, task_id, attendee_names,
            optional_ctx, request_ctx, screen_ctx, violation=bad)
        if retry and not (_grounding_ids(retry) - allowed):
            minutes = retry
        else:
            return None
    # ELI-38/39: persist the FULL record to the Library and point the note
    # at the file. Fail-open on the write, like the legacy path. A
    # client-scoped meeting's minutes land inside the engagement's
    # namespace (clients/<scope>/minutes/) so the read guard protects them.
    note = ('[DETERMINISTIC PANEL TRANSCRIPT -- one speaker per turn]\n\n'
            + transcript_text + '\n\n---\n\n' + minutes)
    try:
        import agents.minutes_persist as _minutes_persist
        saved = _minutes_persist.persist_meeting_minutes(
            task_id, note, scope=_serve._task_client_scope(task))
        if saved:
            note += f'\n\nFull minutes saved to: {saved}'
    except Exception:
        pass
    return note


def _run_meeting_content(snapshot, agent_id, task, base_ctx=None):
    """A MEETING card: the facilitator (task['facilitatorId'], falling
    back to the assigned agent) convenes the meeting and writes the
    minutes into the card's note -- the note IS the deliverable, and
    the card closes on it (taskType 'meeting' is a non-gated lane, so
    no peer gate opens). One non-tool completion: a meeting is a
    single deliberation, not a multi-phase investigation. The
    facilitator role-plays the convened attendees discussing the
    agenda, then records topic / attendees / discussion / decisions /
    action items with owners. Fail-closed like every executor: a
    meeting that cannot write minutes still lands an explicit note
    (completion evidence is mandatory -- never a silent empty card)."""
    import sim as _sim_module
    name = _agent_name(snapshot, agent_id)
    title = task.get('title') or ''
    agenda = (task.get('instructions') or '').strip()
    full_transcript = '[FULL TRANSCRIPT]' in agenda.upper()
    if full_transcript:
        agenda = agenda.replace('[FULL TRANSCRIPT]', '').replace('[full transcript]', '').strip()
    facilitator_id = task.get('facilitatorId')
    facilitator_name = _agent_name(snapshot, facilitator_id) if facilitator_id else name
    # Meeting-request description (collaboration layer slice 3.5): the why and
    # context behind the meeting, separate from the agenda (instructions). The
    # scribe/panel writer sees it so the minutes state why the meeting was
    # convened, not just what was discussed.
    description = (task.get('description') or '').strip()
    request_ctx = f'Description: {description}\n\n' if description else ''
    # Shared screen (slice 3.6): a repo path every attendee is looking at.
    # It shows in the prompt as the meeting's visual focus AND grounds the
    # discussion as source material (same READ expansion the agenda gets);
    # duplicate READs of the same path via the agenda are deduped by
    # _meeting_read_paths.
    screen = (task.get('screen') or '').strip()
    screen_ctx = f'Shared screen: {screen}\n\n' if screen else ''
    source_block = _meeting_source_material(
        agenda + ('\nREAD: %s' % screen if screen else ''))
    attendee_names = [_agent_name(snapshot, aid)
                      for aid in (task.get('attendees') or [])]
    # Slice 3.7: OPTIONAL attendees (attend only if able) get their own
    # prompt line so the scribe records who was required vs optional.
    optional_names = [_agent_name(snapshot, aid)
                      for aid in (task.get('optionalAttendees') or [])]
    optional_ctx = (f"Optional attendees: {', '.join(optional_names) or '(none)'}\n"
                    if optional_names else '')
    if facilitator_name not in attendee_names:
        attendee_names = [facilitator_name] + attendee_names

    # Item 4 gate up front: a meeting that has already used its full
    # model-spend budget is failed closed BEFORE it resolves a tier or
    # makes any call -- no further money is spent, and the sim sees
    # budgetExhausted and runs its notify + fail-closed branch.
    if _serve._task_budget_exhausted(task.get('id')):
        spent, attempts = _serve._task_budget_spent(task.get('id'))
        _sim_module._store_content_result(task.get('id'), {
            'ok': False,
            'budgetExhausted': True,
            'taskSpendUsd': spent,
            'taskSpendAttempts': attempts,
            'note': f'Meeting "{title}" was paused before it started: this task '
                    f'already used its full model-spend budget (${spent:.4f} spent).',
        })
        return
    # Deterministic panel protocol (default). One speaker per call, grounded
    # citations, scribe writes only from the real transcript. 'panel' env
    # reverts to the legacy single-call scribe below. A meeting with no
    # attendees BESIDES the facilitator has nothing to round-robin, so it
    # stays on the legacy path.
    if _meeting_protocol() != 'panel' and \
            [n for n in attendee_names if n != facilitator_name]:
        note = _run_meeting_rounds(
            task, title, agenda, source_block, facilitator_name,
            attendee_names, optional_ctx, request_ctx, screen_ctx)
        if note is not None:
            _sim_module._store_content_result(task.get('id'), {
                'note': note, 'ok': True,
            })
            return
        _sim_module._store_content_result(task.get('id'), {
            'note': f'Meeting "{title}" was convened by {facilitator_name}, '
                    'but the turn-based panel could not complete (a speaker '
                    'or scribe call failed); no minutes were written. '
                    'Fail-closed: no role-played substitute was written.',
            'ok': False,
        })
        return
    tier_slug = _serve._resolve_model_tier(
        f'Facilitate a team meeting and write up the minutes: {title[:200]}')
    if not tier_slug:
        _sim_module._store_content_result(task.get('id'), {
            'note': f'Held "{title}", but no model tier is configured yet.',
            'ok': False,
        })
        return
    if full_transcript:
        system = (
            'You are writing the full transcript of a panel discussion in an '
            'AI think tank. The meeting has already happened in-world. Write '
            'the complete conversation turn by turn, with each attendee '
            'speaking in their own voice. Include real disagreement, evidence '
            'from the source, and a final decisions/action-items section. Do '
            'not summarize or compress the discussion into minutes. Do not '
            'invent facts that are not in the agenda or source.'
        )
        user = (f"Panel: {title}\n\n{request_ctx}{screen_ctx}"
                f"Agenda and source material:\n{agenda or '(none given)'}"
                f"{source_block}\n\n"
                f"Facilitator: {facilitator_name}\n"
                f"Attendees: {', '.join(attendee_names) or '(none)'}\n"
                + optional_ctx +
                'Write the full panel conversation now, with a speaker label on every turn.')
        max_tokens = 7000
    else:
        minutes_guide = skill_prompts.load_skill_prompt(
            'meeting-minutes', fallback=_MEETING_MINUTES_FALLBACK)
        system = (
            'You are the scribe for a team meeting in an AI think tank. The '
            'meeting has already happened in-world: the facilitator convened the '
            'listed attendees, they discussed the agenda, and you are writing the '
            'minutes now. Follow this playbook:\n\n'
            f'{minutes_guide}'
        )
        user = (f"Meeting: {title}\n\n{request_ctx}{screen_ctx}"
                f"Agenda:\n{agenda or '(none given)'}"
                f"{source_block}\n\n"
                f"Facilitator: {facilitator_name}\n"
                f"Attendees: {', '.join(attendee_names) or '(none)'}\n"
                + optional_ctx +
                'Write the minutes now.')
        max_tokens = 1200
    minutes = _plain_completion(tier_slug, [
        {'role': 'system', 'content': system},
        {'role': 'user', 'content': user},
    ], max_tokens, service='meeting', task_id=task.get('id'))
    if minutes:
        # ELI-38/39 (operator, 2026-12-14): the card note alone gets
        # truncated by downstream digests -- persist the FULL minutes to
        # the Library and point the note at the file so any agent can
        # re-read the discussion verbatim. Fail-open: a Library write
        # failure must not fail the meeting close. Client-scoped meetings
        # relocate into the engagement's namespace (the read guard).
        import agents.minutes_persist as _minutes_persist
        saved = _minutes_persist.persist_meeting_minutes(
            task.get('id'), minutes, scope=_serve._task_client_scope(task))
        note = minutes + (f'\n\nFull minutes saved to: {saved}'
                          if saved else '')
        _sim_module._store_content_result(task.get('id'), {
            'note': note, 'ok': True,
        })
        return
    _sim_module._store_content_result(task.get('id'), {
        'note': f'Meeting "{title}" was convened by {facilitator_name} with '
                f"{', '.join(attendee_names) or 'no attendees'}, but the "
                'minutes could not be written (the model call failed).',
        'ok': False,
    })


def _spike_first_tool(backlog, instructions):
    """Pick the one tool a spike must call before it may settle. Kept as a
    named function so the social path is directly testable: a Facebook or
    Instagram investigation must mint its read-only handle first, not spend
    turn one on the curated RSS feeds."""
    if _spike_wants_social_login(backlog, instructions):
        return 'search_web' if _serve.TAVILY_API_KEY else True
    if _spike_wants_receipt_audit(backlog, instructions):
        return 'read_db_records'
    if _spike_wants_internal_review(backlog, instructions):
        return 'search_library'
    if _spike_wants_x_trending(backlog, instructions):
        return 'x_trending_topics'
    if _spike_wants_linkedin_search(backlog, instructions):
        return 'search_linkedin_posts'
    if _spike_wants_github(backlog, instructions):
        return 'github_get_repo'
    if _spike_wants_ais_feed(backlog, instructions):
        return 'read_ais_feed'
    if _spike_wants_rss(backlog, instructions):
        return 'read_rss_feed'
    if _spike_wants_market(backlog, instructions):
        return 'read_market_feed'
    return 'search_web' if _serve.TAVILY_API_KEY else True


def _spike_work_window_s(task):
    """Wall-clock window for one spike attempt, in seconds.

    The generic spike window is 300s. A transcript spike can block inside
    /api/youtube-transcript for up to 600s (Apify actor + Colab Whisper), so
    that path gets 900s. An explicit budgetMs always wins and is clamped to
    5..30 minutes so a malformed value cannot pin a task forever.
    """
    budget = (task or {}).get('budgetMs')
    try:
        budget_s = float(budget) / 1000.0 if budget else 0.0
    except (TypeError, ValueError):
        budget_s = 0.0
    if budget_s <= 0:
        instructions = (task or {}).get('instructions') or ''
        budget_s = 900.0 if 'youtube_transcript' in instructions.lower() else 300.0
    return max(300.0, min(1800.0, budget_s))
