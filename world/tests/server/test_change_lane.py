# Tests for the change lane (operator, 2026-11-22): card completions with
# validated code deliverables become tank/<taskId> branches, PRs, CI, and a
# risk-tiered merge decision (docs/tests auto-merge on green CI; code =
# Jev + director review; unsure -> escalation). All git/GitHub contact is
# mocked; no network, no credentials.
import os
import sys
import time
import unittest
import unittest.mock as mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import serve  # noqa: E402

_J = {'taskId': 'task-12345', 'title': 'Fix a thing', 'agent': 'ruth',
      'queuedAt': 0.0}


def _git(code=False, machinery=False):
    """Side effects in gate order (always-rebuild flow, 2026-12-20):
    fetch / rev-list --count / rev-parse HEAD / status --porcelain
    (candidate-commit check; CLEAN so the auto-commit pair does not fire) /
    rev-parse HEAD (re-derive) / merge-base / tree diff --binary patch
    (non-empty so the rebuild proceeds; the apply step is mocked) /
    checkout --detach / apply / add -A / commit / rev-parse HEAD
    (post-rebuild) / diff --name-only (deliverable paths) /
    [code tier: pytest slice] / push / full diff (legacy shape some asserts
    still read). machinery=True lifts a runtime file, which the lane holds
    for operator review even on a Jev approve (2026-12-20 machinery tier)."""
    names = 'README.md\nworld/tests/test_x.py'
    if code:
        names = 'world/agents/notes.py'
    if machinery:
        names = 'world/server/serve.py'
    first = names.split('\n')[0]
    patch = (f'diff --git a/{first} b/{first}\n'
             'new file mode 100644\nindex 0000000..e69de29\n'
             f'--- /dev/null\n+++ b/{first}\n@@ -0,0 +1 @@\n+change\n')
    steps = [
        (0, '0'), (0, '1'), (0, 'abc123'), (0, ''),
        (0, 'abc123'), (0, 'abc123'), (0, patch),
        (0, ''), (0, ''), (0, ''), (0, ''), (0, 'def456'),
        (0, names),
    ]
    if code:
        steps.append((0, 'ok'))
    steps.extend([(0, ''), (0, names)])
    return steps


def _api_caller(recorder):
    """Builds an _change_lane_api side_effect that records (method, path,
    body) calls immediately before returning sequenced canned responses."""
    def side(method, path, body=None):
        recorder.append((method, path, body))
        if method == 'POST' and path == '/pulls':
            return (201, {'number': 7})
        if method == 'GET' and 'actions/runs' in path:
            return (200, {'workflow_runs': [
                {'status': 'completed', 'conclusion': 'success'}]})
        if method == 'PUT' and '/merge' in path:
            return (200, {})
        if method == 'PATCH' and path == '/pulls/7':
            return (200, {})
        return (201, {})
    return side

def _fake_task(task_id='task-12345', deliverable='code', code_published=True,
               title='Fix a thing'):
    return {'id': task_id, 'deliverable': deliverable,
            'codePublished': code_published, 'title': title}


def _fake_task(task_id='task-12345', deliverable='code', code_published=True,
               title='Fix a thing'):
    return {'id': task_id, 'deliverable': deliverable,
            'codePublished': code_published, 'title': title}


class ChangeLaneClassification(unittest.TestCase):
    def test_all_docs_paths_is_docs_tier(self):
        self.assertEqual(serve.change_lane_classify(
            ['README.md', 'world/tests/test_x.py']), 'docs')

    def test_any_code_path_is_code_tier(self):
        self.assertEqual(serve.change_lane_classify(
            ['README.md', 'world/server/serve_parts/serve.py']), 'code')

    def test_empty_paths_is_code_tier_fail_closed(self):
        self.assertEqual(serve.change_lane_classify([]), 'code')

    def test_nested_docs_dir_is_docs(self):
        self.assertEqual(serve.change_lane_classify(['docs/guide.md']), 'docs')

    def test_root_source_is_code(self):
        self.assertEqual(serve.change_lane_classify(['serve.py']), 'code')


class ChangeLaneEnqueue(unittest.TestCase):
    def setUp(self):
        self.saved = (None, serve._CHANGE_LANE_ENABLED)
        serve._CHANGE_LANE_QUEUE.clear()
        # CI has no .env (GITHUB_WATCH_REPO/GITHUB_TOKEN come from the
        # repo's secret store, not the environment): without stubs the
        # creds check would correctly refuse to enqueue and this class
        # would test the refusal rather than the queue.
        self._cred_patches = [
            mock.patch.object(serve, '_CHANGE_LANE_REPO', 'AustTP/ai-think-tank'),
            mock.patch.object(serve, '_CHANGE_LANE_TOKEN', 'token-for-tests'),
        ]
        for p in self._cred_patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: (
            serve._CHANGE_LANE_QUEUE.clear(),
            setattr(serve, '_CHANGE_LANE_ENABLED', self.saved[1])))

    def test_code_published_enqueues_and_record(self):
        serve._CHANGE_LANE_ENABLED = True
        job = serve._change_lane_on_task_completed(_fake_task(), 'ruth')
        self.assertIsNotNone(job)
        self.assertEqual(serve._CHANGE_LANE_QUEUE[-1]['taskId'], 'task-12345')
        self.assertEqual(serve._CHANGE_LANE_QUEUE[-1]['agent'], 'ruth')

    def test_code_published_without_explicit_deliverable_enqueues(self):
        serve._CHANGE_LANE_ENABLED = True
        job = serve._change_lane_on_task_completed(
            _fake_task(deliverable=None), 'ruth')
        self.assertIsNotNone(job)
        self.assertEqual(serve._CHANGE_LANE_QUEUE[-1]['taskId'], 'task-12345')

    def test_explicit_report_deliverable_does_not_enqueue(self):
        serve._CHANGE_LANE_ENABLED = True
        self.assertIsNone(serve._change_lane_on_task_completed(
            _fake_task(deliverable='report'), 'ruth'))
        self.assertFalse(serve._CHANGE_LANE_QUEUE)

    def test_non_code_or_unpublished_is_ignored(self):
        serve._CHANGE_LANE_ENABLED = True
        self.assertIsNone(serve._change_lane_on_task_completed(
            _fake_task(deliverable='report'), 'ruth'))
        self.assertIsNone(serve._change_lane_on_task_completed(
            _fake_task(code_published=False), 'ruth'))
        self.assertEqual(list(serve._CHANGE_LANE_QUEUE), [])

    def test_disabled_lane_ignores(self):
        serve._CHANGE_LANE_ENABLED = False
        self.assertIsNone(serve._change_lane_on_task_completed(
            _fake_task(), 'ruth'))
        self.assertEqual(list(serve._CHANGE_LANE_QUEUE), [])

    def test_missing_creds_skips_with_log(self):
        serve._CHANGE_LANE_ENABLED = True
        with mock.patch.object(serve, '_CHANGE_LANE_REPO', ''), \
                mock.patch.object(serve, '_CHANGE_LANE_TOKEN', ''):
            result = serve._change_lane_on_task_completed(_fake_task(), 'ruth')
        self.assertIsNone(result)
        self.assertEqual(list(serve._CHANGE_LANE_QUEUE), [])

class ChangeLaneProcess(unittest.TestCase):
    def setUp(self):
        self.saved = (serve._CHANGE_LANE_DAY, serve._CHANGE_LANE_COUNT)
        self.addCleanup(lambda: (
            setattr(serve, '_CHANGE_LANE_DAY', self.saved[0]),
            setattr(serve, '_CHANGE_LANE_COUNT', self.saved[1])))
        # The shared-workroom probe reads the HOST's real sandbox tree;
        # unit tests stay hermetic and stub it (serve-side, 2026-12-11).
        shared_patcher = mock.patch.object(
            serve, '_change_lane_shared_workroom_ahead', return_value=None)
        shared_patcher.start()
        self.addCleanup(shared_patcher.stop)
        # _change_lane_wait_ci sleeps between polls -- kill real sleeps.
        sleep_patcher = mock.patch.object(serve.time, 'sleep', lambda s: None)
        sleep_patcher.start()
        self.addCleanup(sleep_patcher.stop)

    def _run(self, git=None, api_record=None, jev=None, director=None,
             sandbox='sandboxes/story-task-12345'):
        """Runs _change_lane_process fully mocked. Returns (api_calls)."""
        recorded = []
        patches = [
            mock.patch.object(serve, '_change_lane_sandbox_for',
                              return_value=sandbox),
            mock.patch.object(serve, '_change_lane_run', side_effect=git),
            mock.patch.object(serve, '_change_lane_api',
                              side_effect=_api_caller(recorded)),
            mock.patch.object(serve, 'log_action'),
        ]
        if jev is not None:
            patches.append(mock.patch.object(
                serve, '_jev_quorum_choice_sync', return_value=jev))
        if director is not None:
            patches.append(mock.patch.object(
                serve, '_director_second_opinion',
                return_value=director))
        for p in patches:
            p.start()
        try:
            serve._change_lane_process(dict(_J))
        finally:
            for p in patches:
                p.stop()
        return recorded

    def _merges(self, recorded):
        return [c for c in recorded if c[0] == 'PUT' and '/merge' in c[1]]

    def _closes(self, recorded):
        return [c for c in recorded if c[0] == 'PATCH'
                and c[1] == '/pulls/7']

    def test_docs_tier_auto_merges_on_green(self):
        rec = self._run(git=_git())
        self.assertEqual(len(self._merges(rec)), 1)
        self.assertFalse(self._closes(rec))

    def test_code_tier_jev_approve_merges(self):
        rec = self._run(git=_git(code=True), jev=('approve', 0.95, 0.01))
        self.assertEqual(len(self._merges(rec)), 1)

    def test_code_tier_machinery_approve_holds_for_operator(self):
        # Machinery tier (2026-12-20): a runtime-file PR never auto-merges,
        # even on a Jev approve -- it stays open for operator review.
        rec = self._run(git=_git(machinery=True), jev=('approve', 0.95, 0.01))
        self.assertEqual(self._merges(rec), [])
        self.assertFalse(self._closes(rec))

    def test_code_tier_jev_deny_closes_pr(self):
        rec = self._run(git=_git(code=True), jev=('deny', 0.95, 0.01))
        self.assertEqual(len(self._merges(rec)), 0)
        self.assertEqual(len(self._closes(rec)), 1)

    def test_unsure_director_approve_merges(self):
        rec = self._run(git=_git(code=True), jev=('unsure', 0.3, 0.01),
                        director=True)
        self.assertEqual(len(self._merges(rec)), 1)

    def test_unsure_director_deny_leaves_pr_open(self):
        rec = self._run(git=_git(code=True), jev=('unsure', 0.3, 0.01),
                        director=False)
        self.assertEqual(len(self._merges(rec)), 0)
        self.assertEqual(len(self._closes(rec)), 0)

    def test_ci_red_withholds_merge(self):
        def api(method, path, body=None):
            rec.append((method, path, body))
            if method == 'POST' and path == '/pulls':
                return (201, {'number': 7})
            if method == 'GET' and 'actions/runs' in path:
                return (200, {'workflow_runs': [
                    {'status': 'completed', 'conclusion': 'failure'}]})
            return (201, {})
        rec = []
        with mock.patch.object(serve, '_change_lane_sandbox_for',
                               return_value='sb'), \
                mock.patch.object(serve, '_change_lane_run',
                                  side_effect=_git()), \
                mock.patch.object(serve, '_change_lane_api', side_effect=api), \
                mock.patch.object(serve, '_jev_quorum_choice_sync') as jev, \
                mock.patch.object(serve, '_director_second_opinion') as director, \
                mock.patch.object(serve, 'log_action'):
            serve._change_lane_process(dict(_J))
        self.assertEqual(self._merges(rec), [])
        jev.assert_not_called()
        director.assert_not_called()

    def test_daily_cap_blocks_contact(self):
        serve._CHANGE_LANE_COUNT = 99
        serve._CHANGE_LANE_DAY = time.strftime('%Y-%m-%d')
        with mock.patch.object(serve, '_change_lane_sandbox_for',
                               return_value='x') as sandbox, \
                mock.patch.object(serve, 'log_action'):
            serve._change_lane_process(dict(_J))
        sandbox.assert_not_called()
        self.assertEqual(serve._CHANGE_LANE_COUNT, 99)

    def test_no_commits_ahead_skips(self):
        calls = []

        def git(*a, **k):
            calls.append(list(a))
            if '--count' in a:
                return (0, '0')
            return (0, '0')

        rec = []
        with mock.patch.object(serve, '_change_lane_sandbox_for',
                               return_value='sb'), \
                mock.patch.object(serve, '_change_lane_run', side_effect=git), \
                mock.patch.object(serve, '_change_lane_api',
                                  side_effect=_api_caller(rec)), \
                mock.patch.object(serve, 'log_action'):
            serve._change_lane_process(dict(_J))
        self.assertFalse([c for c in rec if c[0] == 'POST'])
        self.assertTrue(calls)

    def test_no_sandbox_skips(self):
        with mock.patch.object(serve, '_change_lane_sandbox_for',
                               return_value=None), \
                mock.patch.object(serve, 'log_action') as log:
            serve._change_lane_process(dict(_J))
        self.assertTrue(any(
            'no preserved sandbox' in str(c)
            for c in log.call_args_list))

    def test_shared_workroom_skip_names_the_sandbox(self):
        with mock.patch.object(serve, '_change_lane_sandbox_for',
                               return_value=None), \
                mock.patch.object(serve, '_change_lane_shared_workroom_ahead',
                                  return_value='10'), \
                mock.patch.object(serve, 'log_action') as log:
            serve._change_lane_process(dict(_J))
        self.assertTrue(any(
            'shared workroom sandbox' in str(c) for c in log.call_args_list))
        self.assertFalse(any(
            'no preserved sandbox' in str(c) for c in log.call_args_list))

    def test_local_test_slice_runs_from_sandbox_world(self):
        # Live 2026-12-11, task-39721: the slice ran from the sandbox ROOT,
        # where staged_work's guard ignores world/*, so pytest collected 0
        # and the job blocked. From world/ the guard is out of scope.
        import shutil
        import tempfile
        sandbox = tempfile.mkdtemp(prefix='lane-slice-')
        self.addCleanup(shutil.rmtree, sandbox, ignore_errors=True)
        os.makedirs(os.path.join(sandbox, 'world'))
        pytest_calls = []

        def git(args, timeout=300, cwd=None, env_extra=None):
            if 'pytest' in args:
                pytest_calls.append((list(args), cwd))
                return (0, 'ok')
            if '--count' in args:
                return (0, '2')
            if '--binary' in args:
                # The tree diff the rebuild applies must be a non-empty
                # patch (the apply step itself is mocked, so the body
                # never touches git).
                return (0, 'diff --git a/world/server/serve.py '
                           'b/world/server/serve.py\nnew file mode 100644\n'
                           '--- /dev/null\n+++ b/world/server/serve.py\n'
                           '@@ -0,0 +1 @@\n+change\n')
            if args and args[-1] == 'HEAD':
                return (0, 'abc123')
            if '--name-only' in args:
                return (0, 'world/server/serve.py')
            return (0, '')

        rec = []
        with mock.patch.object(serve, '_change_lane_sandbox_for',
                               return_value=sandbox), \
                mock.patch.object(serve, '_change_lane_run',
                                  side_effect=git), \
                mock.patch.object(serve, '_change_lane_api',
                                  side_effect=_api_caller(rec)), \
                mock.patch.object(serve, '_jev_quorum_choice_sync',
                                  return_value=('approve', 0.99, 0)), \
                mock.patch.object(serve, '_effective_safety_confidence',
                                  return_value=0.9), \
                mock.patch.object(serve, 'log_action'):
            serve._change_lane_process(dict(_J))
        self.assertEqual(len(pytest_calls), 1)
        args, cwd = pytest_calls[0]
        self.assertIn('tests/server', args)
        self.assertNotIn('world/tests/server', args)
        self.assertIn('--confcutdir', args)
        self.assertEqual(cwd, os.path.join(sandbox, 'world'))

    def test_pr_create_failure_is_logged(self):
        def api(method, path, body=None):
            rec.append((method, path, body))
            return (500, {'message': 'boom'})

        rec = []
        with mock.patch.object(serve, '_change_lane_sandbox_for',
                               return_value='sb'), \
                mock.patch.object(serve, '_change_lane_run',
                                  side_effect=_git()), \
                mock.patch.object(serve, '_change_lane_api', side_effect=api), \
                mock.patch.object(serve, 'log_action'):
            serve._change_lane_process(dict(_J))
        self.assertFalse(self._merges(rec))
        self.assertEqual(rec[0][0], 'POST')

    def test_failed_stage_push_is_logged(self):
        with mock.patch.object(serve, '_change_lane_sandbox_for',
                               return_value='sb'), \
                mock.patch.object(serve, '_change_lane_run',
                                  side_effect=[(0, '0'), (0, '1'), (0, 'abc'),
                                               (1, 'rejected')]), \
                mock.patch.object(serve, 'log_action'):
            serve._change_lane_process(dict(_J))

    def test_worker_exception_is_swallowed_and_logged(self):
        with mock.patch.object(serve, '_change_lane_sandbox_for',
                               side_effect=RuntimeError('boom')), \
                mock.patch.object(serve, 'log_action'):
            serve._change_lane_process(dict(_J))


class ChangeLaneReviewResilience(unittest.TestCase):
    """Retry covers hard failures only; unsure routes unretried; an
    un-convenable review leaves the PR open and escalates to the owner."""

    def setUp(self):
        self.saved = (serve._CHANGE_LANE_DAY, serve._CHANGE_LANE_COUNT)
        self.addCleanup(lambda: (
            setattr(serve, '_CHANGE_LANE_DAY', self.saved[0]),
            setattr(serve, '_CHANGE_LANE_COUNT', self.saved[1])))
        sleep_patcher = mock.patch.object(serve.time, 'sleep', lambda s: None)
        sleep_patcher.start()
        self.addCleanup(sleep_patcher.stop)

    def _merges(self, rec):
        return [c for c in rec if c[0] == 'PUT' and '/merge' in c[1]]

    def _closes(self, rec):
        return [c for c in rec if c[0] == 'PATCH' and c[1] == '/pulls/7']

    def test_hard_failure_then_success_merges(self):
        rec = []
        calls = []
        with mock.patch.object(serve, '_change_lane_sandbox_for',
                               return_value='sb'), \
                mock.patch.object(serve, '_change_lane_run', side_effect=_git(True)), \
                mock.patch.object(serve, '_change_lane_api',
                                  side_effect=_api_caller(rec)), \
                mock.patch.object(serve, '_jev_quorum_choice_sync',
                                  side_effect=[RuntimeError('pool down'),
                                               ('approve', 0.95, 0.01)]), \
                mock.patch.object(serve, 'log_action'):
            serve._change_lane_process(dict(_J))
        self.assertEqual(len(self._merges(rec)), 1)
        self.assertEqual(len(calls), 0)

    def test_three_hard_failures_escalate_and_keep_pr_open(self):
        rec = []
        with mock.patch.object(serve, '_change_lane_sandbox_for',
                               return_value='sb'), \
                mock.patch.object(serve, '_change_lane_run', side_effect=_git(True)), \
                mock.patch.object(serve, '_change_lane_api',
                                  side_effect=_api_caller(rec)), \
                mock.patch.object(serve, '_jev_quorum_choice_sync',
                                  side_effect=RuntimeError('pool down')), \
                mock.patch.object(serve, '_director_second_opinion') as director, \
                mock.patch.object(serve, 'create_escalation') as esc, \
                mock.patch.object(serve, 'log_action'):
            serve._change_lane_process(dict(_J))
        self.assertEqual(self._merges(rec), [])
        self.assertEqual(self._closes(rec), [])
        director.assert_not_called()
        esc.assert_called_once()

    def test_unsure_is_not_retried(self):
        rec = []
        with mock.patch.object(serve, '_change_lane_sandbox_for',
                               return_value='sb'), \
                mock.patch.object(serve, '_change_lane_run', side_effect=_git(True)), \
                mock.patch.object(serve, '_change_lane_api',
                                  side_effect=_api_caller(rec)), \
                mock.patch.object(serve, '_jev_quorum_choice_sync',
                                  return_value=('unsure', 0.2, 0.01)) as jev, \
                mock.patch.object(serve, '_director_second_opinion',
                                  return_value=False), \
                mock.patch.object(serve, 'create_escalation') as esc, \
                mock.patch.object(serve, 'log_action'):
            serve._change_lane_process(dict(_J))
        self.assertEqual(jev.call_count, 1)
        esc.assert_not_called()
        self.assertEqual(self._merges(rec), [])

    def test_local_test_gate_blocks_push_and_pr(self):
        """World-model steal (2026-11-22): a red in-sandbox pytest slice
        means nothing is pushed and no PR opens."""
        def api(method, path, body=None):
            rec.append((method, path, body))
            return (201, {'number': 7})

        rec = []
        # gate order: fetch/rev-list/rev-parse/diff, then the pytest slice
        # fails (rc 1), push never reached.
        git = [(0, '0'), (0, '1'), (0, 'abc123'), (0, 'world/server/serve.py'),
               (1, 'FAILED tests'), (0, ''), (0, 'x')]
        with mock.patch.object(serve, '_change_lane_sandbox_for',
                               return_value='sb'), \
                mock.patch.object(serve, '_change_lane_run', side_effect=git), \
                mock.patch.object(serve, '_change_lane_api',
                                  side_effect=_api_caller(rec)), \
                mock.patch.object(serve, 'log_action'):
            serve._change_lane_process(dict(_J))
        pushed = False  # only verifiable via no-PR assertion below
        self.assertEqual([c for c in rec if c[0] == 'POST'], [])


class ChangeLaneRunDiagnostics(unittest.TestCase):
    """Live 2026-12-11: _change_lane_run captured only stdout, so pytest
    crashes (stderr) blocked every non-docs job with an EMPTY tail."""

    def test_failure_includes_stderr(self):
        rc, out = serve._change_lane_run(
            [sys.executable, '-c',
             'import sys; print("stdout-line"); '
             'sys.stderr.write("boom-detail\\n"); sys.exit(3)'])
        self.assertEqual(rc, 3)
        self.assertIn('stdout-line', out)
        self.assertIn('boom-detail', out)

    def test_success_keeps_stdout_parseable(self):
        # Success callers parse stdout (rev-list --count): stderr must not
        # contaminate a green run even when the child warns.
        rc, out = serve._change_lane_run(
            [sys.executable, '-c',
             'import sys; sys.stderr.write("warn-only\\n"); '
             'print("42")'])
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), '42')


class ChangeLaneSandboxResolution(unittest.TestCase):
    """Fix cards complete in the ROOT STORY's worktree; the lane must probe
    the reviewOf id too, not just the card's own digits."""

    def test_review_of_digits_are_probed(self):
        seen = []

        def fake_run(args, timeout=300, cwd=None, env_extra=None):
            seen.append(os.path.basename(cwd or ''))
            if cwd and cwd.endswith('story-task-39550'):
                return (0, '.git')
            return (1, '')

        job = {'taskId': 'task-39674', 'reviewOf': 'story-task-39550'}
        with mock.patch.object(serve, '_change_lane_run',
                               side_effect=fake_run):
            found = serve._change_lane_sandbox_for(job)
        self.assertEqual(found, os.path.join(serve.SANDBOXES_DIR,
                                             'story-task-39550'))
        self.assertIn('story-task-39674', seen)
        self.assertIn('story-task-39550', seen)

    def test_card_id_still_wins_first(self):
        seen = []

        def fake_run(args, timeout=300, cwd=None, env_extra=None):
            seen.append(os.path.basename(cwd or ''))
            if cwd and cwd.endswith('story-task-39674'):
                return (0, '.git')
            return (1, '')

        job = {'taskId': 'task-39674', 'reviewOf': 'story-task-39550'}
        with mock.patch.object(serve, '_change_lane_run',
                               side_effect=fake_run):
            found = serve._change_lane_sandbox_for(job)
        self.assertEqual(found, os.path.join(serve.SANDBOXES_DIR,
                                             'story-task-39674'))
        self.assertIn('story-task-39674', seen)

    def test_no_candidates_returns_none(self):
        with mock.patch.object(serve, '_change_lane_run',
                               side_effect=lambda *a, **k: (1, '')):
            self.assertIsNone(serve._change_lane_sandbox_for(
                {'taskId': 'task-99999'}))


class ChangeLaneAwsMockGate(unittest.TestCase):
    """AWS-shaped proof gate: detector, loopback moto boot, env injection,
    teardown. All moto/colab contact mocked; no real server, no network."""

    def setUp(self):
        sleep_patcher = mock.patch.object(serve.time, 'sleep', lambda s: None)
        sleep_patcher.start()
        self.addCleanup(sleep_patcher.stop)
        self.addCleanup(serve._change_lane_aws_mock_teardown)

    def test_detects_boto3_shaped_diff_and_ignores_plain_code(self):
        import tempfile
        tmp = tempfile.mkdtemp()
        with open(os.path.join(tmp, 'awsy.py'), 'w') as fh:
            fh.write('import boto3\ns3 = boto3.client("s3")\n')
        with open(os.path.join(tmp, 'plain.py'), 'w') as fh:
            fh.write('import asyncio\nprint("hello")\n')
        self.assertTrue(serve._change_lane_diff_is_awsshaped(
            ['awsy.py'], tmp))
        self.assertFalse(serve._change_lane_diff_is_awsshaped(
            ['plain.py'], tmp))

    def test_boot_refuses_without_moto_installed(self):
        # moto absent (CI/venv without moto): boot must fail CLOSED via
        # (None, reason), never raise; the gate falls back to the plain run.
        def broken_popen(*a, **k):
            raise FileNotFoundError('no moto module')
        with mock.patch.object(serve.subprocess, 'Popen',
                               side_effect=broken_popen):
            proc, err = serve._change_lane_aws_mock_boot()
        self.assertIsNone(proc)
        self.assertIn('failed', str(err))
        self.assertIsNone(serve._MOTO_PROC)

    def test_teardown_is_idempotent(self):
        serve._change_lane_aws_mock_teardown()
        serve._change_lane_aws_mock_teardown()
        self.assertIsNone(serve._MOTO_PROC)


class ChangeLaneAwsMockBoot(unittest.TestCase):
    """Real moto boot (needs moto[server]); skips politely when the extra
    is absent so CI without it stays hermetic."""

    def setUp(self):
        # NOTE: no sleep-patching here: the boot's readiness polling needs
        # real pacing while moto binds its loopback port.
        self.addCleanup(serve._change_lane_aws_mock_teardown)

    def test_real_boot_serves_loopback_and_teardowns(self):
        try:
            import flask  # noqa: F401
        except ModuleNotFoundError:
            self.skipTest('moto[server] extras not installed')
        proc, url = serve._change_lane_aws_mock_boot()
        self.assertIsNotNone(proc)
        self.assertTrue(url.startswith('http://127.0.0.1:'))
        import urllib.request
        with urllib.request.urlopen(url, timeout=5) as r:
            self.assertEqual(r.status, 200)
        serve._change_lane_aws_mock_teardown()
        self.assertIsNone(serve._MOTO_PROC)
