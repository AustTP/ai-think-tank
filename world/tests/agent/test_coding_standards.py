"""Cut 4: the agent coding-standards gate.

The think tank's Work Room (pressoffice) agents write and run real Python in a
network-disabled Docker sandbox. This suite locks down that the standard is
(a) instructed in the coding system prompt + room purpose, (b) baked into the
sandbox image as a real toolchain, and (c) HARD-gated: no approval counts unless
the quality pipeline (flake8/mypy/bandit/pytest --cov>=90, measured in TOTAL
across all files) objectively passed.

Three layers are tested, matching where the guarantee actually lives:
  - serve._run_quality_pipeline builds the exact 6 steps and maps a red/green
    /api/pipeline response (objective evidence).
  - serve._run_coding_content fails the AUTHOR'S task (ok=False) when the
    pipeline is red -- nothing reaches review to approve in the first place.
  - sim._apply_content_result (the approval authority) refuses to count a clean
    vote unless pipelineOk is True -- a reviewer's "looks solid" cannot approve
    code that fails the standard, and a red pipeline forces the actionable path.

Hermetic: no live network, no real Jev, no real Docker. /api/pipeline and
/api/execute are faked via serve._http_json; sim helpers are called directly.
"""

import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve  # noqa: E402  (sys.path insert above is the repo test convention)
import sim  # noqa: E402
import content  # noqa: E402


# ---------------------------------------------------------------------------
# sim._apply_content_result -- the approval authority
# ---------------------------------------------------------------------------

def _state(**over):
    state = {
        'sim': {'owner': 'server'},
        'agentRoster': [
            {'id': 'maya', 'name': 'Maya', 'role': 'director', 'isAdmin': True},
            {'id': 'ada', 'name': 'Ada', 'role': 'engineer', 'director': 'maya'},
            {'id': 'ben', 'name': 'Ben', 'role': 'engineer', 'director': 'maya'},
            {'id': 'cora', 'name': 'Cora', 'role': 'engineer', 'director': 'maya'},
        ],
        'agents': {
            'maya': {'id': 'maya', 'busy': True},
            'ada': {'id': 'ada', 'busy': False, 'offDuty': True, 'task': None},
            'ben': {'id': 'ben', 'busy': False, 'offDuty': True, 'task': None},
            'cora': {'id': 'cora', 'busy': False, 'offDuty': True, 'task': None},
        },
        'workQueue': [],
        'tasks': {},
        'reports': [],
    }
    state.update(over)
    return state


def _story(**over):
    story = {'id': 'story-1', 'title': 'Build checkout', 'room': 'pressoffice',
             'assignedTo': 'ben', 'projectLabel': 'storefront', 'taskType': 'code'}
    story.update(over)
    return story


class ApprovalGate(unittest.TestCase):
    """The Cut 4 hard gate in sim._apply_content_result: a 'clean' review verdict
    only counts toward approval when the pipeline objectively passed."""

    def _gated(self):
        state = _state()
        story = _story()
        state['tasks'][story['id']] = story
        sim._enter_peer_review(state, story, now_ms=1000)
        return state, story

    def _vote(self, state, reviewer, result):
        parent_id = next(iter(state['tasks']))
        review = {'id': f'rev-{reviewer}', 'reviewOf': parent_id,
                  'assignedTo': reviewer, 'taskType': 'review', 'status': 'working'}
        result = dict(result)
        result.setdefault('note', 'review filed')
        sim._apply_content_result(state, review, result)
        return state['tasks'][parent_id]

    def test_clean_with_green_pipeline_counts(self):
        state, _ = self._gated()
        parent = self._vote(state, 'ada', {'peerVerdict': 'clean', 'pipelineOk': True,
                                           'evidence': '[flake8]\nno issues\n[pytest-cov]\nTOTAL 100%'})
        self.assertEqual(parent['_peerGate']['approvals'], 1)
        self.assertEqual(parent['_peerGate']['approvers'], ['ada'])

    def test_clean_with_red_pipeline_is_not_approval(self):
        # The reviewer said "looks solid" but the pipeline is red -- the verdict
        # must be downgraded so NO approval is counted.
        state, _ = self._gated()
        parent = self._vote(state, 'ada', {'peerVerdict': 'clean', 'pipelineOk': False})
        self.assertEqual(parent['_peerGate']['approvals'], 0)
        self.assertEqual(parent['_peerGate']['approvers'], [], 'a red pipeline must never count an approval')

    def test_clean_with_missing_pipeline_evidence_is_not_approval(self):
        # Defensive: a result that claims clean with NO pipeline evidence at all
        # is treated as unverified, not as approval.
        state, _ = self._gated()
        parent = self._vote(state, 'ada', {'peerVerdict': 'clean'})  # no pipelineOk key
        self.assertEqual(parent['_peerGate']['approvals'], 0)
        self.assertEqual(parent['_peerGate']['approvers'], [])

    def test_item7_clean_with_green_pipeline_but_no_evidence_is_not_approval(self):
        # Item 7 evidence-based done gate: for a CODING-CLASS parent (pressoffice
        # story) a clean vote needs the executor's objective pipeline output
        # (result['evidence']) on top of pipelineOk. A green-pipeline clean vote
        # with no evidence is still "looks solid, unverified" -- downgraded.
        state, _ = self._gated()
        parent = self._vote(state, 'ada', {'peerVerdict': 'clean', 'pipelineOk': True})
        self.assertEqual(parent['_peerGate']['approvals'], 0,
                         'a clean vote without pipeline evidence must not count for a coding-class parent')
        self.assertEqual(parent['_peerGate']['approvers'], [])

    def test_item7_clean_with_evidence_resets_nothing_and_counts(self):
        # The positive side of Item 7: once the executor files the real pipeline
        # output, the clean vote is a genuine approval (no denial coaching).
        state, story = self._gated()
        parent = self._vote(state, 'ada', {'peerVerdict': 'clean', 'pipelineOk': True,
                                           'evidence': '[flake8]\nno issues\n[pytest-cov]\nTOTAL 92%'})
        self.assertEqual(parent['_peerGate']['approvals'], 1)
        self.assertEqual(parent['_peerGate']['approvers'], ['ada'])
        self.assertEqual(state['agents'][story['assignedTo']].get('mailbox', []), [],
                         'a real approval must not coach the author as a denial')

    def test_item7_non_coding_parent_needs_no_evidence(self):
        # Item 7 scopes the evidence requirement to coding-class parents only: a
        # pure-research lane (observatory) closes on pipelineOk alone.
        state = _state()
        story = _story(room='observatory', projectLabel=None)
        state['tasks'][story['id']] = story
        sim._enter_peer_review(state, story, now_ms=1000)
        parent = self._vote(state, 'ada', {'peerVerdict': 'clean', 'pipelineOk': True})
        self.assertEqual(parent['_peerGate']['approvals'], 1,
                         'a non-coding parent approves on a clean green pipeline without evidence')

    def test_red_pipeline_clean_verdict_resets_gate_and_notifies_author(self):
        # Downgraded red -> actionable path: gate reset + author rejection notice.
        state, story = self._gated()
        parent = self._vote(state, 'ada', {'peerVerdict': 'clean', 'pipelineOk': False})
        self.assertEqual(parent['_peerGate']['approvals'], 0)
        kinds = [m.get('kind') for m in state['agents'][story['assignedTo']].get('mailbox', [])]
        self.assertIn('peer_review_rejected', kinds, 'author must be told their red-pipeline work is sent back')

    def test_actionable_red_pipeline_behaves_as_actionable(self):
        # Verdict already actionable stays that way (gate reset, no approval).
        state, story = self._gated()
        parent = self._vote(state, 'cora', {'peerVerdict': 'actionable', 'pipelineOk': False})
        self.assertEqual(parent['_peerGate']['approvals'], 0)
        self.assertEqual(parent['_peerGate']['approvers'], [])


class WrittenPyPersistence(unittest.TestCase):
    """The coding executor's `writtenPy` rides the result channel into
    _apply_content_result, which persists it on the task (and merges it onto
    the parent story for fix passes). A later gate review recovers the story's
    file list from there to scope its quality pipeline, instead of whole-tree
    linting every leftover file in the shared sandbox -- which let ONE agent's
    half-written copy fail every concurrent review."""

    def test_written_py_persists_on_task_without_touching_unrelated_story(self):
        state = _state()
        story = _story()
        state['tasks'][story['id']] = story
        task = {'id': 'task-9', 'assignedTo': 'ben', 'reviewOf': None, 'taskType': 'code'}
        sim._apply_content_result(state, task, {'note': 'wrote code', 'ok': True,
                                                'writtenPy': ['app.py']})
        self.assertEqual(task['writtenPy'], ['app.py'])
        self.assertNotIn('writtenPy', story, 'a plain author pass must not mutate other stories')

    def test_fix_pass_merges_written_py_onto_parent_story(self):
        # A fix subtask carries reviewOf=parent; its newly written files must
        # merge onto the parent story so the NEXT review scopes to the union
        # (same-name overwrites are a no-op; a new module a fix adds gets linted).
        state = _state()
        story = _story(id='story-1')
        story['writtenPy'] = ['stealthx_brief.py']
        state['tasks'][story['id']] = story
        fix = {'id': 'fix-1', 'reviewOf': 'story-1', 'assignedTo': 'ben', 'taskType': 'code'}
        sim._apply_content_result(state, fix, {'note': 'fixed', 'ok': True,
                                               'writtenPy': ['stealthx_brief.py', 'new_module.py']})
        self.assertEqual(fix['writtenPy'], ['new_module.py', 'stealthx_brief.py'])
        self.assertEqual(story['writtenPy'], ['new_module.py', 'stealthx_brief.py'],
                         'the parent story tracks the fix pass union so the next review lints it')

    def test_result_without_written_py_is_a_noop(self):
        state = _state()
        task = {'id': 'task-x', 'reviewOf': 'story-1'}
        state['tasks']['story-1'] = _story(id='story-1')
        sim._apply_content_result(state, task, {'note': 'review filed'})
        self.assertNotIn('writtenPy', task)
        self.assertNotIn('writtenPy', state['tasks']['story-1'])


# ---------------------------------------------------------------------------
# serve pipeline helper
# ---------------------------------------------------------------------------

class QualityPipelineSteps(unittest.TestCase):
    def test_builds_six_exact_steps(self):
        steps = serve._quality_pipeline_steps()
        self.assertEqual([s['name'] for s in steps],
                         ['flake8', 'mypy', 'bandit', 'pytest-cov',
                          'node-syntax', 'node-tests'])
        by_name = {s['name']: s['command'] for s in steps}
        # flake8 runs --isolated with the host's setup.cfg flags mirrored on
        # the CLI (agent-written setup.cfg in the sandbox would otherwise
        # change lint behavior; stray configs also feed the plugin loader
        # that has crashed with _import_plugins on prose-lane tasks).
        flake8_cmd = by_name['flake8']
        self.assertIn('--isolated', flake8_cmd)
        self.assertIn('--max-line-length=100', flake8_cmd)
        # The mirror must equal the repo config (world/setup.cfg) exactly:
        # the drift that dropped E131/E225/E231/E701/W391 and every
        # per-file-ignores rule is what flooded stitched *_parts fragments
        # with F401 findings CI never sees (task-2892, DEV-111).
        self.assertIn('--extend-ignore=E501,E203,E128,E127,E131,E221,E225,E231,E302,E303,E305,E306,E701,E741,E731,E702,W292,W391,W605', flake8_cmd)
        self.assertIn('*/content_parts/*.py:F821,F401,E402', flake8_cmd)
        self.assertIn('serve.py:F821', flake8_cmd)
        self.assertIn('--exclude=tests,.selfedit_staging,.selfedit_failed .', flake8_cmd)
        # Unscoped mypy/bandit SKIP (2026-11-03, task-5839): the staged
        # workspace holds the whole base tree, so `mypy .` failed on scripts/*
        # import paths that assume world/ as cwd and `bandit -r .` collided
        # with dozens of nested .bandit files -- pre-existing findings the
        # author can never touch. The unscoped path only runs when the task
        # wrote no Python, where skipping matches the prompt's promise.
        self.assertIn('skipping mypy', by_name['mypy'])
        self.assertIn('skipping bandit', by_name['bandit'])
        # Unscoped pytest-cov skips too (same whole-tree collection problem;
        # the host gate measures real coverage in CI, not in the sandbox).
        self.assertIn('skipping pytest-cov', by_name['pytest-cov'])
        # JS half of the gate (wrq-8 vanilla-JS engine): node --check parses
        # every .js/.mjs (syntax only, never executes); node --test runs the
        # *.test.mjs suites. Both self-skip green when no JS is present.
        self.assertIn('node --check', by_name['node-syntax'])
        self.assertIn('node --test', by_name['node-tests'])

    def test_sandbox_has_python_files_detects_py(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(serve._sandbox_has_python_files(d))
            with open(os.path.join(d, 'page.html'), 'w') as f:
                f.write('<html></html>')
            self.assertFalse(serve._sandbox_has_python_files(d))
            with open(os.path.join(d, 'app.py'), 'w') as f:
                f.write('x = 1\n')
            self.assertTrue(serve._sandbox_has_python_files(d))
            os.makedirs(os.path.join(d, 'sub'))
            with open(os.path.join(d, 'sub', 'util.py'), 'w') as f:
                f.write('y = 2\n')
            self.assertTrue(serve._sandbox_has_python_files(d))

    def test_sandbox_has_python_files_handles_bad_paths(self):
        self.assertFalse(serve._sandbox_has_python_files(None))
        self.assertFalse(serve._sandbox_has_python_files(''))
        self.assertFalse(serve._sandbox_has_python_files('/nonexistent/definitely-missing'))


class RunQualityPipeline(unittest.TestCase):
    def setUp(self):
        # Green results are cached by workspace + step set (work_reuse). A
        # direct unittest run (run_all.sh) does not set PYTEST_CURRENT_TEST,
        # so the cache would hand every red fixture below a prior green run's
        # result. The tests fabricate pipeline responses, so they must never
        # read or write that cache.
        for name, kwargs in (('get_check', {'return_value': None}),
                             ('save_check', {})):
            patcher = unittest.mock.patch.object(
                content.work_reuse, name, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _run(self, pipeline_response):
        called = {}

        def fake_http(method, base, path, body=None, header=None, timeout=None):
            if path == '/api/pipeline':
                called['body'] = body
                called['timeout'] = timeout
                return pipeline_response
            return {'error': f'unexpected {method} {path}'}

        with unittest.mock.patch.object(serve, '_http_json', fake_http, create=False):
            return serve._run_quality_pipeline('http://base', 'key', 'ada', 'workroom-shared', 'gate it'), called

    def test_green_pipeline(self):
        resp = {'sandboxId': 'workroom-shared', 'failedStep': None,
                'results': [{'name': n, 'exitCode': 0} for n in
                            ('flake8', 'mypy', 'bandit', 'pytest-cov')]}
        result, called = self._run(resp)
        self.assertTrue(result['ok'])
        self.assertIsNone(result['failedStep'])
        self.assertIn('all green', result['note'])
        # The steps are the standard quality pipeline, run via /api/pipeline.
        self.assertEqual([s['name'] for s in called['body']['steps']], _step_names())
        # The client ceiling must exceed the server's legitimate budget:
        # up to 6 steps x SANDBOX_TIMEOUT_S(30) of sandbox work per call.
        self.assertEqual(called['timeout'], content._QUALITY_PIPELINE_TIMEOUT_S)
        self.assertGreater(called['timeout'], 6 * serve.SANDBOX_TIMEOUT_S)

    def test_scoped_pipeline_scopes_flake8_mypy_bandit_to_touched_files(self):
        # A README-only or single-file change must not fail on pre-existing
        # findings elsewhere in the sandbox. When scope_files is given,
        # flake8/mypy/bandit AND pytest-cov are scoped to those exact files
        # (a one-file story worktree must not be failed by other files'
        # coverage or lint).
        resp = {'sandboxId': 'workroom-shared', 'failedStep': None,
                'results': [{'name': n, 'exitCode': 0} for n in
                            ('flake8', 'mypy', 'bandit', 'pytest-cov')]}
        with unittest.mock.patch.object(serve, '_http_json',
                                        lambda *a, **k: resp):
            serve._run_quality_pipeline('http://base', 'key', 'ada', 'shared', 'gate',
                                        scope_files=['app.py', 'utils.py'])
        # The fake doesn't capture the body; call the step builder directly.
        steps = content._quality_pipeline_steps(['app.py', 'utils.py'])
        flake8_cmd = next(s['command'] for s in steps if s['name'] == 'flake8')
        self.assertIn('app.py', flake8_cmd)
        self.assertIn('utils.py', flake8_cmd)
        self.assertNotIn(' .', flake8_cmd)  # not whole-sandbox
        # --isolated is present on BOTH the scoped and unscoped flake8 paths:
        # a stray sandbox setup.cfg must not change lint behavior either way.
        self.assertIn('--isolated', flake8_cmd)
        bandit_cmd = next(s['command'] for s in steps if s['name'] == 'bandit')
        # Bandit takes positional file targets (its -f is --format), so the
        # scoped command must list the files bare, not with -f.
        self.assertIn('app.py', bandit_cmd)
        self.assertIn('utils.py', bandit_cmd)
        self.assertNotIn('-f app.py', bandit_cmd)
        self.assertNotIn('-r .', bandit_cmd)  # not whole-tree
        # pytest-cov with NO test files in scope skips (nothing to measure);
        # with test files it constrains COLLECTION too -- coverage flags alone
        # still let pytest sweep the whole tree (live: task-5841 died loading
        # world/tests/conftest.py, whose `import serve` cannot run here), so
        # the author's test files are the positionals next to the --cov flags.
        pytest_cmd = next(s['command'] for s in steps if s['name'] == 'pytest-cov')
        self.assertIn('skipping pytest-cov', pytest_cmd)
        steps2 = content._quality_pipeline_steps(['app.py', 'utils.py', 'tests/test_app.py'])
        pytest_cmd2 = next(s['command'] for s in steps2 if s['name'] == 'pytest-cov')
        # Source specs are MODULE NAMES (both dotted and top-level forms):
        # file-path specs measured nothing ("No data to report" with tests
        # passing, live task-5917) and directory specs pull the whole tree in.
        self.assertIn('--cov=app', pytest_cmd2)
        self.assertIn('--cov=utils', pytest_cmd2)
        self.assertNotIn('--cov=.', pytest_cmd2)  # not whole-tree
        self.assertNotIn('--cov=app.py', pytest_cmd2)
        self.assertTrue(pytest_cmd2.startswith('python -m pytest tests/test_app.py '))

    def test_scoped_pytest_skips_the_world_tests_conftest(self):
        # 2026-12-09: world/tests/ chains its conftest into `import serve`,
        # which exec's every serve_parts fragment and imports fastapi --
        # unavailable in the network-disabled sandbox container (the F841
        # fix's shipped test died loading the conftest before running).
        # A scoped pytest step whose test files live under world/tests/
        # drops conftest loading; scoped tests elsewhere keep their own.
        steps = content._quality_pipeline_steps(
            ['app.py', 'world/tests/test_guard.py'])
        pytest_cmd = next(s['command'] for s in steps if s['name'] == 'pytest-cov')
        self.assertIn('--noconftest', pytest_cmd)
        steps2 = content._quality_pipeline_steps(['app.py', 'tests/test_app.py'])
        pytest_cmd2 = next(s['command'] for s in steps2 if s['name'] == 'pytest-cov')
        self.assertNotIn('--noconftest', pytest_cmd2)

    def test_unscoped_pipeline_runs_on_whole_sandbox(self):
        steps = content._quality_pipeline_steps(None)
        flake8_cmd = next(s['command'] for s in steps if s['name'] == 'flake8')
        # Unscoped flake8 still covers the whole tree (`--exclude=tests .`
        # at the end) with --isolated so agent-written setup.cfg in the
        # sandbox cannot change lint behavior or crash the plugin loader.
        self.assertIn('--isolated', flake8_cmd)
        self.assertTrue(flake8_cmd.endswith('--exclude=tests,.selfedit_staging,.selfedit_failed .'))

    def test_docs_only_scope_skips_the_python_gate(self):
        # A story that wrote only a markdown transcript cannot be parsed as
        # Python: flake8 failed it on E999 SyntaxError (the em dash in
        # library/projects/pilot-transcript.md, task-36104). A scope with
        # no .py runs no Python step; every step reports a skip.
        steps = content._quality_pipeline_steps(
            ['library/projects/pilot-transcript.md'])
        self.assertEqual(
            [(s['name'], s['command']) for s in steps],
            [(n, f"echo 'no .py in scope -- skipping {n}'")
             for n in ('flake8', 'mypy', 'bandit', 'pytest-cov')]
            + [(s['name'], s['command']) for s in
               content._quality_pipeline_steps(None)
               if s['name'] in ('node-syntax', 'node-tests')])

    def test_mixed_scope_lints_only_the_py_files(self):
        steps = content._quality_pipeline_steps(
            ['app.py', 'README.md', 'tests/test_app.py'])
        flake8_cmd = next(s['command'] for s in steps if s['name'] == 'flake8')
        self.assertIn('app.py', flake8_cmd)
        self.assertNotIn('README.md', flake8_cmd)
        mypy_cmd = next(s['command'] for s in steps if s['name'] == 'mypy')
        self.assertIn('app.py', mypy_cmd)
        self.assertNotIn('README.md', mypy_cmd)
        pytest_cmd = next(s['command'] for s in steps if s['name'] == 'pytest-cov')
        self.assertIn('tests/test_app.py', pytest_cmd)

    def test_red_pipeline_reports_failing_step_and_snippet(self):
        resp = {'sandboxId': 'workroom-shared', 'failedStep': 'flake8',
                'results': [{'name': 'flake8', 'exitCode': 1,
                             'stdout': '', 'stderr': 'foo.py:3: unused import os\nfoo.py:9: F841'}]}
        result, _ = self._run(resp)
        self.assertFalse(result['ok'])
        self.assertEqual(result['failedStep'], 'flake8')
        self.assertIn('flake8', result['note'])
        self.assertIn('F841', result['note'])
        # A normal flake8 finding is the agent's problem, not infra.
        self.assertFalse(result.get('infra'))

    def test_flake8_plugin_crash_tagged_infra(self):
        # flake8's own plugin loader crashing (_import_plugins) is a sandbox
        # tooling fault: tag infra so sim.py skips coaching/grade penalty and
        # the infra-retry path can take over. The agent cannot fix this by
        # editing files.
        resp = {'sandboxId': 'workroom-shared', 'failedStep': 'flake8',
                'results': [{'name': 'flake8', 'exitCode': 1, 'stdout': '',
                             'stderr': ('Traceback (most recent call last):\n'
                                        '  File ".../flake8/processor.py", line 49, in _import_plugins\n'
                                        '    manager.map()\n'
                                        'PluginError: failed to load plugin custom')}]}
        result, _ = self._run(resp)
        self.assertFalse(result['ok'])
        self.assertEqual(result['failedStep'], 'flake8')
        self.assertTrue(result['infra'],
                        'flake8 _import_plugins crash must be tagged infra=True')

    def test_pipeline_timeout_tagged_infra(self):
        # The sandbox pipeline keeps grinding server-side after the client
        # gives up; a client timeout is infrastructure, not a finding in the
        # agent's code. It must ride the `infra` channel (no coaching note,
        # no grade penalty, infra wording on the send-back) the same way the
        # flake8 _import_plugins crash does -- otherwise a slow pytest-cov
        # run burns a review cycle and spawns a pointless Fix: child
        # (measured: 329 timeout rejections in one 24h window, 85 tasks).
        resp = {'error': 'request failed: timed out'}
        result, _ = self._run(resp)
        self.assertFalse(result['ok'])
        self.assertIsNone(result['failedStep'])
        self.assertTrue(result['infra'], 'client timeout must be tagged infra=True')
        self.assertIn('did not run', result['note'])

    def test_pipeline_non_timeout_error_not_infra(self):
        # Other transport errors keep the plain rejection shape (infra=False)
        # so a genuinely broken pipeline endpoint still surfaces as a normal
        # failure rather than being excused as infrastructure.
        resp = {'error': 'HTTP 500: Internal Server Error'}
        result, _ = self._run(resp)
        self.assertFalse(result['ok'])
        self.assertFalse(result.get('infra'))

    def test_bandit_failure_includes_issue_and_location_not_just_summary(self):
        # The old tail-4-lines extractor returned bandit's severity summary
        # ("High: 11") with no file/line -- agents could see THAT bandit
        # failed but not WHICH finding to fix. The new extractor pulls the
        # Issue + Location blocks from the body of the output.
        bandit_out = '\n'.join([
            '--------------------------------------------------',
            '>> Issue: [B105:hardcoded_password_string] Possible hardcoded password: "secret"',
            '   Severity: Medium   Confidence: High',
            '   CWE: CWE-798',
            '   More Info: https://bandit.readthedocs.io/en/1.9.4/plugins/b105_hardcoded_password_string.html',
            '   Location: ./app.py:42:12',
            '--------------------------------------------------',
            '>> Issue: [B608:hardcoded_sql_string] Possible SQL injection string.',
            '   Severity: High   Confidence: Medium',
            '   Location: ./db.py:88:5',
            '--------------------------------------------------',
            'Code scanned:',
            '\tTotal lines of code: 1200',
            'Run metrics:',
            '\tTotal issues (by severity):',
            '\t\tHigh: 1',
            '\t\tMedium: 1',
        ])
        resp = {'sandboxId': 'workroom-shared', 'failedStep': 'bandit',
                'results': [{'name': 'bandit', 'exitCode': 1,
                             'stdout': '', 'stderr': bandit_out}]}
        result, _ = self._run(resp)
        self.assertFalse(result['ok'])
        self.assertIn('B105', result['note'])
        self.assertIn('./app.py:42:12', result['note'])
        self.assertIn('B608', result['note'])
        self.assertNotIn('High: 1', result['note'])  # summary is not the payload

    def test_pytest_failure_includes_fail_lines_and_coverage(self):
        pytest_out = '\n'.join([
            'tests/test_app.py::test_login FAILED',
            'tests/test_app.py::test_logout ERROR',
            '=========================== short test summary info ============================',
            'FAILED tests/test_app.py::test_login - AssertionError: expected 200',
            'ERROR tests/test_app.py::test_logout - RuntimeError: db locked',
            'Required test coverage of 90.0% reached. Total coverage: 72.30%',
        ])
        resp = {'sandboxId': 'workroom-shared', 'failedStep': 'pytest-cov',
                'results': [{'name': 'pytest-cov', 'exitCode': 1,
                             'stdout': pytest_out, 'stderr': ''}]}
        result, _ = self._run(resp)
        self.assertFalse(result['ok'])
        self.assertIn('FAILED', result['note'])
        self.assertIn('72.30%', result['note'])

    def test_unknown_step_falls_back_to_tail(self):
        resp = {'sandboxId': 'workroom-shared', 'failedStep': 'node-tests',
                'results': [{'name': 'node-tests', 'exitCode': 1,
                             'stdout': '', 'stderr': 'line1\nline2\nline3\nline4\nline5\nline6\nline7\nline8\nline9\nline10'}]}
        result, _ = self._run(resp)
        self.assertFalse(result['ok'])
        self.assertIn('line10', result['note'])
        self.assertIn('line3', result['note'])  # last-8 tail

    def test_error_response_is_never_green(self):
        result, _ = self._run({'error': 'boom'})
        self.assertFalse(result['ok'])


# ---------------------------------------------------------------------------
# serve._run_coding_content -- author's task fails on a red pipeline
# ---------------------------------------------------------------------------

class CodingExecutorQualityGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='think tank-cut4-')
        self._cm = unittest.mock.patch.multiple(
            serve,
            DB_PATH=os.path.join(self.tmp, 'test.db'),
            THINK_TANK_DIR=self.tmp,
            AGENTS_DIR=os.path.join(self.tmp, 'agents'),
            LIBRARY_DIR=os.path.join(self.tmp, 'library'),
            PASSPORT_PATH=os.path.join(self.tmp, 'library', '.passport.json'),
            SANDBOXES_DIR=os.path.join(self.tmp, 'sandboxes'),
        )
        self._cm.start()
        serve.init_db()
        self.stored = {}
        self.http_log = []
        with serve._db() as conn:
            conn.execute("INSERT OR REPLACE INTO model_tiers (band, slug, name, price_per_m, chosen_at) "
                         "VALUES ('coding', 'test-coding-model', 'Test Coding', 0.0, 0)")

    def tearDown(self):
        self._cm.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _record(self, tid, r):
        self.stored.update({tid: r})

    def _fake_http(self, *, write_exit=0, pipeline=None):
        """Command-routing fake: a single heredoc write via /api/execute, then a
        /api/pipeline result (green by default, or the supplied red one)."""
        pipeline = pipeline if pipeline is not None else {
            'sandboxId': 'x', 'failedStep': None,
            'results': [{'name': n, 'exitCode': 0} for n in _step_names()]}

        def fake(method, base, path, body=None, header=None, timeout=None):
            self.http_log.append((method, path))
            if path == '/api/chat':
                return {'reply': "cat > app.py << 'EOF'\nx = 1\nEOF"}
            if path == '/api/library/search':
                return {'matches': []}
            if path == '/api/library/file' and method == 'GET':
                return {'error': 'not found'}
            if path == '/api/library/file' and method == 'POST':
                return '_raw = saved'
            if path == '/api/pipeline':
                return pipeline
            if path == '/api/sandbox/files':
                body = body or {}
                if body.get('paths') is not None:
                    return {'allowed': True, 'files': [{'path': p, 'exists': True, 'bytes': 3}
                                                       for p in body['paths']]}
                return {'allowed': True, 'mode': 'context', 'context': '--- index.html ---\n<html></html>\n'}
            if path == '/api/execute':
                body = body or {}
                command = (body.get('command') or '')
                if 'PYEXISTS:' in command:
                    # The scope-existence probe (2026-11-03): in this scenario
                    # the heredoc write DID land, so app.py is really there.
                    return {'allowed': True, 'stdout': 'PYEXISTS:app.py', 'exitCode': 0}
                return {'allowed': True, 'exitCode': write_exit, 'timedOut': False,
                        'stdout': '', 'reason': None}
            return {'error': f'unexpected {method} {path}'}
        return fake

    def test_author_task_succeeds_on_green_pipeline(self):
        import sim as _sim
        real_store = _sim._store_content_result
        _sim._store_content_result = self._record
        try:
            with unittest.mock.patch.object(serve, '_http_json', self._fake_http(), create=False):
                serve._run_coding_content(
                    {'agents': {'ada': {'name': 'Ada'}}}, 'ada',
                    {'id': 'c1', 'room': 'pressoffice', 'title': 'add score', 'projectLabel': 'Snake'},
                    'Current files:\nindex.html\n')
        finally:
            _sim._store_content_result = real_store
        self.assertTrue(self.stored['c1'].get('ok'))
        self.assertIn('quality pipeline all green', self.stored['c1']['note'])
        pipes = [p for p in self.http_log if p[1] == '/api/pipeline']
        self.assertEqual(1, len(pipes), 'the quality pipeline must run once on a coding task')

    def test_author_task_fails_before_review_on_red_pipeline(self):
        # The write succeeds but flake8 reports a real issue: the pipeline is red,
        # so the author's OWN task must fail (ok=False) -- there is no completed
        # deliverable left for a reviewer to approve.
        red = {'sandboxId': 'x', 'failedStep': 'flake8',
               'results': [{'name': 'flake8', 'exitCode': 1, 'stdout': '', 'stderr': 'app.py:1: F401'}]}
        import sim as _sim
        real_store = _sim._store_content_result
        _sim._store_content_result = self._record
        try:
            with unittest.mock.patch.object(serve, '_http_json', self._fake_http(pipeline=red), create=False):
                ok = serve._run_coding_content(
                    {'agents': {'ada': {'name': 'Ada'}}}, 'ada',
                    {'id': 'c2', 'room': 'pressoffice', 'title': 'add score', 'projectLabel': 'Snake'},
                    'Current files:\nindex.html\n')
        finally:
            _sim._store_content_result = real_store
        self.assertFalse(ok, 'a red quality pipeline must fail the author\'s task')
        result = self.stored['c2']
        self.assertFalse(result.get('ok'))
        self.assertIn('flake8', result['note'])

    def _write_into_stage_fake(self):
        """Like _fake_http, but the /api/execute write really lands in the staged
        workspace so the publish-time tree manifests see a real changed file."""
        def fake(method, base, path, body=None, header=None, timeout=None):
            self.http_log.append((method, path))
            if path == '/api/chat':
                return {'reply': "cat > report.md << 'EOF'\nwatch health\nEOF"}
            if path == '/api/library/search':
                return {'matches': []}
            if path == '/api/library/file' and method == 'GET':
                return {'error': 'not found'}
            if path == '/api/library/file' and method == 'POST':
                return '_raw = saved'
            if path == '/api/pipeline':
                return {'sandboxId': 'x', 'failedStep': None,
                        'results': [{'name': n, 'exitCode': 0} for n in _step_names()]}
            if path == '/api/execute':
                body = body or {}
                command = (body.get('command') or '')
                if command.startswith('budget=15000'):
                    return {'allowed': True, 'stdout': '--- index.html ---\n<html></html>\n', 'exitCode': 0}
                if command == 'ls -la':
                    return {'allowed': True, 'stdout': 'report.md\n', 'exitCode': 0}
                if command.startswith('grep -q'):
                    return {'allowed': True, 'stdout': 'LINKED:app.js', 'exitCode': 0}
                if 'PHANTOM:' in command and 'EXISTS:' in command:
                    return {'allowed': True, 'stdout': '', 'exitCode': 0}
                if command.startswith('for f in *.html *.js'):
                    return {'allowed': True, 'stdout': '', 'exitCode': 0}
                stage_dir = os.path.join(serve.SANDBOXES_DIR, body.get('sandboxId') or '')
                os.makedirs(stage_dir, exist_ok=True)
                with open(os.path.join(stage_dir, 'report.md'), 'w') as stream:
                    stream.write('watch health\n')
                return {'allowed': True, 'exitCode': 0, 'timedOut': False, 'stdout': '', 'reason': None}
            return {'error': f'unexpected {method} {path}'}
        return fake

    def test_publish_note_lists_changed_files(self):
        # The publish-time completion must tell the reviewer WHICH files the
        # turn changed (DEV-31 probe, 2026-10-28): the artifact was published
        # but the completion carried no file list, so the reviewer could not
        # verify the deliverable and sent the story back.
        import sim as _sim
        real_store = _sim._store_content_result
        _sim._store_content_result = self._record
        try:
            with unittest.mock.patch.object(serve.config, 'ALLOW_WORKSPACE_SYNC', True, create=True), \
                 unittest.mock.patch.object(serve, '_http_json', self._write_into_stage_fake(), create=False):
                ok = serve._run_coding_content(
                    {'agents': {'ada': {'name': 'Ada'}}}, 'ada',
                    {'id': 'c3', 'room': 'pressoffice', 'title': 'watch report', 'projectLabel': 'Snake'},
                    'Current files:\nindex.html\n')
        finally:
            _sim._store_content_result = real_store
        self.assertTrue(ok)
        result = self.stored['c3']
        self.assertEqual(['report.md'], result.get('changedPaths'))
        self.assertIn('validated staged changes published | changed: report.md', result['note'])


# ---------------------------------------------------------------------------
# Instruction + toolchain wiring
# ---------------------------------------------------------------------------

class Wiring(unittest.TestCase):
    def test_coding_standards_prompt_instructs_standards(self):
        # The real constant appended to every Work Room coding prompt: PEP 8,
        # the toolchain, TOTAL coverage, and the no-approval-on-red rule.
        prompt_text = serve.CODING_STANDARDS_PROMPT
        self.assertIn('PEP 8', prompt_text)
        self.assertIn('flake8 ., python -m mypy ., python -m bandit -r ., and python -m pytest --cov=.', prompt_text)
        self.assertIn('--cov-fail-under=90', prompt_text)
        self.assertIn('TOTAL', prompt_text)
        self.assertIn('not per-file', prompt_text)
        self.assertIn('will NOT be approved until that pipeline is green', prompt_text)

    def test_room_purpose_mentions_quality_bar(self):
        purpose = serve._DEFAULT_ROOM_DEFINITIONS['pressoffice']['purpose']
        self.assertIn('PEP 8', purpose)
        self.assertIn('quality pipeline', purpose)
        self.assertIn('NOT approved unless that pipeline is green', purpose)

    def test_sandbox_image_has_toolchain(self):
        # The SANDBOX_IMAGE must be the baked image (world/sandbox/Dockerfile),
        # not the bare base image -- that is what makes the tools available in the
        # network-disabled sandbox WITHOUT a runtime pip install.
        self.assertEqual(serve.SANDBOX_IMAGE, 'ai-think-tank-work-sandbox')

    def test_dockerfile_installs_toolchain(self):
        dockerfile = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                                  'sandbox', 'Dockerfile')
        with open(dockerfile) as f:
            text = f.read()
        for tool in ('flake8', 'mypy', 'bandit', 'pytest-cov', 'nodejs'):
            self.assertIn(tool, text, f'Dockerfile must pin {tool}')


def _step_names():
    return [s['name'] for s in serve._quality_pipeline_steps()]


class StyleLenientPipelineTests(unittest.TestCase):
    """Consultant finding 2026-10-27: Help:/Fix: recovery cards were dying
    on style-only flake8 codes (E231) while repairing legacy code. Lenient
    mode ignores the style classes but keeps semantic E7xx/E9xx and F."""

    def test_style_lenient_adds_style_classes_only(self):
        strict = [s for s in content._quality_pipeline_steps() if s['name'] == 'flake8'][0]
        lenient = [s for s in content._quality_pipeline_steps(style_lenient=True) if s['name'] == 'flake8'][0]
        self.assertIn(',E1,E2,E3,E4,E5,W1,W2,W3,W4,W5,W6', lenient['command'])
        self.assertNotIn(',E1,E2,E3,E4,E5,W1,W2,W3,W4,W5,W6', strict['command'])
        # The semantic codes stay enforced in both modes (not in extend-ignore).
        for cmd in (strict['command'], lenient['command']):
            self.assertNotIn('E722', cmd)
            self.assertNotIn('E9', cmd)



class DeliverableLayoutPromptTest(unittest.TestCase):
    """2026-12-31, live JUNE-180 chain: five coding attempts wrote deliverables
    at the repo root or under a top-level tests/ and every staged publish
    refused them ('deliverables must live in the repo's own trees'), so no code
    reached a PR all day. The layout rule now rides CODING_STANDARDS_PROMPT --
    the same lockstep discipline as the pipeline clauses: the agent is told the
    rule before the first write, not coached after each refused publish."""

    def test_prompt_names_the_tracked_trees(self):
        text = content.CODING_STANDARDS_PROMPT
        self.assertIn('DELIVERABLE LAYOUT', text)
        self.assertIn('world/', text)
        self.assertIn('world/tests/', text)
        self.assertIn('never a top-level tests/ directory', text)
        self.assertIn('repo root', text)


if __name__ == '__main__':
    unittest.main()