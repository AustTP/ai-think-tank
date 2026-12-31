"""Tests for the DEV-541 bounded library write contract."""

import pytest

from world.library_write_parity import (
    BoundedLibraryWrite,
    LaneSpec,
    NOT_GRANTED,
    OUT_OF_SCOPE,
    ToolbeltParityError,
    WRITE_TOOL,
    WriteRequest,
)


def make_lane():
    return LaneSpec(
        name="ben",
        tools=frozenset({"search_library", WRITE_TOOL, "read_library_file"}),
        write_prefixes=frozenset({"archive/", "analysis/"}),
    )


def make_gate():
    return BoundedLibraryWrite({"ben": make_lane()})


def test_parity_passes_for_paired_lane():
    gate = make_gate()
    gate.enforce_parity()


def test_parity_fails_closed_for_search_only_lane():
    unpaired = LaneSpec(name="lone", tools=frozenset({"search_library"}))
    with pytest.raises(ToolbeltParityError):
        BoundedLibraryWrite({"lone": unpaired}).enforce_parity()


def test_write_succeeds_within_scope():
    result = make_gate().write(
        WriteRequest(
            lane="ben",
            path="archive/task-123-report.md",
            content="hello",
            task_id="task-123",
            assigned=True,
            purpose="file report",
        )
    )
    assert result.ok and result.path == "archive/task-123-report.md"


def test_write_refused_out_of_scope_path():
    gate = make_gate()
    result = gate.write(
        WriteRequest(
            lane="ben",
            path="other/lane/file.md",
            content="hello",
            task_id="task-123",
            assigned=True,
            purpose="file report",
        )
    )
    assert not result.ok and result.reason == OUT_OF_SCOPE


def test_write_refused_without_commit_gate():
    result = make_gate().write(
        WriteRequest(lane="ben", path="archive/x.md", content="hi")
    )
    assert not result.ok and result.reason == "commit-gate-denied"


def test_write_refused_when_tool_not_granted():
    bare = LaneSpec(name="bare", tools=frozenset({"read_library_file"}))
    result = BoundedLibraryWrite({"bare": bare}).write(
        WriteRequest(
            lane="bare",
            path="archive/x.md",
            content="hi",
            task_id="t",
            assigned=True,
            purpose="p",
        )
    )
    assert not result.ok and result.reason == NOT_GRANTED


def test_scope_rejects_directory_only_match():
    spec = make_lane()
    assert not BoundedLibraryWrite._in_scope(spec, "archive/")
