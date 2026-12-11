"""A coding turn must publish a real change: no empty tree, no deletion-only
tree. This is the guard that catches an agent deleting its own deliverable."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import content  # noqa: E402


def _manifest(files):
    import hashlib
    return {path: hashlib.sha256(body).hexdigest() for path, body in files.items()}


def test_added_or_modified_file_is_a_deliverable():
    before = _manifest({'a.py': b'one', 'b.py': b'two'})
    after = _manifest({'a.py': b'one changed', 'b.py': b'two'})
    assert content._deliverable_problem(before, after) is None


def test_empty_change_is_refused():
    before = _manifest({'a.py': b'one'})
    assert 'empty' in content._deliverable_problem(before, dict(before))


def test_deletion_only_change_is_refused():
    before = _manifest({'feedback.html': b'page', 'b.py': b'two'})
    after = _manifest({'b.py': b'two'})
    problem = content._deliverable_problem(before, after)
    assert problem and 'deletes' in problem and 'feedback.html' in problem


def test_top_level_test_tree_is_refused():
    # Live 2026-12-11: fix cards kept writing tests/ at the repo root
    # (tests/test_health_main.py, task-39701); the repo has no top-level
    # tests tree and CI runs only the world/ suites, so those files were
    # dead on arrival.
    before = _manifest({'world/serve.py': b'one'})
    after = _manifest({'world/serve.py': b'one changed',
                       'tests/test_health_main.py': b'test'})
    problem = content._deliverable_problem(before, after)
    assert problem and 'tracked tree' in problem \
        and 'tests/test_health_main.py' in problem


def test_root_module_change_still_allowed():
    # health.py and the config files are tracked at the root: a change to
    # a root-level file (no directory) is not a layout violation.
    before = _manifest({'health.py': b'one'})
    after = _manifest({'health.py': b'one changed'})
    assert content._deliverable_problem(before, after) is None


def test_tracked_trees_are_allowed():
    before = _manifest({})
    after = _manifest({'world/tests/core/test_x.py': b'test',
                       'docs/notes.md': b'doc',
                       'scripts/check.py': b'script'})
    assert content._deliverable_problem(before, after) is None
