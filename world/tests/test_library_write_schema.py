"""Tests for the bounded library write tool schema (DEV-541)."""

import json

import pytest

from world.library_write_schema import (
    LIBRARY_WRITE_TOOL_SCHEMA,
    MAX_CONTENT_BYTES,
    dump_schema,
    is_bounded_schema,
    lanes_missing_write,
    save_schema_json,
    validate_write_request,
)


def test_schema_is_valid_json_and_closed():
    text = dump_schema()
    assert json.loads(text) == LIBRARY_WRITE_TOOL_SCHEMA
    assert LIBRARY_WRITE_TOOL_SCHEMA["additionalProperties"] is False


def test_schema_is_bounded():
    assert is_bounded_schema()
    assert LIBRARY_WRITE_TOOL_SCHEMA["properties"]["content"]["maxLength"] == MAX_CONTENT_BYTES


def test_valid_request_normalizes():
    out = validate_write_request(
        {"action": "create_only", "path": "notes/x.md", "content": "hi"}
    )
    assert out == {"action": "create_only", "path": "notes/x.md", "content": "hi"}


@pytest.mark.parametrize(
    "bad",
    [
        [],
        {"path": "a"},
        {"action": "overwrite", "path": "a"},
        {"action": "append"},
        {"action": "append", "path": "../escape"},
        {"action": "append", "path": "/abs"},
        {"action": "append", "path": "a", "content": 5},
        {"action": "append", "path": "a", "extra": 1},
    ],
)
def test_invalid_requests_raise(bad):
    with pytest.raises(ValueError):
        validate_write_request(bad)


def test_content_byte_cap_enforced():
    big = {"action": "append", "path": "a", "content": "x" * (MAX_CONTENT_BYTES + 1)}
    with pytest.raises(ValueError):
        validate_write_request(big)


def test_parity_check_finds_gaps():
    toolbelt = {
        "nora": ["search_library"],
        "leo": ["search_library", "write_library"],
        "maya": ["other_tool"],
    }
    assert lanes_missing_write(toolbelt) == ["nora"]


def test_save_schema_json_roundtrip(tmp_path):
    dest = save_schema_json(tmp_path / "schema.json")
    loaded = json.loads(dest.read_text(encoding="utf-8"))
    assert loaded["title"] == "write_library"
