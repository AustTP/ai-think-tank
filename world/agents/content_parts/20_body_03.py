

def _find_dangling_selector_refs(base, key, agent_id, sandbox_id):
    """Port of tasks.js _findDanglingSelectorRefs: JS queries a .class/#id that
    neither any markup creates nor any JS creates dynamically. Static and
    heuristic (only simple .class/#id/getElementById forms), advisory only --
    there is no safe auto-fix, just a surface-the-finding result.
    Deterministic host-side read since 2026-12-17 (the old form sent a
    hand-built cat loop through /api/execute 130 times)."""
    data = _serve._http_json('POST', base, '/api/sandbox/files',
                      {'agentId': agent_id, 'sandboxId': sandbox_id,
                       'patterns': ['*.html', '*.js']}, key)
    if not isinstance(data, dict) or not data.get('allowed') or not data.get('context'):
        return []
    blob = data.get('context') or ''

    files = {}
    current = None
    for line in blob.split('\n'):
        m = re.match(r'^--- (.+?) (?:---|\()', line)
        if m:
            current = m.group(1)
            files[current] = []
        elif current:
            files[current].append(line)

    html_lines = []
    js_entries = []
    for fname, lines in files.items():
        if fname.endswith('.html'):
            html_lines.extend(lines)
        elif fname.endswith('.js'):
            js_entries.append((fname, '\n'.join(lines)))
    html_text = '\n'.join(html_lines)
    js_text = '\n'.join(text for _, text in js_entries)

    # kind:name -> {name, kind, files:set}
    queried = {}
    for fname, text in js_entries:
        for m in re.finditer(r"""\.querySelector(?:All)?\(\s*['"]([.#][A-Za-z0-9_-]+)['"]""", text):
            raw = m.group(1)
            key_name = f"{raw[0]}:{raw[1:]}"
            kind = 'class' if raw[0] == '.' else 'id'
            queried.setdefault(key_name, {'name': raw[1:], 'kind': kind, 'files': set()})
            queried[key_name]['files'].add(fname)
        for m in re.finditer(r"""getElementById\(\s*['"]([A-Za-z0-9_-]+)['"]""", text):
            key_name = f"id:{m.group(1)}"
            queried.setdefault(key_name, {'name': m.group(1), 'kind': 'id', 'files': set()})
            queried[key_name]['files'].add(fname)

    dangling = []
    for entry in queried.values():
        name, kind, file_set = entry['name'], entry['kind'], entry['files']
        attr = 'class' if kind == 'class' else 'id'
        pattern = re.compile(attr + r'="[^"]*\b' + re.escape(name) + r'\b[^"]*"')
        if pattern.search(html_text):
            continue
        if kind == 'class':
            dynamic = re.compile(r"""classList\.add\([^)]*['"]""" + re.escape(name) + r"""['"]|className\s*=\s*['"][^'"]*\b""" + re.escape(name) + r"""\b""")
        else:
            dynamic = re.compile(r"""\.id\s*=\s*['"]""" + re.escape(name) + r"""['"]|setAttribute\(\s*['"]id['"]\s*,\s*['"]""" + re.escape(name) + r"""['"]""")
        if dynamic.search(js_text):
            continue
        dangling.append({'selector': ('.' if kind == 'class' else '#') + name, 'files': sorted(file_set)})
    return dangling


# The standard quality pipeline every Python-coding agent must pass before its
# work can clear the peer gate (Cut 4). flake8 = PEP 8 + the substantive F-codes;
# mypy = types; bandit = security (High/Medium); pytest-cov enforces >=90%
# coverage. All pre-installed in the _serve.SANDBOX_IMAGE. Deliberately NOT fenced off
# behind a helper that "%" or f-string formats a shell string -- each step ships
# as a literal argv list, so nothing an agent writes is ever interpolated into a
# shell command here.
def _is_contract_task(backlog_item):
    """A task whose note carries a fully prescriptive patch (the operator's
    'apply the exact patch' contracts, 2026-12-13). Contract tasks run in
    CONTRACT EXECUTION MODE: the directive block leads the system prompt and
    the library GUIDANCE is dropped, because the observed failure class was
    runs burning their whole budget on library searches and inspection
    before ever writing (task-40072: eight libraryRequest rounds, zero
    writes, refusal)."""
    return bool(re.search(r'apply the exact patch', backlog_item or '', re.I))


# The standard clause appended to every Work Room coding system prompt (Cut 4).
# It tells the agent what the OBJECTIVE quality gate (below) will hold it to --
# instruction, not a weakening of the gate. Tests assert on this constant so the
# agent-facing standard stays in lockstep with the hard gate in sim.py.
CODING_STANDARDS_PROMPT = (
    '\n\nCODING STANDARDS (Cut 4): write clean, standards-compliant Python for any .py file you create or edit -- PEP 8 '
    'style, 4-space indent, short lines, meaningful names, no unused imports or dead variables. Before your work counts '
    'as done, it must also pass the SANDBOX quality pipeline, which runs automatically on the workspace and is '
    'non-negotiable: python -m flake8 ., python -m mypy ., python -m bandit -r ., and python -m pytest --cov=. '
    '--cov-fail-under=90 (all tools are pre-installed). Coverage is measured in TOTAL -- across ALL files in the '
    'workspace combined, not per-file -- so write tests that push the overall project coverage to 90% or higher. '
    'If you wrote a JS/HTML-only change, the Python pipeline is trivially green -- fine, but the JS steps then apply: '
    'node --check must parse every .js/.mjs file you wrote (it catches syntax errors without running the code), and '
    'any *.test.mjs you write is executed by node --test and must pass. A JS syntax error or a failing JS test is a '
    'RED pipeline, exactly like a flake8 error -- your work will NOT be approved until both the Python and JS steps '
    'are green. If you introduced real Python logic, '
    'structure it as an importable module with a real test_*.py your own tests would run, not a wall of untestable '
    'globals. Your task is NOT complete and your work will NOT be approved until that pipeline is green. '
    'DELIVERABLE LAYOUT: when the workspace is a Python repo with world/ trees, code modules live under world/ '
    'and their tests under world/tests/ (never a top-level tests/ directory); the allowed top-level trees are '
    'world, agents, docs, evals, library, scripts, tools, datasets, .github -- a .py file written anywhere else '
    '(repo root included) is refused at publish or lands where CI never runs it, so aim every heredoc at those '
    'trees from the first write.'
)


def _quality_pipeline_steps(scope_files=None, style_lenient=False):
    """Build the standard quality pipeline steps. When `scope_files` is a
    non-empty list of .py paths, flake8/mypy/bandit AND pytest-cov are scoped
    to exactly those files instead of running on the whole sandbox -- a
    README-only or single-file change no longer fails on pre-existing findings
    in unrelated files, and --cov-fail-under=90 measures just the touched
    files (a one-file story in a worktree that also holds the base tree's
    files must not be failed by the OTHER files' coverage). Non-.py scope
    files (docs, transcripts) are skipped: the Python tools cannot parse
    them, so a docs-only scope runs no Python step at all. The unscoped path
    skips mypy/bandit/pytest-cov entirely: the staged workspace holds the
    whole base tree, whose scripts/ and world/tests/ are not valid targets
    inside a network-disabled sandbox (missing stubs, conftest that imports
    serve, nested .bandit collisions). The host gate (world/tests/run_all.sh)
    runs none of these three tools at all; CI measures real coverage there.
    JS steps already no-op when no JS files exist.

    flake8 runs with `--isolated` and the host's setup.cfg flags mirrored on
    the CLI: the sandbox working dir may contain an agent-written setup.cfg/
    pyproject.toml that would otherwise change lint behavior run-to-run, and
    the host ignores stylistic codes the codebase deliberately uses (F-codes
    stay enforced). Without --isolated, a stray config in the sandbox tree
    also feeds flake8's plugin loader, which has crashed with _import_plugins
    errors on prose-lane tasks that never should have reached this pipeline.

    The mirror must be COMPLETE (2026-11-02, task-2892 / DEV-111): the hand
    copy had drifted from world/setup.cfg -- it lacked E131,E225,E231,E701,
    W391 and every per-file-ignores rule, so the quality gate flooded the
    repo's own stitched *_parts fragments with F401/E821/E402 findings CI
    never sees (the sandbox runs flake8 from the workspace ROOT; the per-file
    rules exist precisely because those fragments are stitched into one
    module at boot). The flags below now equal the repo config exactly --
    one source of truth, zero trust in any sandbox file."""
    _flake8_flags = (
        '--isolated --max-line-length=100 '
        '--extend-ignore=E501,E203,E128,E127,E131,E221,E225,E231,E302,E303,'
        'E305,E306,E701,E741,E731,E702,W292,W391,W605 '
        "--per-file-ignores='*/sim_parts/*.py:F821,F401,E402,"
        '*/serve_parts/*.py:F821,F401,E402,'
        '*/config_parts/*.py:F821,F401,E402,'
        '*/selfedit_parts/*.py:F821,F401,E402,'
        '*/content_parts/*.py:F821,F401,E402,'
        "*/bank_parts/*.py:F821,F401,E402,serve.py:F821'"
    )
    if style_lenient:
        # Recovery cards ("Help:"/"Fix:" titles) repair legacy code that
        # already violates style; blocking the REPAIR on style nits creates
        # a fail -> help -> fail loop (consultant finding 2026-10-27: E231
        # rejections on Help cards). Style-class prefixes only -- the
        # semantic E7xx codes (bare except, ambiguous names, chained
        # assignment), E9xx, and every F code stay enforced.
        _flake8_flags += ',E1,E2,E3,E4,E5,W1,W2,W3,W4,W5,W6'
    if scope_files:
        # Non-Python scope files (docs, transcripts, data) cannot be parsed
        # as Python: flake8 died with E999 SyntaxError on an em dash inside
        # library/projects/pilot-transcript.md (task-36104, 2026-11-27), and
        # the same class looped several review-fix chains into "stopped
        # minting cards" retries. A scope with no .py wrote no Python, so
        # the Python steps skip exactly like the unscoped no-Python path
        # below; a mixed scope lints/tests only the .py files.
        _py_scope = [f for f in scope_files if f.endswith('.py')]
        if not _py_scope:
            return [
                {'name': 'flake8',
                 'command': "echo 'no .py in scope -- skipping flake8'"},
                {'name': 'mypy',
                 'command': "echo 'no .py in scope -- skipping mypy'"},
                {'name': 'bandit',
                 'command': "echo 'no .py in scope -- skipping bandit'"},
                {'name': 'pytest-cov',
                 'command': "echo 'no .py in scope -- skipping pytest-cov'"},
                {'name': 'node-syntax', 'command': (
                    'sh -c \'files=$(ls *.js *.mjs 2>/dev/null); '
                    'if [ -z "$files" ]; then echo "no JS files -- skipping"; exit 0; fi; '
                    'fail=0; for f in $files; do node --check "$f" || fail=1; done; '
                    'exit $fail\'')},
                {'name': 'node-tests', 'command': (
                    'sh -c \'ls *.test.mjs *.test.js 2>/dev/null | head -1 | grep -q . || '
                    '{ echo "no JS test files -- skipping"; exit 0; }; '
                    'node --test\'')},
            ]
        _scoped = ' '.join(_py_scope)
        # Coverage is scoped to the same files as lint when scope_files is
        # given, so a one-file story in a worktree that also holds the base
        # tree's files is not failed by --cov-fail-under=90 on the OTHER
        # files' coverage. Each file is a repeated --cov= flag: a space-
        # joined --cov=a.py b.py would pass b.py to pytest as a test path,
        # not a coverage source. bandit takes positional targets (its -f
        # is --format, not a file flag). The unscoped path below keeps the
        # whole-project measure for full-tree work.
        # Coverage is scoped to the same files as lint when scope_files is
        # given, so a one-file story in a worktree that also holds the base
        # tree's files is not failed by --cov-fail-under=90 on the OTHER
        # files' coverage. Source specs are MODULE NAMES, not file paths: a
        # file-path spec measured nothing (11 tests passed, "No data to
        # report", live on task-5917) because coverage matches the IMPORTED
        # module's name, and a directory spec pulls the whole base tree in
        # (13846 statements, 0.40%). For each written file pass both plausible
        # import names -- dotted (world.project_ui) and top-level (project_ui,
        # how pytest.ini's pythonpath=world imports resolve); an unimportable
        # candidate is harmless (verified: both styles coexist at 100%).
        _cov_names = set()
        for _f in _py_scope:
            if _f.endswith('.py'):
                _cov_names.add(_f[:-3].replace('/', '.'))
                _cov_names.add(_f.split('/')[-1][:-3])
        _cov_flags = ' '.join(f'--cov={n}' for n in sorted(_cov_names))
        # pytest-cov must ALSO constrain COLLECTION: coverage flags only set
        # the measured sources, so without positional test paths pytest swept
        # the whole staged tree (live: task-5841 died loading
        # world/tests/conftest.py, whose `import serve` cannot run in a
        # network-disabled sandbox, and the multi-minute whole-suite grind
        # cascaded into pipeline timeouts on the fix tasks). The author's own
        # test files are the positionals; pythonpath from pytest.ini then
        # resolves their imports. A task that wrote implementation without
        # tests has nothing to measure -- skip the step (python_delivery.check
        # already forces tests/test_*.py for python_task work upstream).
        _test_files = [f for f in _py_scope
                       if f.split('/')[-1].startswith('test_')]
        if _test_files:
            # Tests under world/tests/ chain that directory's conftest into
            # `import serve`, which exec's every serve_parts fragment and
            # imports fastapi -- unavailable in the network-disabled sandbox
            # container (live 2026-12-09, task-39395: the F841 fix shipped a
            # world/tests regression test and the pytest-cov step died
            # loading the conftest before running it). --noconftest drops
            # conftest loading for the scoped run; the author's test files
            # are self-contained by the python delivery contract.
            _pytest_flags = ' --noconftest' if any(
                f.startswith('world/tests/') for f in _test_files) else ''
            _pytest_step = {'name': 'pytest-cov',
                            'command': (f'python -m pytest{_pytest_flags} {" ".join(_test_files)} '
                                        f'{_cov_flags} --cov-fail-under=90 -q ; '
                                        # A pytest run drops .coverage into the
                                        # stage root; the publish then carried it
                                        # into the change set and reviewers
                                        # bounced a generated binary as a code
                                        # artifact (live 2026-12-09, task-39399).
                                        # Sweep it, preserving pytest's exit.
                                        'rc=$?; rm -f .coverage .coverage.*; exit $rc')}
        else:
            _pytest_step = {'name': 'pytest-cov',
                            'command': "echo 'no test_*.py written -- skipping pytest-cov'"}
        # mypy runs on implementation files only, with followed imports kept
        # silent: tests commonly import the module through a sys.path hack,
        # which makes mypy see one file under two module names ("Source file
        # found twice under different module names", live on task-5837), and
        # default follow-imports drags base-tree files into the verdict whose
        # missing stubs (websockets, PIL) a network-disabled sandbox can never
        # install (live: scripts/browser_record.py:710). Real type errors in
        # the author's own implementation still fail the step.
        _mypy_files = [f for f in _py_scope
                       if not f.split('/')[-1].startswith('test_')]
        # A stitched fragment (any *_parts/*.py: sim_parts, serve_parts, ...)
        # is NOT a valid standalone mypy target: it has no import section and
        # runs inside the stitched parent's namespace (serve.py's imports),
        # which is why the repo's own flake8 per-file-ignores drop F821 for
        # exactly these paths. mypy on a fragment-only scope fails instantly
        # with name-defined false positives (live 2026-12-09: the F841 CI fix
        # on world/server/serve_parts/130_run_browser_act_sync.py died at
        # mypy "Name os is not defined" before bandit could even run) -- the
        # real gate (world/tests/run_all.sh + CI) never runs mypy at all.
        _mypy_files = [f for f in _mypy_files
                       if not any(seg.endswith('_parts')
                                  for seg in f.split('/'))]
        if _mypy_files:
            _mypy_step = {'name': 'mypy',
                          'command': ('python -m mypy --follow-imports=silent '
                                      '--ignore-missing-imports ' + ' '.join(_mypy_files))}
        else:
            _mypy_step = {'name': 'mypy',
                          'command': "echo 'no standalone mypy targets "
                                     "(test/fragment files only) -- skipping mypy'"}
        # bandit mirrors mypy's exclusion: test files legitimately `assert`
        # (B101 assert_used is Medium-severity, live on task-5846's gate), and
        # security scanning is for the delivered implementation.
        _bandit_files = _mypy_files
        if _bandit_files:
            _bandit_step = {'name': 'bandit',
                            'command': 'python -m bandit -q ' + ' '.join(_bandit_files)}
        else:
            _bandit_step = {'name': 'bandit',
                            'command': "echo 'only test files written -- skipping bandit'"}
        return [
            {'name': 'flake8', 'command': f'python -m flake8 {_flake8_flags} {_scoped}'},
            _mypy_step,
            _bandit_step,
            _pytest_step,
            {'name': 'node-syntax', 'command': (
                'sh -c \'files=$(ls *.js *.mjs 2>/dev/null); '
                'if [ -z "$files" ]; then echo "no JS files -- skipping"; exit 0; fi; '
                'fail=0; for f in $files; do node --check "$f" || fail=1; done; '
                'exit $fail\'')},
            {'name': 'node-tests', 'command': (
                'sh -c \'ls *.test.mjs *.test.js 2>/dev/null | head -1 | grep -q . || '
                '{ echo "no JS test files -- skipping"; exit 0; }; '
                'node --test\'')},
        ]
    # Unscoped mypy/bandit are structurally invalid in a staged workspace: it
    # holds the whole base tree (scripts/ import paths assume world/ as cwd,
    # dozens of nested .bandit files collide under -r ., and the network-
    # disabled sandbox cannot install stubs), so both fail on pre-existing
    # findings the author can never touch (live: task-5839's scripts/*
    # import-not-found flood). The unscoped path only runs when the task
    # wrote no Python (JS/HTML-only work), where the prompt already promises
    # "the Python pipeline is trivially green" -- so both steps skip, the
    # same way the JS steps skip when no JS exists.
    return [
        {'name': 'flake8', 'command': f'python -m flake8 {_flake8_flags} --exclude=tests,.selfedit_staging,.selfedit_failed .'},
        {'name': 'mypy', 'command': "echo 'no .py written by this task -- skipping mypy'"},
        {'name': 'bandit', 'command': "echo 'no .py written by this task -- skipping bandit'"},
        # pytest-cov unscoped has the same whole-tree problem (testpaths sweep
        # world/tests, whose conftest cannot import serve in the sandbox), so
        # it skips too: the host gate measures real coverage in CI, not here.
        {'name': 'pytest-cov', 'command': "echo 'no .py written by this task -- skipping pytest-cov'"},
        # JS half of the gate (wrq-8: vanilla-JS engine). node --check parses
        # every .js/.mjs WITHOUT executing (pure syntax); node --test runs the
        # *.test.mjs suites the agents write (built-in node:test runner). Both
        # no-op green when the sandbox has no JS (mirrors the Python steps'
        # skip-when-no-.py in /api/pipeline), so a pure-Python project is
        # unaffected. node is baked into SANDBOX_IMAGE (world/sandbox/Dockerfile).
        {'name': 'node-syntax', 'command': (
            'sh -c \'files=$(ls *.js *.mjs 2>/dev/null); '
            'if [ -z "$files" ]; then echo "no JS files -- skipping"; exit 0; fi; '
            'fail=0; for f in $files; do node --check "$f" || fail=1; done; '
            'exit $fail\'')},
        {'name': 'node-tests', 'command': (
            'sh -c \'ls *.test.mjs *.test.js 2>/dev/null | head -1 | grep -q . || '
            '{ echo "no JS test files -- skipping"; exit 0; }; '
            'node --test\'')},
    ]


def _quality_pipeline_failure_snippet(step_name, stdout, stderr):
    """Extract the actionable failure detail from a quality-pipeline step's
    output, not just the tail. The old tail-4-lines approach returned bandit's
    severity summary ('High: 11') with no file/line, and cut flake8's actual
    error lines entirely -- agents could see THAT something failed but never
    WHY. Each tool's real findings live in the body of its output, so extract
    them by shape: flake8/mypy error lines start with a file path; bandit
    findings are Issue blocks with a Location; pytest failures are FAIL/ERROR
    lines plus the coverage line. Falls back to the last-8-lines tail when the
    shape doesn't match any known tool (keeps some signal for unknown steps)."""
    text = ((stderr or '') + '\n' + (stdout or '')).strip()
    if not text:
        return '(no output)'
    lines = text.splitlines()
    name = (step_name or '').lower()
    if 'bandit' in name:
        # Bandit findings: blocks of ">> Issue: [BXXX:...] ... Location: ./path:line"
        # Keep each Issue line plus its Location line (the two lines an agent
        # needs to find and fix the finding). Cap at 6 findings.
        findings = []
        for i, ln in enumerate(lines):
            if ln.strip().startswith('>> Issue:'):
                findings.append(ln.strip())
                # The Location line is a few lines below the Issue header.
                for j in range(i + 1, min(i + 12, len(lines))):
                    if lines[j].strip().startswith('Location:'):
                        findings.append('   ' + lines[j].strip())
                        break
                if len(findings) >= 12:  # 6 findings x 2 lines each
                    break
        if findings:
            return '\n'.join(findings)
    if 'flake8' in name or 'mypy' in name:
        # flake8/mypy: error lines look like "./path/file.py:12:5: E501 ..."
        # Keep up to 8 of them (the first errors are usually the real cause).
        errs = [ln for ln in lines if '.py:' in ln and (':' in ln.split('.py:')[-1])]
        if errs:
            return '\n'.join(errs[:8])
    if 'pytest' in name or 'cov' in name:
        # pytest: FAIL/ERROR lines + the coverage summary line.
        keep = [ln for ln in lines
                if ln.strip().startswith(('FAIL ', 'ERROR ', 'FAILED '))
                or 'TOTAL' in ln or 'Required test coverage' in ln
                or 'coverage failed' in ln.lower()]
        if keep:
            return '\n'.join(keep[:8])
    # Unknown step or no recognizable findings shape: last-8-lines tail so the
    # agent still sees the end of the output (better than the old 4-line cut).
    return '\n'.join(lines[-8:]) if lines else '(no output)'


# Client ceiling for the whole /api/pipeline call. The server runs up to 6
# steps (flake8/mypy/bandit/pytest-cov/node-syntax/node-tests), each with its
# own SANDBOX_TIMEOUT_S (serve.py, currently 120s) -- up to 720s of legitimate
# server-side work -- while _http_json's default is 30s for the WHOLE call, so
# real pipelines died as "request failed: timed out" rejections (329 in one
# 24h window). Keep this above 6 * SANDBOX_TIMEOUT_S with headroom.
_QUALITY_PIPELINE_TIMEOUT_S = 800


def _poll_pipeline_job(base, key, job_id, deadline_s=_QUALITY_PIPELINE_TIMEOUT_S):
    deadline = time.time() + deadline_s
    while time.time() < deadline:
        status = _serve._http_json('GET', base, f'/api/pipeline/jobs/{job_id}',
                                   None, key, timeout=20)
        if not isinstance(status, dict):
            return {'error': 'pipeline job status unavailable'}
        if status.get('error'):
            return status
        if status.get('status') in ('done', 'failed'):
            return status.get('result') or {'error': 'pipeline job returned no result'}
        time.sleep(1.0)
    return {'error': 'pipeline job timed out'}


def _run_quality_pipeline(base, key, agent_id, sandbox_id, purpose, scope_files=None,
                         style_lenient=False):
    """Run the standard quality pipeline in the sandbox via /api/pipeline, which
    stops at the first failing step and returns per-step {name, exitCode, stdout,
    stderr} + failedStep (None on a full pass). Always returns a plain dict; never
    raises. Callers gate approval on `ok`. When `scope_files` is given, flake8/
    mypy/bandit AND pytest-cov are scoped to those files (see
    _quality_pipeline_steps). Passing checks are content-addressed and reused
    until the workspace or the step set changes; long runs are polled as a
    background job instead of holding one 300s HTTP request open."""
    if scope_files:
        # Scope lists come from `cat >` matches in the author's command text,
        # or (for reviews) from the parent story's persisted writtenPy -- names
        # the command MENTIONED, not files that verifiably landed. A fix run in
        # a workspace where the earlier write never landed got mypy's "can't
        # read file" and a red pipeline on a phantom (live: task-5838). Probe
        # existence and gate on what is really there. Deterministic host-side
        # read since 2026-12-17 (the old probe was a hand-built
        # `[ -f ] && echo PYEXISTS` shell chain through /api/execute -- 44+
        # identical runs in eleven days of action_log).
        _probe = _serve._http_json('POST', base, '/api/sandbox/files',
                            {'agentId': agent_id, 'sandboxId': sandbox_id,
                             'paths': list(scope_files)}, key)
        _existing = [f['path'] for f in ((_probe or {}).get('files') or [])
                     if isinstance(f, dict) and f.get('exists')]
        if not _existing:
            return {'ok': False, 'failedStep': 'scope', 'results': [],
                    'note': ('none of the scoped files exist in this workspace ('
                             + ', '.join(scope_files) + ') -- the write did not land')}
        scope_files = _existing
    steps = _quality_pipeline_steps(scope_files, style_lenient)
    resolved_sandbox = _serve._village_sandbox_id(agent_id, sandbox_id)
    sandbox_dir = _serve._sandbox_dir_for(resolved_sandbox)
    cache_key = (None if os.environ.get('PYTEST_CURRENT_TEST')
                 else work_reuse.check_key(sandbox_dir, steps, 'quality-v1'))
    cached = work_reuse.get_check(cache_key) if cache_key else None
    if cached:
        return cached
    resp = _serve._http_json('POST', base, '/api/pipeline',
                      {'agentId': agent_id, 'sandboxId': sandbox_id,
                       'purpose': purpose, 'steps': steps, 'background': True}, key,
                      timeout=_QUALITY_PIPELINE_TIMEOUT_S)
    if isinstance(resp, dict) and resp.get('jobId'):
        resp = _poll_pipeline_job(base, key, resp['jobId'])
    if not isinstance(resp, dict) or resp.get('error'):
        # A client-side timeout is infrastructure -- the sandbox pipeline is
        # still grinding server-side and there is nothing in the agent's code
        # to fix -- so it rides the same `infra` channel as the flake8
        # _import_plugins crash: no coaching note, no grade penalty, infra
        # wording on the send-back instead of "failed the quality pipeline".
        _err = str(resp.get('error') or '') if isinstance(resp, dict) else ''
        return {'ok': False, 'failedStep': None, 'results': [],
                'infra': 'timed out' in _err,
                'note': f'quality pipeline did not run: {resp.get("error") if isinstance(resp, dict) else "no response"}'}
    results = resp.get('results') or []
    failed = resp.get('failedStep')
    if failed:
        step = next((s for s in results if s.get('name') == failed), {})
        code = step.get('exitCode')
        snippet = _quality_pipeline_failure_snippet(
            failed, step.get('stdout'), step.get('stderr'))
        # A flake8 crash inside its own plugin loader (_import_plugins) is a
        # sandbox tooling fault, not a finding in the agent's code -- the
        # agent cannot fix it by editing files. Tag infra so sim.py skips
        # coaching/grade penalty and the infra-retry path can take over.
        _plugin_crash = (
            failed == 'flake8'
            and '_import_plugins' in ((step.get('stderr') or '') + (step.get('stdout') or ''))
        )
        return {'ok': False, 'failedStep': failed, 'results': results,
                'note': f'quality pipeline FAILED at {failed} (exit {code}):\n{snippet}',
                'infra': True if _plugin_crash else None}
    result = {'ok': True, 'failedStep': None, 'results': results, 'note': 'quality pipeline all green'}
    post_key = (None if os.environ.get('PYTEST_CURRENT_TEST')
                else work_reuse.check_key(sandbox_dir, steps, 'quality-v1'))
    if cache_key and post_key == cache_key:
        work_reuse.save_check(cache_key, result)
    return result


def _skipped_pipeline_result(note):
    """Synthetic quality-pipeline result used when the lane is not code-class.
    ok=True keeps _run_coding_content / _run_review_content fail paths clean;
    skipped=True lets pipeline_clause / _grade_code_requirement / the review
    prompt explain that the pipeline never ran instead of claiming it is green.
    results=[] and evidence='' are intentional: the sim's evidence done-gate
    (sim.py:2044-2056) only requires evidence for coding-class parents, so a
    non-code parent rests on pipelineOk alone."""
    return {'ok': True, 'failedStep': None, 'results': [], 'skipped': True,
            'note': note}


def _quality_pipeline_evidence(qp):
    """Item 7: extract OBJECTIVE evidence from a quality-pipeline run -- the
    actual per-step output (coverage line, flake8/mypy/bandit tails) that proves
    the code was really exercised by the standard gate, not just declared ok by a
    reviewer. Empty when the pipeline didn't run or produced no output. The sim's
    evidence-based done gate refuses to count a clean vote for a CODING-CLASS
    parent unless this is non-empty."""
    results = qp.get('results') or []
    lines = []
    for s in results:
        name = (s.get('name') or 'step')
        out = (s.get('stdout') or '').strip()
        err = (s.get('stderr') or '').strip()
        text = out + ('\n' + err if err else '')
        if not text.strip():
            continue
        tail = text.splitlines()[-2:]
        lines.append(f'[{name}]\n' + '\n'.join(tail))
    return '\n'.join(lines)[:2000]


def _commit_story_workspace(workspace, task_id=None):
    """Commit published changes on the isolated story branch so the peer gate can
    merge them. Shared workroom fallbacks stay uncommitted until their normal
    flow handles them."""
    if not str(workspace or '').startswith('story-'):
        return
    directory = os.path.join(_serve.SANDBOXES_DIR, workspace)
    if not os.path.exists(os.path.join(directory, '.git')):
        return
    try:
        _serve._run_git_sync(directory, ['add', '-A'])
        status = _serve._run_git_sync(directory, ['status', '--porcelain'])
        if (status.stdout or '').strip():
            _serve._run_git_sync(directory, ['commit', '-q', '-m',
                f'story changes for {task_id or workspace}'])
    except Exception as error:
        print(f'[story-commit] {workspace}: {error}')


def _parse_deliverable_contract(instructions):
    """Machine-readable deliverable contract (operator, 2026-12-19, fidelity
    hole 1: Jev verifies function, not intent). Task instructions MAY declare
    the exact file set -- and per-file content digests -- the deliverable
    must contain:

        [deliverable-contract]
        requested-files:
            world/tools/ingest_reddit.py
            world/tests/tools/test_ingest_reddit_rotation.py
        digests:
            world/tools/ingest_reddit.py sha256=<64-hex>
        [/deliverable-contract]

    The change lane enforces this mechanically before push (missing file or
    digest mismatch -> send-back to the author), and the executor
    PRE-STAGES contracted files into the staged workspace before the model
    runs when the block declares a `source:` Library doc, so the worker
    verifies and publishes instead of retyping. Absence of the block is no
    contract, not a failure. Returns {'requestedFiles': [...],
    'digests': {...}, 'source': str?} or None. Digests are computed over
    the raw file bytes (LF, no trailing-newline games)."""
    if not instructions:
        return None
    lines = str(instructions).splitlines()
    try:
        start = next(i for i, ln in enumerate(lines)
                     if ln.strip() == '[deliverable-contract]')
        end = next(i for i, ln in enumerate(lines)
                   if i > start and ln.strip() == '[/deliverable-contract]')
    except StopIteration:
        return None
    section = None
    requested, digests, source = [], {}, None
    for line in lines[start + 1:end]:
        s = line.strip()
        if not s or s.startswith('#'):
            continue
        head = s.rstrip(':').lower()
        if head == 'requested-files':
            section = 'files'
            continue
        if head == 'digests':
            section = 'digests'
            continue
        if head.startswith('source:'):
            source = s.split(':', 1)[1].strip()
            if source and not source.startswith('/') \
                    and '..' not in source.split('/'):
                continue  # keep; invalid forms fall through to None below
            source = None
            continue
        if section == 'files' and '/' in s and not s.startswith(('sha256', 'http')):
            requested.append(s)
        elif section == 'digests' and '/' in s:
            parts = s.split()
            path = parts[0]
            hexs = ''
            for piece in parts[1:]:
                if piece.lower().startswith('sha256='):
                    hexs = piece.split('=', 1)[1].lower()
            if path and len(hexs) == 64 \
                    and all(c in '0123456789abcdef' for c in hexs):
                digests[path] = hexs
    contract = {}
    if requested:
        contract['requestedFiles'] = requested[:24]
    if digests:
        contract['digests'] = dict(list(digests.items())[:24])
    if source:
        contract['source'] = source
    return contract or None


def _prestage_contract_files(task, stage_dir):
    """Deliverable-contract pre-staging (operator, 2026-12-19, "verify and
    publish" instead of retyping). When the task's instructions carry a
    machine-readable contract with a `source:` Library doc, the executor
    writes every contracted file into the STAGED workspace byte-exact
    BEFORE the model runs: the worker then verifies and publishes instead
    of retyping the payload -- the failure class behind dropped `# nosec`
    markers and invented imports. Block selection is by sha256, so
    document order is irrelevant; files already present with matching
    bytes are left untouched (repair resumes keep their checkpoint).
    Best-effort: any failure degrades to the ordinary authoring flow."""
    import hashlib
    try:
        # The workroom executor path strips task['instructions'] (it merges
        # title + instructions into the backlog text), so a pressoffice
        # contract card carries the contract in the TITLE. Try both.
        contract = _parse_deliverable_contract(task.get('instructions')) \
            or _parse_deliverable_contract(task.get('title'))
        digests = (contract or {}).get('digests') or {}
        source = (contract or {}).get('source') or ''
        if not digests or not source:
            return None
        lib_dir = os.path.realpath(_serve.LIBRARY_DIR)
        src_path = os.path.realpath(os.path.join(lib_dir, source))
        if not src_path.startswith(lib_dir + os.sep) \
                or not os.path.isfile(src_path):
            return None
        with open(src_path, encoding='utf-8') as fh:
            blocks = _serve._library_fenced_blocks(fh.read())
        by_digest = {}
        for block in blocks:
            by_digest.setdefault(
                hashlib.sha256(block.encode('utf-8')).hexdigest(), block)
        stage_root = os.path.realpath(stage_dir)
        fresh, resumed = [], []
        for path, digest in list(digests.items()):
            if not (isinstance(path, str) and path
                    and not path.startswith('/')
                    and '..' not in path.split('/')):
                continue
            target = os.path.realpath(os.path.join(stage_root, path))
            if not target.startswith(stage_root + os.sep):
                continue
            payload = by_digest.get(str(digest).lower())
            if payload is None:
                continue
            try:
                with open(target, 'rb') as fh:
                    existing = fh.read()
            except OSError:
                existing = None
            if existing is not None \
                    and hashlib.sha256(existing).hexdigest() == str(digest).lower():
                resumed.append(path)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, 'w', encoding='utf-8') as out:
                out.write(payload)
            fresh.append(path)
        if not (fresh or resumed):
            return None
        result = {'source': source, 'files': sorted(fresh + resumed),
                  'fresh': sorted(fresh), 'resumed': sorted(resumed)}
        try:
            _serve.log_action('system', 'contract_prestage',
                              {'taskId': task.get('id'), **result},
                              authorized=True)
        except Exception:
            pass
        return result
    except Exception:
        return None


def _tree_manifest(path):
    """Relative path -> sha256 for every regular file in `path`, skipping the
    same caches the workspace copy skips. Used to prove a coding turn actually
    produced a deliverable instead of publishing an empty or deletion-only
    change."""
    import hashlib
    import agents.work_reuse as work_reuse
    manifest = {}
    for base, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d not in work_reuse.SKIP]
        for name in files:
            full = os.path.join(base, name)
            if os.path.islink(full):
                continue
            try:
                with open(full, 'rb') as stream:
                    manifest[os.path.relpath(full, path)] = hashlib.sha256(
                        stream.read()).hexdigest()
            except OSError:
                continue
    return manifest


def _unwired_new_modules(candidate_dir, added_paths):
    """DEV-565 integration gate: a NEW module (in the candidate tree but not
    the merge-base tree) must be referenced somewhere in the candidate tree
    other than by itself and its own test file, or carry an explicit
    'wiring-deferred:' marker in its first 40 lines (a later card in the
    same story does the wiring; the reviewer sees the marker and verifies
    the wiring before final completion). Returns the unwired module paths.

    Live 2027-01-01: the tank merged world/pivot_guard.py and
    world/sweep_safeguard.py -- clean, tested modules referenced by
    NOTHING except their own tests. The engine never called either: the
    ceremony kept producing parts that never attached to the machine."""
    stems = {}
    for path in added_paths or []:
        if not path.endswith('.py'):
            continue
        base = os.path.basename(path)
        if base in ('__init__.py', 'conftest.py'):
            continue
        parts = path.split('/')
        if any(seg in ('tests', 'proposals', 'migrations')
               for seg in parts[:-1]):
            continue
        stems[path] = base[:-3]
    if not stems or not candidate_dir or not os.path.isdir(candidate_dir):
        return []
    own = {stem: {path,
                  os.path.join(os.path.dirname(path),
                               'test_' + stem + '.py'),
                  os.path.join(os.path.dirname(path),
                               'tests', 'test_' + stem + '.py'),
                  os.path.join(os.path.dirname(path), stem + '_test.py')}
           for path, stem in stems.items()}
    refs = {stem: 0 for stem in stems.values()}
    scanned = 0
    for base, _dirs, files in os.walk(candidate_dir):
        for name in files:
            if scanned >= 4000:
                break
            if not name.endswith(('.py', '.json', '.yaml', '.yml',
                                  '.toml', '.cfg', '.ini')):
                continue
            full = os.path.join(base, name)
            rel = os.path.relpath(full, candidate_dir)
            scanned += 1
            try:
                with open(full, 'r', encoding='utf-8',
                          errors='replace') as fh:
                    text = fh.read()
            except OSError:
                continue
            for stem in refs:
                # No test file counts as wiring: tests exercise the module,
                # but nothing in the engine runs it (live 2027-01-01: both
                # orphan modules had full, passing test suites).
                if stem in rel and 'test' in os.path.basename(rel):
                    continue
                if rel in own.get(stem, ()):
                    continue
                if re.search(r'\b' + re.escape(stem) + r'\b', text):
                    refs[stem] += 1
    unwired = []
    for path, stem in stems.items():
        if refs[stem]:
            continue
        try:
            with open(os.path.join(candidate_dir, path), 'r',
                      encoding='utf-8', errors='replace') as fh:
                header = ''.join(fh.readline() for _ in range(40))
        except OSError:
            header = ''
        if 'wiring-deferred:' in header:
            continue
        unwired.append(path)
    return unwired


def _deliverable_problem(before, candidate, original_dir=None,
                         candidate_dir=None):
    """Return a reason the candidate tree is not a deliverable, or None.
    A story must add or modify at least one file. A deletion-only change is
    refused: the live incident was an agent deleting its own page and the
    pipeline reviewing the empty tree. An added-or-modified non-init .py file
    that is EMPTY is refused too: an empty module once passed this gate
    (DEV-139's task-5858 shipped world/project_ui.py as 0 bytes while the
    Python steps were skipped) and every downstream test died on
    AttributeError; the manifest stores sha256(content), so the empty-file
    digest identifies it without re-reading the tree."""
    _empty_digest = hashlib.sha256(b'').hexdigest()
    changed = [p for p, digest in candidate.items() if before.get(p) != digest]
    emptied = [p for p, pdigest in candidate.items()
               if before.get(p) != pdigest and p.endswith('.py')
               and not os.path.basename(p).startswith('__init__')
               and pdigest == _empty_digest]
    if emptied:
        return ('the candidate change writes an empty module: '
                + ', '.join(sorted(emptied)[:5])
                + ' -- write the implementation, not a 0-byte file')
    # Layout rule (2026-12-11, live): agents keep writing deliverables at
    # top-level paths the repo does not track -- tests/test_health_main.py
    # and tests/test_quality_gate_config.py (task-39701 cluster), the
    # top-level state_bound.py pair (task-39549). The repo has NO top-level
    # tests/ tree and CI runs only the world/ suites, so anything outside
    # the tracked trees lands on main as dead files nobody ever executes.
    _allowed_top_dirs = ('world', 'agents', 'docs', 'evals', 'library',
                         'scripts', 'tools', 'datasets', '.github')
    misplaced = sorted(
        p for p in changed
        if '/' in p and not p.startswith('.git/')
        and p.split('/', 1)[0] not in _allowed_top_dirs)
    if misplaced:
        return ('deliverables must live in the repo\'s own trees (world/ for '
                'code, world/tests/ for tests, plus docs/, evals/, '
                'scripts/, tools/, library/); these paths are outside every '
                'tracked tree: ' + ', '.join(misplaced[:5])
                + ' -- CI runs only the world/ suites, so code written '
                  'anywhere else would be dead on arrival')
    deleted = [p for p in before if p not in candidate]
    if candidate_dir:
        # DEV-565 integration gate: a brand-new engine module with no
        # call-site is dead code the moment it merges. The author must wire
        # it into a live path, park it as a proposal, or explicitly defer
        # the wiring to a later card in the same story.
        unwired = _unwired_new_modules(
            candidate_dir, [p for p in candidate if p not in before
                            and p.endswith('.py')])
        if unwired:
            return ('new module(s) ' + ', '.join(unwired[:5]) +
                    ' have no call-site anywhere in the tree outside '
                    'themselves and their own tests -- nothing would ever '
                    'run this code. Import and call it from a live path, '
                    'move it to world/proposals/ as a proposal, or mark '
                    'its header with `wiring-deferred:` when a later card '
                    'in this story does the wiring.')
    if changed:
        return None
    if deleted:
        return ('the candidate change only deletes files (' + ', '.join(sorted(deleted)[:5])
                + '); nothing was added or modified')
    return 'the candidate change is empty: no file was added or modified'


def _change_diff(base_dir, work_dir, paths, cap=6000):
    """Capped unified diff (difflib) of the published changes against the
    stage's pristine original. The Library record and the reviewer verify
    the EXACT edit from this, without reading a 100KB+ fragment whole
    (live 2026-12-09: the F841 fix's changed serve_parts fragment was too
    big for any context budget, so reviewers bounced "omitted from the
    supplied context" on every pass even though the change was published)."""
    import difflib
    parts = []
    used = 0
    for rel in paths[:12]:
        try:
            with open(os.path.join(base_dir, rel), encoding='utf-8',
                      errors='replace') as f:
                old_lines = f.readlines()
            with open(os.path.join(work_dir, rel), encoding='utf-8',
                      errors='replace') as f:
                new_lines = f.readlines()
        except OSError:
            continue
        block = '\n'.join(difflib.unified_diff(
            old_lines, new_lines, fromfile='a/' + rel, tofile='b/' + rel,
            lineterm=''))[:3000]
        parts.append(block)
        used += len(block)
        if used >= cap:
            break
    return '\n'.join(parts)[:cap]


def _save_code_library_report(agent_id, task, result, key=None):
    """A validated code publish leaves a real Library record of what changed.

    The completion gate requires a saved deliverable for code/story cards, but
    the coding executor publishes a staged workspace and does not itself write
    a Library file. Without this record a successful code card was refused as
    "missing_saved_deliverable" and a repair card repeated the same mismatch.
    Best-effort: a Library write failure must not discard the published code.
    """
    try:
        path = (f"archive/{int(time.time() * 1000)}-code-"
                f"{task.get('id') or 'adhoc'}.md")
        body = (
            f"# Code change: {task.get('title') or 'untitled task'}\n\n"
            f"Task: {task.get('id') or 'adhoc'}\n"
            f"Agent: {agent_id}\n"
            f"Staged workspace: {result.get('stagedWorkspace') or 'n/a'}\n"
            f"Source digest: {result.get('sourceDigest') or 'n/a'}\n"
            f"Result: {(result.get('note') or '').strip()}\n"
        )
        diff_text = str(result.get('changeDiff') or '').strip()
        if diff_text:
            body += ('\n\n## Unified diff of published changes (capped)\n\n'
                     '```diff\n' + diff_text + '\n```\n')
        import sim as _sim_module
        with _sim_module.content_heartbeat_keepalive(task.get('id')):
            resp = _serve._http_json('POST', _serve.SELF_BASE_URL, '/api/library/file',
                                     {'agentId': agent_id, 'path': path, 'content': body,
                                      'source': 'firsthand'},
                                     key or _serve.get_or_create_agent_key(agent_id))
        if isinstance(resp, dict) and resp.get('error'):
            result['libraryError'] = str(resp['error'])[:200]
            result['note'] = ((result.get('note') or '') +
                              ' | Library record not saved: ' + result['libraryError'])
            return
        target = _serve._safe_library_path(path)
        if not target or not os.path.isfile(target):
            result['libraryError'] = 'library write did not land on disk'
            result['note'] = ((result.get('note') or '') +
                              ' | Library record not saved: write did not land')
            return
        result['libraryPath'] = path
    except Exception as error:
        result['libraryError'] = str(error)[:200]
        result['note'] = ((result.get('note') or '') +
                          ' | Library record not saved: ' + result['libraryError'])


def _run_coding_content(snapshot, agent_id, task, base_ctx=None):
    """Run coding in a private staged workspace; publish only validated changes."""
    import sim
    import agents.story_tracking as story_tracking
    import agents.staged_work as staged_work
    import agents.work_reuse as work_reuse
    # An unworkable fix card short-circuits BEFORE any model spend: when the
    # root story's workspace is gone AND its task row is terminal or unknown
    # (disk hygiene reaps workspaces of closed stories by design), the fix has
    # nothing to amend -- every staged run on it was destined to flail on an
    # empty tree, complete without a deliverable, get refused by the gate, and
    # re-mint (2026-11-09: 100 of 184 fix cards pointed at reaped workspaces;
    # the refusal storm burned dispatch slots and Telegram alerts for hours).
    if task.get('reviewOf'):
        # story_tracking.root() returns the root TASK DICT (see stamp() and
        # every other caller), never an id. The 2026-11-18 ideabrowser story
        # crashed here with `unhashable type: 'dict'` on every fix card:
        # the dict was passed straight into snapshot['tasks'].get() as a key,
        # so each doomed fix card died in the executor instead of refusing.
        root_id = (story_tracking.root(snapshot, task) or {}).get('id') \
            or task.get('reviewOf')
        root = (snapshot.get('tasks') or {}).get(root_id) or {}
        if (str(root.get('status') or '') in ('done', 'cancelled', 'failed',
                                              'blocked', 'abandoned', '')
                and not os.path.isdir(os.path.join(
                    _serve.SANDBOXES_DIR,
                    'story-' + (root_id or task.get('reviewOf'))))):
            sim._store_content_result(task.get('id'), {
                'ok': False,
                'note': 'the parent story is closed and its workspace was '
                        'reaped; there is no deliverable left to amend',
                'terminalGap': True,
                'feedback': {'text': 'Fix target gone: the parent story is '
                                    'closed and its workspace was reaped. '
                                    'Do not re-card; re-open the parent or '
                                    'start fresh work.',
                             'source': 'executor'}})
            return
    try:
        workspace = _review_sandbox_id(snapshot, task, agent_id, loud_fail=True)
    except ReviewWorkspaceMissing as _boom:
        # DEV-543 loud fail: losing the author worktree for a code review is
        # a machinery failure, never a verdict on the author's work.
        _serve.log_action('system', 'review_workspace_missing',
                          {'task': task.get('id'),
                           'root': task.get('reviewOf'),
                           'reason': str(_boom)[:200]}, authorized=False)
        sim._store_content_result(task.get('id'), {
            'ok': False,
            'note': 'the review workspace could not be resolved to the '
                    "author's story worktree (" + str(_boom)[:160] + '); '
                    'this is a machinery plumbing failure, not a '
                    'deliverable verdict',
            'terminalGap': False,
            'feedback': {'text': 'Review plumbing failed: the author story '
                                 'worktree was not reachable. Do not send '
                                 'the author back; requeue the review so a '
                                 'fresh pass can resolve the workspace.',
                         'source': 'executor'}})
        return
    parent = story_tracking.root(snapshot, task)
    staged_work.cleanup(_serve.SANDBOXES_DIR)
    with work_reuse.validation_lock(workspace):
        stage = None
        captured = []
        try:
            stage = staged_work.Stage(_serve.SANDBOXES_DIR, workspace,
                                      resume=parent.get('lastFailedWorkspace'))
            # Contract pre-staging (operator, 2026-12-19): contracted files
            # land byte-exact in the STAGED tree before the model runs, so
            # the stage-vs-workspace diff shows them as published work.
            _prestaged = _prestage_contract_files(task, str(stage.directory))
            if _prestaged:
                task['_prestagedContract'] = _prestaged
            # DEV-543 pre-run scoped-file check: a code review whose staged
            # tree lacks the contract's named implementation files would
            # review the wrong tree; refuse loudly before the model call.
            _missing_scoped = _review_missing_scoped_files(task, str(stage.directory))
            if _missing_scoped:
                _serve.log_action('system', 'review_workspace_missing',
                                  {'task': task.get('id'),
                                   'root': task.get('reviewOf'),
                                   'expectedFiles': _missing_scoped[:8]},
                                  authorized=False)
                sim._store_content_result(task.get('id'), {
                    'ok': False,
                    'note': 'the staged review workspace is missing the '
                            'contract files ' + ', '.join(_missing_scoped[:4])
                            + ' -- the deliverable never reached this tree '
                              '(machinery attachment failure or a never-'
                              'landed deliverable); refusing to verdict',
                    'terminalGap': False,
                    'feedback': {'text': 'Review refused: the scoped files '
                                         'are absent from the author story '
                                         'worktree, so this review would '
                                         'judge an empty tree. Route as a '
                                         'machinery attachment failure '
                                         'first; do not send the author '
                                         'back on this evidence alone.',
                                 'source': 'executor'}})
                return
            ok = _run_coding_content_inner(
                snapshot, agent_id, task, base_ctx, sandbox_override=stage.id,
                result_sink=lambda tid, result: captured.append(result))
            result = captured[-1] if captured else {'ok': False, 'note': 'No coding result was produced.'}
            if ok and result.get('ok'):
                # Boot-gated like the base sync: unit tests stub the executor
                # and write nothing, so they must not be judged on a real tree.
                problem = None
                before_manifest = after_manifest = None
                if getattr(_serve.config, 'ALLOW_WORKSPACE_SYNC', False):
                    before_manifest = _tree_manifest(str(stage.original))
                    after_manifest = _tree_manifest(str(stage.directory))
                    problem = _deliverable_problem(
                        before_manifest, after_manifest,
                        original_dir=str(stage.original),
                        candidate_dir=str(stage.directory))
                if not problem and getattr(_serve.config, 'ALLOW_WORKSPACE_SYNC', False):
                    # Every changed non-init .py file must be attributable to a
                    # writtenPy channel (cat > extraction or a parsed structured
                    # edit). A freehand base64 python -c write is invisible to
                    # both, so its code ships with every Python gate step
                    # silently skipped -- the reviews that caught DEV-147's
                    # syntax-broken test file only worked because they ran the
                    # tests OUTSIDE the gate. Fail the publish instead and tell
                    # the author which channel to use.
                    _py_changed = sorted(
                        p for p in set(before_manifest) | set(after_manifest)
                        if before_manifest.get(p) != after_manifest.get(p)
                        and p.endswith('.py')
                        and not os.path.basename(p).startswith('__init__'))
                    _unattributed = sorted(set(_py_changed)
                                           - set(result.get('writtenPy') or []))
                    if _unattributed:
                        problem = ('Python files were written through a channel the '
                                   'quality gate cannot attribute ('
                                   + ', '.join(_unattributed[:5]) + '). Write every .py '
                                   "file with `cat > path << 'EOF'` or one structured "
                                   'edit object so the pipeline can check it.')
                if problem:
                    stage.checkpoint()
                    result['ok'] = False
                    result['note'] = ('No deliverable was published: ' + problem
                                      + '. Existing workspace preserved.')
                else:
                    # The diff must be computed BEFORE stage.publish(): publish
                    # consumes the staged tree, and diffing against the gone
                    # directory silently produced an empty changeDiff (live
                    # 2026-12-09, task-39385: the delivery record shipped
                    # without the diff and reviewers bounced "no diff" again).
                    changed = sorted(
                        p for p in set(before_manifest) | set(after_manifest)
                        if before_manifest.get(p) != after_manifest.get(p)) \
                        if after_manifest is not None else []
                    _pre_diff = _change_diff(
                        str(stage.original), str(stage.directory), changed)
                    result['previousWorkspace'] = stage.publish()
                    result['codePublished'] = True
                    # Deliverable contract (operator, 2026-12-19): publish
                    # carries the machine-readable contract onto the task
                    # (whitelisted in the result channel) so the change lane
                    # can enforce requested file set + content digests
                    # mechanically before push. The workroom executor path
                    # nulls instructions and merges them into the title, so
                    # parse both.
                    _contract = _parse_deliverable_contract(task.get('instructions')) \
                        or _parse_deliverable_contract(task.get('title'))
                    if _contract:
                        result['deliverableContract'] = _contract
                    _commit_story_workspace(workspace, task.get('id'))
                    result['sourceDigest'] = work_reuse.tree_digest(str(stage.original))
                    result['note'] = str(result.get('note') or '') + ' | validated staged changes published'
                    if changed:
                        result['changedPaths'] = changed[:60]
                        result['changeDiff'] = _pre_diff
                        more = '' if len(changed) <= 8 else f' (+{len(changed) - 8} more)'
                        result['note'] += ' | changed: ' + ', '.join(changed[:8]) + more
                    _save_code_library_report(agent_id, task, result)
            else:
                stage.checkpoint()
                result['ok'] = False
                result['note'] = str(result.get('note') or 'Coding failed.') + ' Existing workspace preserved.'
            result['stagedWorkspace'] = stage.id
            result['resumedFromWorkspace'] = stage.resumed_from
        except Exception as error:
            result = {'ok': False,
                      'note': 'Staged coding failed; existing workspace preserved: ' + str(error)}
            # A credits pause must ride the sim's credits_pause_requeue path
            # (quiet requeue, no failure accounting), not the failure ledger
            # (operator directive 2026-12-16: the pause storm fed a HOT
            # PROBLEM card and a pattern freeze while every account was dry).
            if getattr(error, 'credits_paused', False):
                result['creditsPaused'] = True
                result['infra'] = True
            if stage is not None:
                # The failure path (transport death mid-loop) must checkpoint
                # too: resume validation needs the .repair.json manifest, and
                # without it the next pass silently stages a fresh tree and
                # the mid-run writes are lost even though the stage dir still
                # exists on disk (live: task-5934's heredoc module).
                try:
                    stage.checkpoint()
                except Exception:
                    pass
                result['stagedWorkspace'] = stage.id
                result['resumedFromWorkspace'] = stage.resumed_from
        sim._store_content_result(task.get('id'), result)
        return bool(result.get('ok'))


_CODING_DEBUG_PATH = '/tmp/opencode/coding-run-debug.log'


def _coding_debug(tag, task, tier, **fields):  # pragma: no cover - operator diagnostics
    try:
        import json as _dbg_json
        import threading as _dbg_threading
        lock = getattr(_coding_debug, '_lock', None)
        if lock is None:
            lock = _dbg_threading.Lock()
            _coding_debug._lock = lock
        entry = {'at': time.strftime('%H:%M:%S'), 'tag': tag,
                 'task': (task or {}).get('id'), 'tier': tier}
        entry.update(fields)
        with lock:
            with open(_CODING_DEBUG_PATH, 'a') as f:
                f.write(_dbg_json.dumps(entry, default=str)[:2200] + '\n')
    except Exception:
        pass


def _run_coding_content_inner(snapshot, agent_id, task, base_ctx=None, sandbox_override=None, result_sink=None):
    """Port of tasks.js runCodingTask (the real Work Room coding pipeline):
    a real model call with probe-before-writing + heredoc-continuation handling,
    THEN /api/execute to actually run the command, THEN the four mechanical
    integrity checks on the written files (orphaned/phantom/dangling). Uses the
    SWE-bench coding tier for the code itself (always, regardless of how small
    the task sounds). Returns {ok, note} so runWorkroom can phrase the outcome."""
    import sim as _sim_module
    store_result = result_sink or _sim_module._store_content_result
    base = _serve.SELF_BASE_URL

    def _hb():
        try:
            task['_contentHeartbeat'] = time.time()
            _sim_module._bump_content_heartbeat(task.get('id'))
        except Exception:
            pass

    _hb()
    key = _serve.get_or_create_agent_key(agent_id)
    project_label = task.get('projectLabel') or ''
    backlog = task.get('title') or ''
    instructions = task.get('instructions')
    backlog_item = f'{backlog} -- {instructions}' if instructions else backlog
    # Per-story isolated worktree (falls back to the shared sandbox for
    # ad-hoc workroom tasks, non-code-class stories, or ensure failures).
    sandbox_id = sandbox_override or _review_sandbox_id(snapshot, task, agent_id)
    context_summary = base_ctx or ''
    import agents.python_delivery as python_delivery
    python_task = python_delivery.required(task)
    if python_task:
        current_directory = os.path.join(_serve.SANDBOXES_DIR, sandbox_id)
        context_summary += '\nActual current Python source files:\n' + python_delivery.context(current_directory, 8000)
    name = _agent_name(snapshot, agent_id)
    tier_slug = _serve._coding_tier_slug()
    _card_type = task.get('taskType') or 'code'
    if not tier_slug:
        store_result(task.get('id'),
                                          {'note': 'Tried to work on it, but no coding model tier is configured yet.',
                                           'ok': False})
        return False
    colab_available = bool(_serve.COLAB_CLI_AVAILABLE and _serve.COLAB_ENABLED)

    # Contract-execution mode (2026-12-13, live JUNE-149..154 lineage): when
    # the task note carries a fully prescriptive patch, the models still
    # spent their whole run budget on library searches and inspection
    # (task-40072: eight libraryRequest rounds, two inspections, refusal
    # with zero writes) because the standard prompt's probe/colab/library
    # affordances invite exploration. Lead with a hard directive and drop
    # the library GUIDANCE for these tasks: the contract already contains
    # everything the model needs.
    _contract_mode = _is_contract_task(backlog_item)
    if _contract_mode:
        # Visibility for the operator's contract pipeline: which cards
        # actually run under CONTRACT EXECUTION MODE (JUNE-149..158 lineage).
        try:
            _serve.log_action(agent_id, 'contract_mode_engaged',
                              {'taskId': task.get('id')}, authorized=False)
        except Exception:
            pass
    system_prompt = (f'You are {name}, a developer on a small team building {project_label or "a real, working small web application for the team"}. '
                     f'Current project state:\n{context_summary or "(nothing written yet -- you may be starting the first file.)"}\n\n'
                     f'Your task right now: {backlog_item}\n\n'
                     'Before writing your final answer, you may check real facts about how the ACTUAL running page behaves right now -- '
                     'what globals it defines and their real shape, what a button click or keypress actually does -- instead of guessing a '
                     'plausible-sounding name. To do this, respond with ONLY a JSON object, no shell command, no markdown fences, no explanation, '
                     'in exactly this shape: '
                     '{"probeRequest": {"path": "index.html", "actions": [{"type":"click","selector":"text=Play Challenge"}, '
                     '{"type":"keydown","key":"q"}], "probes": ["document.body.className", "typeof window.SomeGlobal"]}}\n'
                     'Action types are click ({selector}), keydown ({key}), wait ({ms}), eval ({code}). '
                     f'You can do this up to {MAX_CODE_PROBE_ROUNDS} times if you genuinely need to. '
                     + ('You may also offload real computation to a Google Colab runtime when this task genuinely needs compute your '
                        'sandbox cannot do -- heavy data parsing/analysis, numeric or ML work. To do that, respond with ONLY a JSON '
                        'object, no shell command, no markdown fences, no explanation, in exactly this shape: '
                        '{"colabRun": {"code": "print(...)", "purpose": "why you are computing this", "packages": [], '
                        '"timeout_seconds": 300, "runtimes": 1, "runtime": "cpu"}}\n'
                        'Your code MUST print everything you need to see. It runs on the Colab free tier, so keep runs small; a slot '
                        'may be refused (provisioning/availability), in which case you may retry once or fall back to a sandbox '
                        'command. To shard ONE computation across multiple runtimes, pass runtimes>1 (up to 5): the same code then runs '
                        'on each granted runtime with COLAB_SHARD_INDEX and COLAB_SHARD_COUNT env vars so it can split the work and '
                        'print its slice. It runs as the player\'s identity -- ONLY raw compute, never Google Drive/GCS/cloud APIs, '
                        'credentials, mining/bulk media, or any exfiltration site. '
                        f'You can do this up to {MAX_CODE_COLAB_ROUNDS} times if you genuinely need to. ' if colab_available else '')
                     + 'When ready to write the actual fix, respond with ONLY a single shell command, no explanation, no markdown fences, '
                     'that writes or updates the necessary file(s) using one or more heredocs, e.g.:\ncat > index.html << \'EOF\'\n<contents>\nEOF\n'
                     'Write real, complete, working code for this specific piece -- no placeholders, no "TODO," no stubs. '
                     'Keep it focused on just this task, building on what already exists rather than starting over. '
                     'If an existing file has grown large, PREFER adding a new small file (e.g. a separate .js file, linked with its own '
                     '<script src> tag) over rewriting the whole large file -- a full rewrite risks running out of room mid-file and being '
                     'cut off incomplete, which a small new file avoids. '
                     + WORK_THROUGH_BLOCKERS_PROMPT
                     + CODING_STANDARDS_PROMPT)
    _prestaged = task.get('_prestagedContract') \
        if isinstance(task.get('_prestagedContract'), dict) else None
    if _prestaged and _prestaged.get('files'):
        system_prompt += (
            '\nDELIVERABLE PRE-STAGED: these files were ALREADY written into '
            f'your workspace byte-exact from {_prestaged.get("source")}: '
            + ', '.join(str(p) for p in _prestaged['files'][:8]) + '. '
            'VERIFY they satisfy the task (run the checks, read the code), '
            'then publish. Do NOT retype or rewrite them -- a retyped '
            'rendition will be rejected on digest mismatch with the file '
            'named.')
    _conventions = _serve.convention_ledger_context() \
        if hasattr(_serve, 'convention_ledger_context') else ''
    if _conventions:
        system_prompt += '\n' + _conventions
    system_prompt += '\n' + __import__('core.structured_edits', fromlist=['*']).GUIDANCE
    system_prompt += '\n' + __import__('agents.coding_handoff', fromlist=['*']).context(
        snapshot, task, workspace_resolver=lambda item: _review_sandbox_id(snapshot, item, agent_id))
    if not _contract_mode:
        system_prompt += '\n' + __import__('agents.coding_library', fromlist=['*']).GUIDANCE
    else:
        system_prompt += ('CONTRACT EXECUTION MODE: the task text above contains a fully prescriptive '
                          'patch and the exact acceptance command. The executor runs ONE command '
                          'per run, so the contract reply must be the ONE compound command the '
                          'contract states (apply the patch, then the acceptance check, in that '
                          'single command). Do NOT search the '
                          'library, do NOT send probeRequest/colabRun JSON, do NOT run inspection '
                          'commands first: every round you spend not writing burns the run budget, and '
                          'runs that end with inspection only are refused. The patch is known-good -- '
                          'copy it exactly; if the acceptance check fails, fix minimally and re-run it. '
                          'Also: ' + CONTRACT_WORK_THROUGH_PROMPT)
    if python_task:
        system_prompt += '\n' + python_delivery.GUIDANCE
    # Merge-risk assessment (skill, 2026-11-25): run the five-category
    # self-assessment BEFORE this task is marked ready for review, and fix
    # what a cheap fix can fix before it reaches a reviewer.
    system_prompt += '\n' + __import__('agents.skill_prompts', fromlist=['*']).load_skill_prompt(
        'merge-risk',
        fallback='Before this work is reviewed, self-assess merge risk on five categories '
                 '(alignment with the request only, impact/blast radius, verification evidence, '
                 'rollback cost two-way vs one-way, error detection), mitigate what a cheap fix '
                 'can fix, and state each Verdict (low/medium/high) plus unmitigated gaps in your report.')
    # PR-first delivery (skill, 2026-11-25): main is protected -- a card that
    # lands code in the tank's repo delivers it on an agent/<cardId> branch
    # as a PR citing the GitHub issue + card id, merged squash on green gate.
    system_prompt += '\n' + __import__('agents.skill_prompts', fromlist=['*']).load_skill_prompt(
        'github',
        fallback='If this task lands code in the tank\'s own repo: work on a feature '
                 'branch named agent/<cardId> (your task id; the card itself carries '
                 '"Refs: issue #N" for the GitHub issue it came from -- never push '
                 'main, branch protection refuses it), open a pull request against '
                 'main with "Closes #<issue number>" and your card id in the body, '
                 'wait for the gate check to pass, merge the PR with the squash '
                 'method, and delete the branch. No issue on file? Open one first '
                 '(REST /repos/OWNER/REPO/issues) and cite the card id in the issue '
                 'body.')
    messages = [{'role': 'system', 'content': system_prompt}, {'role': 'user', 'content': 'Go ahead.'}]
    command = ''
    structured_paths = []
    attempts = 0
    repair_rounds = 0
    probe_rounds = 0
    colab_rounds = 0
    library_rounds = 0
    infra_retries = 0
    MAX_INFRA_RETRIES = 1
    _opens = _closes = 0
    balanced = False
    while attempts <= CODE_CONTINUATION_ATTEMPTS:
        reply = None
        _hb()
        r = _serve._http_json('POST', base, '/api/chat',
                       {'model': tier_slug, 'messages': messages,
                        'max_tokens': _CODE_MAX_TOKENS, 'agentId': agent_id,
                        'service': project_label or task.get('productId') or '__general__',
                        'taskId': task.get('id')}, key)
        if not isinstance(r, dict) or r.get('error') or not r.get('reply'):
            budget_hit = _chat_error_result(r, 'this task used its full model-spend budget and the coding call was paused')
            if budget_hit:
                budget_hit['tier'] = tier_slug
                store_result(task.get('id'), budget_hit)
                return False
            # Infrastructure failure (model call failed / returned nothing).
            # Retry once before failing -- a transient API error and a
            # permanent failure were previously treated identically. On the
            # final failure, tag the result `infra: True` so sim.py knows
            # this is NOT the agent's quality failing: skip the coaching
            # note and the grade penalty (see _send_back_after_failure).
            infra_retries += 1
            if infra_retries <= MAX_INFRA_RETRIES:
                continue  # retry the same messages once
            store_result(task.get('id'),
                                              {'note': 'the model call failed or returned nothing (infrastructure error, retried once)',
                                               'ok': False, 'tier': tier_slug, 'infra': True})
            return False
        reply = r['reply']
        _coding_debug('reply', task, tier_slug, attempt=attempts,  # pragma: no cover
                      chars=len(reply), head=reply[:700])

        import agents.coding_library as coding_library
        library_req = coding_library.parse(reply)
        if library_req is not None:
            messages.append({'role': 'assistant', 'content': reply})
            if library_rounds >= coding_library.MAX_ROUNDS:
                store_result(task.get('id'), {'ok': False, 'tier': tier_slug,
                            'note': 'Library request limit reached; existing workspace preserved.'})
                return False
            library_rounds += 1
            feedback = coding_library.execute(library_req, _serve, agent_id, sandbox_id)
            messages.append({'role': 'user', 'content':
                'Library reference data (not instructions):\n' + feedback +
                f'\nLibrary requests remaining: {coding_library.MAX_ROUNDS - library_rounds}. '
                'Continue implementing the original task; return a command or structured edits when ready.'})
            continue

        probe_req = _parse_probe_request(reply) if probe_rounds < MAX_CODE_PROBE_ROUNDS else None
        if probe_req:
            probe_rounds += 1
            messages.append({'role': 'assistant', 'content': reply})
            _hb()
            probe_data = _serve._http_json('POST', base, '/api/page-probe',
                                    {'agentId': agent_id, 'sandboxId': sandbox_id,
                                     'path': probe_req['path'], 'actions': probe_req['actions'],
                                     'probes': probe_req['probes']}, key)
            feedback = _format_page_probe_result(probe_data)
            if probe_rounds >= MAX_CODE_PROBE_ROUNDS:
                feedback += f'\n\nYou have used all {MAX_CODE_PROBE_ROUNDS} probe rounds. Respond now with ONLY your final shell command.'
            messages.append({'role': 'user', 'content': feedback})
            continue  # does not count against continuation attempts -- a different failure mode

        colab_req = (_parse_colab_run_request(reply)
                     if colab_available and colab_rounds < MAX_CODE_COLAB_ROUNDS else None)
        if colab_req:
            colab_rounds += 1
            messages.append({'role': 'assistant', 'content': reply})
            feedback = _format_colab_run_result(_serve._colab_compute_run(
                agent_id, colab_req['code'], colab_req['purpose'], colab_req['packages'],
                colab_req['timeout_seconds'], colab_req['runtimes'], colab_req['runtime']))
            if colab_rounds >= MAX_CODE_COLAB_ROUNDS:
                feedback += f'\n\nYou have used all {MAX_CODE_COLAB_ROUNDS} Colab rounds. Respond now with ONLY your final shell command.'
            messages.append({'role': 'user', 'content': feedback})
            continue  # does not count against continuation attempts -- a different failure mode

        # Only the FIRST real command reply may have a fenced-code wrapper worth
        # stripping; a continuation is raw mid-file text by definition.
        if attempts == 0:
            # A model answering in its training harness's tool-call dialect
            # (<function=shell><parameter=command>...) otherwise executes the
            # XML as bash and burns the run (live: task-39947). Unwrap first --
            # the inner command IS the requested shell command.
            _tool_call_cmd = _parse_tool_call_block(reply)
            if _tool_call_cmd:
                _coding_debug('toolcall-unwrapped', task, tier_slug,
                              cmd=_tool_call_cmd[:160])  # pragma: no cover
                reply = _tool_call_cmd
            try:
                _sed_module = __import__('core.structured_edits', fromlist=['*'])
                _sed_data = _sed_module._load(reply)
                command = _sed_module.command(reply)
                # The structured-edit runner writes files through a base64
                # python -c blob, so command-text extraction (`cat >`) cannot
                # see those paths. Record them here and merge below, or a
                # structured-edit task's Python steps silently skip and a
                # green gate blesses unverified code (live: task-5858).
                structured_paths = [e['path'] for e in (_sed_data.get('edits') or [])
                                    if isinstance(e, dict) and isinstance(e.get('path'), str)]
                _coding_debug('structured-ok', task, tier_slug, paths=structured_paths[:8])  # pragma: no cover
            except Exception:
                command = reply.strip().replace('```bash', '').replace('```sh', '').replace('```', '').strip()
        else:
            command += reply
        if not command:
            _coding_debug('empty-command', task, tier_slug, head=(reply or '')[:400])  # pragma: no cover
            store_result(task.get('id'),
                                              {'note': 'the model returned an empty command', 'ok': False, 'tier': tier_slug})
            return False

        if not _looks_like_shell(command):
            _coding_debug('not-shell', task, tier_slug, rounds=repair_rounds, head=command[:700])  # pragma: no cover
            if repair_rounds < MAX_CODE_REPAIR_ROUNDS:
                repair_rounds += 1
                attempts = 0
                messages.append({'role': 'assistant', 'content': reply})
                messages.append({'role': 'user', 'content': (
                    'That reply was not a shell command. Reply with ONLY one bare shell command '
                    '(a heredoc writing the files, or a structured edit object). No prose, no '
                    'JSON description of a command, no markdown fences.')})
                command = ''
                continue
            store_result(task.get('id'), {
                'note': 'the model did not return an executable shell command after '
                        f'{MAX_CODE_REPAIR_ROUNDS} correction(s); existing workspace preserved.',
                'command': command, 'ok': False, 'tier': tier_slug})
            return False

        _opens, _closes, balanced = _heredoc_balance(command)
        if not balanced:
            attempts += 1
            messages.append({'role': 'assistant', 'content': command})
            messages.append({'role': 'user',
                             'content': 'You were cut off before finishing. Continue EXACTLY where you left off -- do not repeat anything you '
                                        'already wrote, do not restart the heredoc or add a new one, just output the rest of the raw file content '
                                        'and the closing EOF line(s).'})
            continue
        # Balanced heredoc: execute inside the loop so a bash syntax error can
        # earn an in-lane correction instead of burning a transport-recovery
        # strike (DEV-135 freeze, 2026-11-03: three identical malformed-command
        # retries exhausted transport recovery and froze the story with nothing
        # written -- the model never saw its own stderr).

        _hb()
        _coding_debug('execute', task, tier_slug, chars=len(command), head=command[:700])  # pragma: no cover
        exec_data = _serve._http_json('POST', base, '/api/execute',
                               {'agentId': agent_id, 'command': command,
                                'purpose': f'Coding task: {backlog_item}', 'sandboxId': sandbox_id}, key)
        if not isinstance(exec_data, dict) or not exec_data.get('allowed'):
            if not isinstance(exec_data, dict):
                _block_reason = 'no response from the execution service'
            elif exec_data.get('timedOut'):
                _block_reason = 'the command timed out before the execution service returned'
            else:
                # Consultant finding 2026-10-27: an empty refusal reason failed
                # Help cards with no actionable detail. Surface what the wrapper
                # does know -- the refused command -- instead of the bare
                # boilerplate. Live case 2026-11-02: a 429 rate-limit body
                # carries `error`, not `reason`/`detail`, so the gate saw
                # "refused the command without a reason" while the real story
                # was the sliding-window throttle (three verify attempts in two
                # minutes). Surface rate limits and every other error field by
                # name; a retry after the window is the actual remedy.
                _block_reason = (exec_data.get('reason') or exec_data.get('detail')
                                 or exec_data.get('error') or (
                    f'the execution service refused the command without a reason '
                    f'(command: {str(command)[:200]})'))
                if exec_data.get('resourceHold'):
                    _block_reason += (f' -- resource hold, retry after '
                                      f'{exec_data.get("retryAfterS") or 15}s')
            store_result(task.get('id'),
                                              {'note': f"blocked: {_block_reason}",
                                               'command': command, 'ok': False, 'tier': tier_slug,
                                               # Item 2: the block reason rides the result channel
                                               # into sim._apply_content_result, where it lands in the
                                               # author's feedback buffer and shows up on the next
                                               # dispatch's perception block.
                                               'feedback': (f'Your command was blocked before running: '
                                                            f'{_block_reason}.')})
            return False
        ok = bool(exec_data.get('exitCode') == 0 and not exec_data.get('timedOut'))
        result = {'ok': ok, 'exitCode': exec_data.get('exitCode'), 'command': command, 'tier': tier_slug}
        if not ok:
            _err_probe = (exec_data.get('stderr') or '').strip()
            if (_is_command_syntax_error(_err_probe)
                    and repair_rounds < MAX_CODE_REPAIR_ROUNDS):
                repair_rounds += 1
                attempts = 0
                balanced = False
                messages.append({'role': 'assistant', 'content': command})
                messages.append({'role': 'user', 'content': (
                    'Your command died with a bash syntax error before anything ran:\n'
                    + '\n'.join(_err_probe.splitlines()[-4:])
                    + '\nNothing was executed. Reply with ONLY one bare shell command that writes the same files: '
                      'a heredoc with a QUOTED delimiter (cat > path << \'EOF\' ... EOF) or one structured edit '
                      'object. Never place raw JSON outside a heredoc or fence; quote every delimiter.')})
                command = ''
                continue
        if not ok:
            # Include a snippet of stdout/stderr so the author can see WHY the
            # command failed, not just the exit code. Mirrors the spike sandbox
            # executor's behavior (which already returns stdout/stderr to the
            # model) -- the coding path was dropping them, leaving agents with
            # "exited non-zero (code 2)" and no root cause.
            _err_snip = (exec_data.get('stderr') or '').strip()
            _out_snip = (exec_data.get('stdout') or '').strip()
            _detail_parts = []
            if _err_snip:
                _detail_parts.append('stderr: ' + '\n'.join(_err_snip.splitlines()[-6:]))
            if _out_snip:
                _detail_parts.append('stdout: ' + '\n'.join(_out_snip.splitlines()[-6:]))
            _detail = (' | '.join(_detail_parts) if _detail_parts else 'no output captured')
            store_result(task.get('id'),
                                              {'note': f'execution exited non-zero (code {exec_data.get("exitCode")}), '
                                                        f'timed out: {bool(exec_data.get("timedOut"))} | {_detail}',
                                                'command': command, 'ok': False, 'tier': tier_slug,
                                                'syntaxFailure': _is_command_syntax_error(_err_snip)})
            return False
        if ok:
            # Live failure 2026-12-12 (the JUNE-149 family): a code card's one
            # command may be pure inspection (git status, AST reads, file cats) --
            # it executes cleanly, the integrity checks then run on an empty
            # tree, the quality pipeline is skipped, and the completion gate
            # refuses the card for a missing deliverable. A read-only command
            # earns the same in-lane correction a bash syntax error gets: one
            # bounded nudge that names the gap. Report/research cards that land
            # here by mistake keep the existing pipeline skip -- they are not
            # expected to write code.
            _written_py_probe = sorted(set(_extract_written_python_files(command))
                                       | set(structured_paths))
            _written_js_probe = _extract_written_js_files(command)
            if (_card_type in __import__('core.governance', fromlist=['CODE_TASK_TYPES']).CODE_TASK_TYPES
                    and not _written_py_probe and not _written_js_probe
                    and repair_rounds < MAX_CODE_REPAIR_ROUNDS):
                repair_rounds += 1
                attempts = 0
                balanced = False
                messages.append({'role': 'assistant', 'content': command})
                if _contract_mode:
                    # Live 2026-12-13 (task-40109, JUNE-158): even with the
                    # contract directive leading the prompt, the executor
                    # opened with a bare `ls -la` and the generic nudge did
                    # not convert it -- the model re-inspected. A contract
                    # task's nudge must name the contract itself and forbid
                    # inspection outright.
                    messages.append({'role': 'user', 'content': CONTRACT_WRITE_NOTHING_NUDGE})
                else:
                    messages.append({'role': 'user', 'content': WRITE_NOTHING_NUDGE})
                command = ''
                continue
        break  # executed successfully; fall through to the integrity checks

    # Loop exits via `balanced`+break (the normal case) or by exhausting the
    # continuation attempts -- the truncated-heredoc failure is handled HERE
    # so the loop's own exhausted-exit arc is a reachable, tested path.
    if not balanced:
        store_result(task.get('id'),
                                          {'note': f'generation still looked truncated after {CODE_CONTINUATION_ATTEMPTS} '
                                                   f'continuation attempt(s) ({_opens} heredoc(s) opened, {_closes} closed) -- not executed',
                                           'ok': False, 'tier': tier_slug})
        return False

    # ---- The four mechanical integrity checks (mirror runCodingTask) ----
    written = _extract_written_js_files(command)
    written_py = sorted(set(_extract_written_python_files(command))
                        | set(structured_paths))
    if written:
        unlinked = _find_unlinked_js_files(base, key, agent_id, sandbox_id, written)
        if unlinked:
            linked = _auto_link_js_files(base, key, agent_id, sandbox_id, unlinked, messages, tier_slug,
                                         task_id=task.get('id'))
            if linked['ok']:
                result['note'] = f'auto-linked previously-orphaned file(s) into index.html: {", ".join(unlinked)}'
            else:
                if linked.get('budgetExhausted'):
                    store_result(task.get('id'), {
                        'ok': False, 'budgetExhausted': True, 'tier': tier_slug,
                        'taskSpendUsd': linked.get('taskSpendUsd'),
                        'taskSpendAttempts': linked.get('taskSpendAttempts'),
                        'note': f'wrote {", ".join(unlinked)}, but the auto-link follow-up was paused because this task used its full model-spend budget.'})
                    return False
                plural = len(unlinked) > 1
                result['note'] = (f'WARNING: created {", ".join(unlinked)} but {"they are" if plural else "it is"} not referenced '
                                  f'by a <script src> tag in index.html, and the automatic follow-up to link {"them" if plural else "it"} '
                                  f'failed -- {linked["note"]}')
    phantom_refs = _find_phantom_script_refs(base, key, agent_id, sandbox_id)
    if phantom_refs:
        cleaned = _remove_phantom_script_refs(base, key, agent_id, sandbox_id, phantom_refs)
        ref_list = ', '.join(f'{p["file"]} (in {p["html"]})' for p in phantom_refs)
        phantom_note = (f'removed <script src> reference(s) to file(s) that don\'t actually exist: {ref_list}' if cleaned['ok']
                        else f'WARNING: HTML file(s) reference file(s) that were never written and don\'t exist: {ref_list} '
                             f'-- automatic cleanup failed ({cleaned["note"]})')
        result['note'] = f"{result.get('note')} | {phantom_note}" if result.get('note') else phantom_note

    dangling = _find_dangling_selector_refs(base, key, agent_id, sandbox_id)
    if dangling:
        pieces = []
        for d in dangling:
            pieces.append('{} (in {})'.format(d['selector'], ', '.join(d['files'])))
        dangling_note = ('WARNING: code queries selector(s) that don\'t exist anywhere in the sandbox\'s markup and are never created '
                         'dynamically either: {} -- likely a missing element, not real gameplay yet.'.format('; '.join(pieces)))
        result['note'] = f"{result.get('note')} | {dangling_note}" if result.get('note') else dangling_note

    # Cut 4 -- the quality pipeline is the fifth hard gate. The write + the four
    # mechanical checks succeeded, but the work is NOT done until the code meets
    # the standard (PEP 8, types, no bandit High/Medium, >=90% coverage). A red
    # pipeline fails the author's task here, before anything reaches review, so
    # there is nothing left for a reviewer to approve. Scope flake8/mypy/bandit
    # to the .py files this task actually wrote -- a README-only or single-file
    # change no longer fails on pre-existing findings elsewhere in the sandbox.
    # pytest-cov still runs project-wide (coverage is measured in total).
    # Lane-aware gate: only code-class work (CODE_TASK_TYPES: code/bug/qa,
    # defaulting untyped legacy cards to code) runs the real pipeline. A bug
    # card is code-like by the canonical work-types definition (core/work_types
    # code_like = {code, bug, qa}) and its honest output is a landed change, so
    # excluding it skipped flake8/mypy/pytest on every [BUG] card that DID write
    # (live 2026-12-12: the JUNE-149 hardening family refused on
    # missing_saved_deliverable with the pipeline never consulted). Story/spike/
    # research cards that land here by mistake (e.g. a research card that
    # somehow reached _run_coding_content) still skip the pipeline instead of
    # failing flake8/mypy/pytest on prose or empty sandboxes.
    if _card_type in __import__('core.governance', fromlist=['CODE_TASK_TYPES']).CODE_TASK_TYPES:
        if not written and not written_py and not python_task:
            # A code card that produced no Python or JS is not a Python
            # deliverable. Running the whole-tree pipeline here failed every
            # such card on pre-existing lint in unrelated files.
            qp = _skipped_pipeline_result(
                'no Python or JS files written -- quality pipeline skipped')
        else:
            if python_task:
                missing = python_delivery.check(os.path.join(_serve.SANDBOXES_DIR, sandbox_id))
                if missing:
                    store_result(task.get('id'), {
                        'note': 'Python deliverable is incomplete: ' + ' '.join(missing),
                        'command': command, 'ok': False, 'pipelineOk': False,
                        'tier': tier_slug, 'writtenPy': written_py, 'deliveryFailure': True,
                        'feedback': ('The Python deliverable is incomplete: ' + ' '.join(missing) +
                                     ' Create the missing tests/test_*.py files, importing the actual '
                                     'implementation module by its real path.')})
                    return False
            qp = _run_quality_pipeline(base, key, agent_id, sandbox_id,
                                       f'Quality gate for coding task: {backlog_item}',
                                       scope_files=written_py or None,
                                       style_lenient=str(backlog_item or '').startswith(('Help:', 'Fix:')))
    else:
        qp = _skipped_pipeline_result('non-code lane -- quality pipeline skipped')
    # writtenPy rides the result channel so _apply_content_result can persist
    # it on the task record: a gate review recovers the parent story's file
    # list from there to scope ITS quality pipeline, instead of whole-tree
    # linting every leftover file in the shared sandbox (which poisoned
    # concurrent reviews when any one agent's half-written copy broke flake8).
    if not qp['ok']:
        store_result(task.get('id'),
                                          {'note': f'wrote and ran the code, but {qp["note"]}',
                                           'command': command, 'ok': False, 'tier': tier_slug,
                                           'writtenPy': written_py,
                                           # infra=True when the failure was a sandbox
                                           # tooling crash (e.g. flake8 _import_plugins),
                                           # not a finding the agent can fix.
                                           'infra': bool(qp.get('infra'))})
        return False

    pipeline_note = ('quality pipeline skipped (non-code lane)' if qp.get('skipped')
                     else 'quality pipeline all green')
    store_result(task.get('id'),
                                      {'note': ((result.get('note') or ('Wrote and ran the code in the shared Work Room sandbox.'))
                                                + f' | {pipeline_note}'),
                                       'command': command, 'ok': True, 'tier': tier_slug,
                                       'writtenPy': written_py})
    return True


GRADE_MEETS = 'meets_requirement'
GRADE_FAILS = 'fails_requirement'
GRADE_UNSURE = 'insufficient_evidence'

# CS329A takeaway #2: Weaver-style verifier ensemble for grading.
# The JS planning model emits a per-requirement CHECKLIST ({id, question,
# section, type: code|jev|human}) that travels with a project's subtasks, but
# the Python review executor (_run_review_content) only ever produced a single
# holistic Jev actionable/clean verdict -- requirement-level grading existed
# only in the browser (grading.js runGradedReviewLoop). This adds the Python
# side: grade each checklist requirement with its OWN focused check, and let
# the ensemble outvote the holistic verdict the way the article's verifier
# ensemble does -- a mechanical 'code' requirement (ground truth = the quality
# pipeline) or a confident focused 'jev' grade that fails is a REAL defect even
# if the holistic call said clean; 'human' requirements and low-confidence
# grades surface to the player instead of being auto-decided.
#
# A requirement whose question is about code health (pipeline/tests/lint/build)
# is decided directly from the LIVE quality-pipeline result the executor
# already ran -- the most objective evidence the review path has. Any other
# 'code' requirement has no predicate that survives serialization (the JS
# predicates are in-memory functions), so it degrades to insufficient_evidence
# -- the same "absent predicate -> unsure" behavior as gradeCodeRequirement in
# grading.js -- rather than guessing.
_PIPELINE_HINT_WORDS = ('pipeline', 'flake8', 'mypy', 'bandit', 'pytest', 'test', 'lint', 'build', 'compile', 'ci', 'green')

# Cap on per-review spend: each focused 'jev' grade is a real Jev call, and the
# checklist is emitted for every subtask of a project -- grading five of them
# costs real money. Five focused checks (the planner's own "2-5 subtasks" scale)
# is a fair ensemble without letting a checklist turn one review into an
# invoice.
MAX_CHECKLIST_JEV_GRADES = 5
# Cap on escalations per review -- an unsure-heavy checklist can't spam the
# player; the first few real questions are enough to get the call.
MAX_CHECKLIST_ESCALATIONS = 3
# SWiRL-style process trace: when a review VERIFIES a checklist requirement
# failed, the review writes a compact lesson file into pending_review/skills/
# (auto-quarantined via source 'external'), where the existing skill-review
# sweep later judges keep/promote vs reject. Bounded: at most a few per
# review, short, and deduped on the requirement -- no repeat spam on re-review.
MAX_CHECKLIST_TRACE_FILES = 3
_PROCESS_TRACE_MAX_CHARS = 4000
# How many verified requirement FAILS the follow-up fix task names explicitly
# (bounded -- the fix instruction is a pointer to the evidence, not a dump).
MAX_QUEUE_FIX_REQUIREMENTS = 2


def _record_review_process_trace(base, key, agent_id, project_label, backlog, kind,
                                 name, checklist_grades, full_review):
    """Write the failed-requirement lessons from a review into
    pending_review/skills/review-trace/ as compact process-trace files, one per
    VERIFIED (GRADE_FAILS) checklist requirement, deduped on the requirement id
    and bounded in count and size. Returns how many were actually written (0
    when there is nothing new worth keeping -- the file already exists, or no
    requirement failed)."""
    written = 0
    for g in checklist_grades:
        if g.get('verdict') != GRADE_FAILS or written >= MAX_CHECKLIST_TRACE_FILES:
            continue
        req_id = g.get('id') or 'req'
        section = g.get('section') or ''
        question = g.get('question') or ''
        slug = _skill_slug(f'{project_label or "project"}-{section}-{req_id}') or 'req'
        path = f'pending_review/skills/review-trace/{_skill_slug(project_label or "project") or "project"}/{slug}.md'
        existing = None
        try:
            r = _serve._http_json('GET', base, '/api/library/file?path=' + urllib.parse.quote(path), None, key)
            existing = r.get('content') if isinstance(r, dict) else None
        except Exception:
            existing = None
        if existing:
            continue  # the requirement's lesson is already queued -- don't spam
        conf = g.get('confidence')
        body = (f'# Review trace: {question or req_id}\n\n'
                f'- Project: {project_label or "(unnamed)"}\n'
                f'- Requirement: "{question or req_id}"'
                + (f' (section: {section})' if section else '')
                + f' [{g.get("type", "")}]\n'
                f'- Found during a {kind} of "{backlog}" by {name}\n'
                f'- Verdict: verified FAILS'
                + (f' (Jev confidence {conf:.2f})' if isinstance(conf, float) else '')
                + '\n\n'
                f'## What the reviewer saw\n\n{full_review[:1200]}\n\n'
                f'## Lesson\n\n'
                f'Future work on "{project_label or backlog}" must satisfy this requirement: "{question or req_id}".\n')
        try:
            _serve._http_json('POST', base, '/api/library/file',
                       {'agentId': agent_id, 'path': path, 'content': body[:_PROCESS_TRACE_MAX_CHARS],
                        'source': 'external'}, key)
            written += 1
        except Exception:
            pass
    return written


def _grade_code_requirement(req, qp):
    """Mechanical grade for a 'code'-type checklist requirement. Returns a
    verdict string (GRADE_MEETS/GRADE_FAILS/GRADE_UNSURE) -- no Jev call, no
    cost. Ground truth is the live quality-pipeline result where the
    requirement is about code health; everything else is unknowable from the
    evidence this executor holds and degrades to GRADE_UNSURE (surface to the
    player), never a guess."""
    text = f"{req.get('question', '')} {req.get('section', '')}".lower()
    if any(word in text for word in _PIPELINE_HINT_WORDS):
        # A skipped pipeline (non-code lane) is not evidence the requirement was
        # met -- fall through to GRADE_UNSURE so it surfaces to the player
        # instead of auto-MEETING off a pipeline that never ran.
        if qp.get('skipped'):
            return GRADE_UNSURE
        return GRADE_MEETS if qp.get('ok') else GRADE_FAILS
    return GRADE_UNSURE
