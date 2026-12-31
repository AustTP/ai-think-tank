"""Bounded library write tool schema for the shared toolbelt (DEV-541).

Defines the JSON-schema contract every worker lane that advertises
``search_library`` must also expose: a ``write_library`` tool with a
strictly bounded write path (single-file, size-capped, no overwrite
without ``create_only``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

MAX_CONTENT_BYTES = 256 * 1024  # hard cap: 256 KiB per write

LIBRARY_WRITE_TOOL_SCHEMA: Dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "write_library",
    "type": "object",
    "description": (
        "Bounded write path into the Library. Companion tool to "
        "search_library; every lane advertising search_library must "
        "expose this exact contract (DEV-541, contract for "
        "DEV-533 / BEN-231)."
    ),
    "additionalProperties": False,
    "required": ["action", "path"],
    "properties": {
        "action": {
            "type": "string",
            "enum": ["append", "create_only"],
            "description": (
                "append adds to an existing file; create_only refuses if "
                "the target already exists (no overwrite)."
            ),
        },
        "path": {
            "type": "string",
            "pattern": r"^[A-Za-z0-9._/-]+$",
            "maxLength": 512,
            "description": "Library-relative destination path, no traversal.",
        },
        "content": {
            "type": "string",
            "maxLength": MAX_CONTENT_BYTES,
            "description": "UTF-8 text payload, hard-capped at 256 KiB.",
        },
    },
}


def validate_write_request(request: Any) -> Dict[str, Any]:
    """Validate a write request against the schema and bounded rules.

    Returns the normalized request. Raises ``ValueError`` on any
    violation. Bounds enforced here (not just the schema): byte-size cap
    and path-traversal rejection.
    """
    if not isinstance(request, dict):
        raise ValueError("write request must be an object")
    schema = LIBRARY_WRITE_TOOL_SCHEMA
    allowed = set(schema["properties"])
    extra = set(request) - allowed
    if extra:
        raise ValueError("unexpected fields: %s" % ",".join(sorted(extra)))
    missing = set(schema["required"]) - set(request)
    if missing:
        raise ValueError("missing fields: %s" % ",".join(sorted(missing)))

    action = request["action"]
    if action not in ("append", "create_only"):
        raise ValueError("action must be 'append' or 'create_only'")

    path = request["path"]
    if not isinstance(path, str) or not path:
        raise ValueError("path must be a non-empty string")
    if len(path) > schema["properties"]["path"]["maxLength"]:
        raise ValueError("path exceeds maxLength 512")
    if ".." in path or path.startswith("/"):
        raise ValueError("path must be library-relative, no traversal")

    content = request.get("content", "")
    if not isinstance(content, str):
        raise ValueError("content must be a string")
    if len(content.encode("utf-8")) > MAX_CONTENT_BYTES:
        raise ValueError("content exceeds 256 KiB cap")

    return {"action": action, "path": path, "content": content}


def dump_schema(pretty: bool = True) -> str:
    """Serialize the schema as JSON (validated by round-trip load)."""
    text = json.dumps(
        LIBRARY_WRITE_TOOL_SCHEMA, indent=2 if pretty else None, sort_keys=True
    )
    json.loads(text)  # round-trip: guarantees the dumped schema is valid JSON
    return text


def is_bounded_schema() -> bool:
    """True iff the schema is valid, closed, and its caps are finite."""
    schema = LIBRARY_WRITE_TOOL_SCHEMA
    try:
        json.dumps(schema)
    except (TypeError, ValueError):
        return False
    if schema.get("additionalProperties") is not False:
        return False
    content = schema["properties"]["content"]
    return (
        content.get("maxLength") is not None
        and content["maxLength"] == MAX_CONTENT_BYTES
    )


def lanes_missing_write(toolbelt: Dict[str, Any]) -> list[str]:
    """Given toolbelt JSON {lane: [tools]}, list lanes advertising
    search_library but missing write_library (the DEV-541 parity check)."""
    gaps = []
    for lane, tools in toolbelt.items():
        names = set(tools) if isinstance(tools, (list, tuple, set)) else set()
        if "search_library" in names and "write_library" not in names:
            gaps.append(lane)
    return sorted(gaps)


def save_schema_json(destination: Path) -> Path:
    """Persist the schema JSON to a destination inside this workspace."""
    destination.write_text(dump_schema(), encoding="utf-8")
    return destination
