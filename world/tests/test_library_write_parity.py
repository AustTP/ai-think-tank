"""Tests for the DEV-541 library write parity contract."""

import pytest

from world.library_write_parity import (
    MAX_WRITES_PER_SESSION,
    REQUIRED_WRITE_TOOL,
    WriteRejected,
    bounded_write,
    validate_lane_toolbelt,
)


def test_search_lane_without_write_tool_fails_parity():
    assert not validate_lane_toolbelt(["search_library"])
    assert validate_lane_toolbelt(["search_library", REQUIRED_WRITE_TOOL])


def test_lane_without_search_needs_no_write_tool():
    assert validate_lane_toolbelt(["read_pulse"])


def test_bounded_write_accepts_relative_path():
    assert bounded_write("archive/notes.md", "hello", 0) == "archive/notes.md"


@pytest.mark.parametrize("bad", [
    "/etc/passwd",
    "../escape.md",
    "a/../../escape.md",
    "a\\b.md",
    "",
    ".",
])
def test_bounded_write_rejects_escapes(bad):
    with pytest.raises(WriteRejected):
        bounded_write(bad, "x", 0)


def test_bounded_write_rejects_budget_exhaustion():
    with pytest.raises(WriteRejected):
        bounded_write("ok.md", "x", MAX_WRITES_PER_SESSION)


def test_bounded_write_rejects_oversize():
    with pytest.raises(WriteRejected):
        bounded_write("ok.md", "x" * (64 * 1024 + 1), 0)
