"""DEV-543: review sandbox attachment guard.

A code review must run against the author story worktree or fail loudly,
never silently against the shared repo tree. Covers: fallback audit rows,
the loud-fail path for code-contracted stories, unchanged non-code
behavior, and the pre-run scoped-file refusal."""

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve  # noqa: E402
import sim  # noqa: E402
import content  # noqa: E402


def _rows_ctx(rows):
    class _Cur:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, *a, **k):
            pass

        def fetchall(self):
            return rows
    return _Cur()


def _task(task_id='task-r1', review_of='task-root', task_type='review'):
    return {'id': task_id, 'taskType': task_type, 'reviewOf': review_of,
            'title': 'Review: [STORY] build the thing',
            'instructions': 'Peer review of task-root.'}


class ReviewSandboxGuard(unittest.TestCase):
    def setUp(self):
        self.snap = {'tasks': {
            'task-root': {'id': 'task-root', 'title': '[STORY] build the thing',
                          'taskType': 'code', 'assignedTo': 'leo',
                          'instructions': 'Write python module world/x.py.'},
            'task-r1': _task(),
        }}

    def test_non_code_review_keeps_workroom_and_logs(self):
        root = {'id': 'task-root', 'title': 'Write the annual report',
                'taskType': 'report', 'assignedTo': 'ada'}
        snap = {'tasks': {'task-root': root, 'task-r1': _task()}}
        with mock.patch.object(sim, '_peer_coding_class', return_value=None), \
             mock.patch.object(serve, 'log_action') as log, \
             mock.patch('agents.python_delivery.required', return_value=False):
            got = content._review_sandbox_id(snap, _task(), 'ruth')
        self.assertEqual(got, content.WORKROOM_SANDBOX_ID)
        reasons = []
        for c in log.call_args_list:
            if 'reason' in c.kwargs:
                reasons.append(c.kwargs['reason'])
            elif len(c.args) >= 3 and isinstance(c.args[2], dict):
                reasons.append(c.args[2].get('reason'))
        self.assertTrue(any(r == 'non-code-root-classification' for r in reasons),
                        reasons)

    def test_code_contracted_loud_fail_on_ensure_failure(self):
        with mock.patch.object(sim, '_peer_coding_class', return_value='code'), \
             mock.patch.object(serve, 'log_action'), \
             mock.patch('agents.python_delivery.required', return_value=True), \
             mock.patch.object(serve, 'story_sandbox_id',
                               return_value='story-task-root'), \
             mock.patch.object(serve, '_village_sandbox_id',
                               side_effect=RuntimeError('village map boom')):
            with self.assertRaises(content.ReviewWorkspaceMissing):
                content._review_sandbox_id(self.snap, _task(), 'ruth',
                                           loud_fail=True)
            # No loud_fail: legacy silent fallback to the shared tree.
            self.assertEqual(
                content._review_sandbox_id(self.snap, _task(), 'ruth'),
                content.WORKROOM_SANDBOX_ID)

    def test_code_contracted_resolves_story_worktree(self):
        with mock.patch.object(sim, '_peer_coding_class', return_value='code'), \
             mock.patch.object(serve, 'log_action'), \
             mock.patch('agents.python_delivery.required', return_value=True), \
             mock.patch.object(serve, 'story_sandbox_id',
                               return_value='story-task-root') as sid, \
             mock.patch.object(serve, '_village_sandbox_id',
                               side_effect=lambda a, s, state=None: s), \
             mock.patch.object(serve, 'ensure_story_worktree') as ensure:
            got = content._review_sandbox_id(self.snap, _task(), 'ruth')
        self.assertEqual(got, 'story-task-root')
        ensure.assert_called_once_with('story-task-root')
        sid.assert_called_once_with('task-root')

    def test_missing_scoped_files_refuses_empty_tree(self):
        stage = tempfile.mkdtemp(prefix='think tank-scope-')
        self.addCleanup(shutil.rmtree, stage, True)
        task = _task()
        task['reviewContract'] = {
            'instructions': 'Peer review of the deliverable '
                            'rail/merchant_console.py and its tests.',
            'acceptanceCriteria': 'merchant_console.py implements register',
        }
        missing = content._review_missing_scoped_files(task, stage)
        self.assertEqual(missing, ['rail/merchant_console.py'])
        with open(os.path.join(stage, 'merchant_console.py'), 'w') as fh:
            fh.write('def register():\n    return True\n')
        self.assertEqual(content._review_missing_scoped_files(task, stage), [])

    def test_contract_without_files_never_refuses(self):
        stage = tempfile.mkdtemp(prefix='think tank-scope-')
        self.addCleanup(shutil.rmtree, stage, True)
        self.assertEqual(content._review_missing_scoped_files(_task(), stage), [])


if __name__ == '__main__':
    unittest.main()
