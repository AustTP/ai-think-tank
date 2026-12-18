"""Keep failed generated changes out of the working code workspace."""
import os
import re
import shutil
import uuid
import json
from pathlib import Path

import agents.work_reuse as work_reuse

# The change-lane bridge points a story sandbox's .secret_keys at the host
# repo's key material (serve_parts/393_change_lane.py, added 2026-12-11 so
# Fernet-path tests pass inside sandbox slices). That link is
# machinery-created at the workspace ROOT, so it must not trip the staged
# workspace's symlink safety check -- live 2026-12-13, task-40012/40013: the
# JUNE-153 fix cards staged into the bridged story sandbox and died in ~4s
# with "Staged work does not follow symbolic links". Only the exact repo
# keys link is exempt; every other symlink still fails closed.
_REPO_KEYS_DIR = Path(__file__).resolve().parents[2] / '.secret_keys'


def is_machinery_keys_link(path):
    try:
        if path.name != '.secret_keys' or not path.is_symlink():
            return False
        return path.resolve() == _REPO_KEYS_DIR
    except OSError:
        return False


class Stage:
    def __init__(self, root, workspace, resume=None):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', workspace):
            raise ValueError('Invalid workspace identifier.')
        self.root = Path(root).resolve()
        self.original = self.root / workspace
        self.id = 'stage-' + uuid.uuid4().hex
        self.directory = self.root / self.id
        if workspace.startswith('story-'):
            (self.root / (self.id + '.runtime.json')).write_text(json.dumps({'workspace':workspace}), encoding='utf-8')
        self.backup = self.root / ('previous-' + uuid.uuid4().hex)
        for path in (self.original, self.directory, self.backup):
            if path.resolve().parent != self.root:
                raise ValueError('Workspace must remain inside the sandbox root.')
        self.original.mkdir(parents=True, exist_ok=True)
        if workspace.startswith(('story-', 'project-')) and not (self.original / 'conftest.py').exists():
            # Sandbox-only pytest guard (2026-11-03, task-5930..5932): a bare
            # `pytest` in a staged workspace sweeps the base tree's own test
            # dirs, whose conftest imports serve and cannot run in the
            # network-disabled sandbox. Ignoring them in COLLECTION keeps
            # every sandbox pytest run scoped to the author's work; the
            # author's tests/ directory stays collectible and the host repo
            # (which has no root conftest) is untouched.
            (self.original / 'conftest.py').write_text(
                'collect_ignore_glob = ["world/*", "library/*", "datasets/*", '
                '"evals/*", "sandboxes/*", "agents/*", "think-tank-db-backups/*", ".git/*"]\n',
                encoding='utf-8')
        for directory, dirs, files in os.walk(self.original):
            if any(Path(directory, name).is_symlink()
                   and not is_machinery_keys_link(Path(directory, name))
                   for name in dirs + files):
                raise ValueError('Staged work does not follow symbolic links.')
        self.before = work_reuse.tree_digest(str(self.original))
        if self.before is None:
            raise ValueError('Workspace cannot be validated (too large, unreadable, or contains a symlink).')
        source = self.original
        self.resumed_from = None
        if resume and re.fullmatch(r'stage-[a-f0-9]{32}', resume):
            candidate = self.root / resume
            checkpoint = self.root / (resume + '.repair.json')
            if checkpoint.is_file() and not checkpoint.is_symlink() and candidate.is_dir() and not candidate.is_symlink():
                metadata = json.loads(checkpoint.read_text(encoding='utf-8'))
                if metadata.get('workspace') == workspace and metadata.get('baseDigest') == self.before:
                    source = candidate
                    self.resumed_from = resume
        for directory, dirs, files in os.walk(source):
            if any(Path(directory, name).is_symlink()
                   and not is_machinery_keys_link(Path(directory, name))
                   for name in dirs + files):
                raise ValueError('Repair checkpoints must not contain symbolic links.')
        shutil.copytree(source, self.directory,
                        ignore=shutil.ignore_patterns('__pycache__', '.pytest_cache', '.mypy_cache'))
        # A git worktree's .git is a pointer FILE whose "gitdir:" names an
        # absolute path outside the workspace (360_curl.py ensure_story_worktree).
        # The execute container mounts only the stage dir at /workspace, so
        # that path dangles there and every git command failed RC=128 (live
        # 2026-12-18, task-41190) while on the host the same copy silently
        # ALIASED the live worktree. Drop the pointer: in-container git stays
        # honestly absent in worktree-derived stages (history is host-owned
        # via _snapshot_sandbox/_commit_story_workspace), and publish()
        # restores the exact pointer below so the worktree registration
        # survives the directory swap. A real .git DIRECTORY (staged from a
        # standalone repo, e.g. workroom-shared) is kept as-is.
        git_pointer = self.directory / '.git'
        try:
            if git_pointer.is_file() and not git_pointer.is_symlink():
                git_pointer.unlink()
        except OSError:
            pass

    def _restore_git_pointer(self):
        # publish() swapped whole directories; without this, the story sandbox
        # would silently stop being a worktree (merges, host-side snapshots,
        # and change-lane diffs all shift to a detached standalone repo).
        marker = self.backup / '.git'
        try:
            if marker.is_symlink() or not marker.is_file():
                return
            (self.original / '.git').write_text(
                marker.read_text(encoding='utf-8'), encoding='utf-8')
        except OSError:
            pass

    def checkpoint(self):
        path = self.root / (self.id + '.repair.json')
        with path.open('x', encoding='utf-8') as stream:
            json.dump({'workspace': self.original.name, 'baseDigest': self.before}, stream)

    def publish(self):
        for directory, dirs, files in os.walk(self.directory):
            if any(Path(directory, name).is_symlink() for name in dirs + files):
                raise ValueError('Staged changes contain symbolic links; not published.')
        if work_reuse.tree_digest(str(self.original)) != self.before:
            raise ValueError('Workspace changed during validation; staged changes were not published.')
        os.replace(self.original, self.backup)
        try:
            os.replace(self.directory, self.original)
        except BaseException:
            os.replace(self.backup, self.original)
            raise
        self._restore_git_pointer()
        # Preserve the previous workspace for recovery rather than deleting it.
        return str(self.backup)


def cleanup(root, keep_previous=10, max_age_s=86400):
    """Remove old failed stages and excess previous workspaces. Best effort."""
    import time
    root = Path(root)
    if not root.is_dir():
        return
    now = time.time()
    stages = sorted((p for p in root.glob('stage-*') if p.is_dir()), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in stages:
        try:
            if now - path.stat().st_mtime > max_age_s:
                shutil.rmtree(path, ignore_errors=True)
                (root / (path.name + '.repair.json')).unlink(missing_ok=True)
        except OSError:
            pass
    previous = sorted((p for p in root.glob('previous-*') if p.is_dir()), key=lambda p: p.stat().st_mtime, reverse=True)
    for index, path in enumerate(previous):
        try:
            if index >= keep_previous or now - path.stat().st_mtime > max_age_s:
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            pass
