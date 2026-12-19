"""Regression tests for the story worktree ensure race (2026-12-09).

Observed 34 times since Nov 28: `ensure failed ... fatal: a branch named
'story/task-NNNNN' already exists`. The branch existed but the existence
probe (`rev-parse --verify`) transiently failed under concurrent git access
in the shared base repo, so ensure took the `worktree add -b` path and died.
The fix: a cheap `show-ref` probe that retries once on a non-1 (error, not
"ref absent") exit, plus a one-shot attach retry when -b still loses the
race. A real temp git repo drives both tests; the flaky wrapper simulates
the transient probe failure that killed the old path.
"""
import os
import subprocess
import sys
import tempfile
import types
import unittest.mock
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import serve  # noqa: E402

BASE = 'workroom-shared'
TASK = 'story-task-90210'
BRANCH = 'story/task-90210'


class StoryWorktreeAttachRace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='story-race-')
        self._old_sandboxes = serve.SANDBOXES_DIR
        serve.SANDBOXES_DIR = os.path.join(self.tmp, 'sandboxes')
        os.makedirs(serve.SANDBOXES_DIR)
        base_dir = serve._sandbox_dir_for(BASE)
        self.addCleanup(setattr, serve, 'SANDBOXES_DIR', self._old_sandboxes)
        self.addCleanup(self._cleanup_tmp)
        # Seed the base workroom repo with the crashed-run state: branch
        # story/task-90210 exists, its worktree dir is gone.
        serve._ensure_sandbox_git_repo(base_dir)
        serve._run_git_sync(base_dir, ['commit', '--allow-empty', '-q',
                                       '-m', 'seed'])
        self.assertEqual(serve._run_git_sync(
            base_dir, ['branch', BRANCH]).returncode, 0)

    def _cleanup_tmp(self):
        subprocess.run(['rm', '-rf', self.tmp], check=False)

    def test_attach_survives_transient_probe_failure(self):
        """The existence probe fails once (lock contention); ensure must still
        attach the worktree instead of dying on 'already exists'."""
        real = serve._run_git_sync
        seen = []

        def flaky(sandbox_dir, args):
            r = real(sandbox_dir, args)
            if args and args[0] == 'show-ref' and not seen:
                # First probe: simulate a git lock error (rc=2), not the
                # clean rc=1 "ref absent".
                seen.append(args)
                return types.SimpleNamespace(returncode=2, stdout='', stderr='fatal: unable to access')
            return r

        with unittest.mock.patch.object(serve, '_run_git_sync', flaky):
            worktree_dir = serve.ensure_story_worktree(TASK)
        self.assertEqual(
            serve._run_git_sync(worktree_dir,
                                ['rev-parse', '--abbrev-ref', 'HEAD']).stdout.strip(),
            BRANCH)

    def test_attach_happy_path(self):
        """The plain resume case: branch exists, no worktree -> attach."""
        worktree_dir = serve.ensure_story_worktree(TASK)
        self.assertTrue(os.path.exists(os.path.join(worktree_dir, '.git')))
        self.assertEqual(
            serve._run_git_sync(worktree_dir,
                                ['rev-parse', '--abbrev-ref', 'HEAD']).stdout.strip(),
            BRANCH)
        # The -b path must never have been taken: the branch was real.
        out = serve._run_git_sync(os.path.join(serve.SANDBOXES_DIR, BASE),
                                  ['worktree', 'list']).stdout
        self.assertIn(TASK, out)
