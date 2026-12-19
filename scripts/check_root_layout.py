#!/usr/bin/env python3
"""Keep pytest collection anchored at world/.

The repository root must never carry a conftest.py. A root conftest is
sandbox-specific machinery (agents/code_workspaces.py writes one that
collect_ignore_globs the world tree, because in a staged sandbox the tests
live at the root). Poured into the real repo, it un-collects every
world/tests file: task-40055's delivery did exactly that and PR #45's gate
died with pytest exit 5 -- "collected 0 items" in 0.02s, no error text to
search (closed 2026-12-14). This check turns that failure class into one
readable line instead of a mystery exit code.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    found = sorted(path.name for path in ROOT.glob('conftest.py'))
    if found:
        print('Root layout check failed:')
        for name in found:
            print(f'- {name} must not exist at the repository root: a root '
                  'conftest is sandbox machinery and un-collects '
                  'world/tests (see pytest.ini testpaths; sandbox-shaped '
                  'helpers stay in the sandbox, PR #45/task-40055).')
        return 1
    print('Root layout check passed.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
