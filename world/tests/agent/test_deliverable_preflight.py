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


# DEV-565 integration gate: a brand-new engine module with no call-site
# outside itself and its own tests is dead code the moment it merges
# (live 2027-01-01: merged pivot_guard.py / sweep_safeguard.py were
# referenced only by their own tests).

def _make_tree(tmpdir, files):
    root = str(tmpdir)
    for rel, body in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'wb') as fh:
            fh.write(body)
    return root


def test_unwired_new_module_is_refused(tmp_path):
    original = _make_tree(tmp_path / 'orig', {'world/serve.py': b'x = 1\n'})
    work = _make_tree(tmp_path / 'work', {
        'world/serve.py': b'x = 1\n',
        'world/glep.py': b'def run():\n    return 1\n',
        'world/tests/test_glep.py': b'import glep\n',
    })
    before = content._tree_manifest(original)
    after = content._tree_manifest(work)
    problem = content._deliverable_problem(before, after,
                                           original_dir=original,
                                           candidate_dir=work)
    assert problem and 'no call-site' in problem and 'world/glep.py' in problem


def test_wired_new_module_passes(tmp_path):
    original = _make_tree(tmp_path / 'orig', {'world/serve.py': b'x = 1\n'})
    work = _make_tree(tmp_path / 'work', {
        'world/serve.py': b'import glep\nx = glep.run()\n',
        'world/glep.py': b'def run():\n    return 1\n',
        'world/tests/test_glep.py': b'import glep\n',
    })
    before = content._tree_manifest(original)
    after = content._tree_manifest(work)
    assert content._deliverable_problem(before, after,
                                        original_dir=original,
                                        candidate_dir=work) is None


def test_sibling_new_module_wiring_counts(tmp_path):
    original = _make_tree(tmp_path / 'orig', {'world/serve.py': b'x = 1\n'})
    work = _make_tree(tmp_path / 'work', {
        'world/serve.py': b'import glep_cli\nx = glep_cli.main()\n',
        'world/glep.py': b'def run():\n    return 1\n',
        'world/glep_cli.py': b'import glep\n\n\ndef main():\n'
                             b'    return glep.run()\n',
        'world/tests/test_glep.py': b'import glep\n',
    })
    before = content._tree_manifest(original)
    after = content._tree_manifest(work)
    assert content._deliverable_problem(before, after,
                                        original_dir=original,
                                        candidate_dir=work) is None


def test_wiring_deferred_marker_passes(tmp_path):
    original = _make_tree(tmp_path / 'orig', {'world/serve.py': b'x = 1\n'})
    work = _make_tree(tmp_path / 'work', {
        'world/serve.py': b'x = 1\n',
        'world/glep.py': b'# wiring-deferred: card 2 wires the endpoint\n'
                         b'def run():\n    return 1\n',
        'world/tests/test_glep.py': b'import glep\n',
    })
    before = content._tree_manifest(original)
    after = content._tree_manifest(work)
    assert content._deliverable_problem(before, after,
                                        original_dir=original,
                                        candidate_dir=work) is None


def test_new_test_file_alone_never_flagged(tmp_path):
    original = _make_tree(tmp_path / 'orig', {'world/serve.py': b'x = 1\n'})
    work = _make_tree(tmp_path / 'work', {
        'world/serve.py': b'x = 1\n',
        'world/tests/test_serve_extra.py': b'import serve\n',
    })
    before = content._tree_manifest(original)
    after = content._tree_manifest(work)
    assert content._deliverable_problem(before, after,
                                        original_dir=original,
                                        candidate_dir=work) is None


def test_modified_existing_module_still_passes(tmp_path):
    original = _make_tree(tmp_path / 'orig', {'world/serve.py': b'x = 1\n'})
    work = _make_tree(tmp_path / 'work', {'world/serve.py': b'x = 2\n'})
    before = content._tree_manifest(original)
    after = content._tree_manifest(work)
    assert content._deliverable_problem(before, after,
                                        original_dir=original,
                                        candidate_dir=work) is None
