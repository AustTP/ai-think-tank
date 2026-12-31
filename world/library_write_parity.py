"""Library write parity contract for DEV-533 / BEN-231 (DEV-541).

Every worker lane whose toolbelt advertises ``search_library`` must also
expose a bounded write path. This module encodes the precise contract:

* the lane must advertise a write tool next to ``search_library``;
* every write must be bounded (size, count) and path-constrained;
* the existing ``library_write_tool`` path guard is preserved, never
  weakened: writes outside the library root, absolute paths, and
  ``..`` escapes are refused outright.
"""

from __future__ import annotations

import posixpath

MAX_WRITE_BYTES = 64 * 1024
MAX_WRITES_PER_SESSION = 5
REQUIRED_WRITE_TOOL = "library_write_tool"


class WriteRejected(Exception):
    """Raised when a proposed library write violates the contract."""


def _normalize_relative(path: str) -> str:
    """Return a normalized library-relative path or raise WriteRejected."""
    if not path or not isinstance(path, str):
        raise WriteRejected("path must be a non-empty string")
    if path.startswith("/") or path.startswith("\\"):
        raise WriteRejected("absolute paths are refused")
    if "\\" in path or "\x00" in path:
        raise WriteRejected("backslashes and NUL bytes are refused")
    normalized = posixpath.normpath(path)
    if normalized.startswith("..") or "/../" in normalized:
        raise WriteRejected("path escapes the library root")
    if normalized in (".", ""):
        raise WriteRejected("path must name a file")
    return normalized


def validate_lane_toolbelt(toolbelt: list[str]) -> bool:
    """True iff a lane advertising search_library also has a write tool."""
    if "search_library" in toolbelt:
        return REQUIRED_WRITE_TOOL in toolbelt
    return True


def bounded_write(path: str, content: str, writes_used: int) -> str:
    """Validate one bounded library write; return the normalized path."""
    if writes_used >= MAX_WRITES_PER_SESSION:
        raise WriteRejected("session write budget exhausted")
    normalized = _normalize_relative(path)
    payload = content.encode("utf-8")
    if len(payload) > MAX_WRITE_BYTES:
        raise WriteRejected("write exceeds MAX_WRITE_BYTES")
    return normalized
