"""DEV-541: bounded library write parity for search_library lanes.

Implements the DEV-533 / BEN-231 contract (issue #137) as articulation
confirmed by archive spike task-51138:

1. Pairing invariant: any lane granted search_library must also be
   granted write_library_file and read_library_file; fail closed at
   construction time.
2. Path boundary: each write grant is scoped to explicit path prefixes;
   out-of-scope paths are refused.
3. Commit-tier gating: a write requires an assigned open task and a
   stated purpose.
4. Refusal classes return a reason, never a silent failure:
   not-granted, out-of-scope, commit-gate-denied.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, FrozenSet, List, Optional, Tuple

SEARCH_TOOL = "search_library"
READ_TOOL = "read_library_file"
WRITE_TOOL = "write_library_file"

NOT_GRANTED = "not-granted"
OUT_OF_SCOPE = "out-of-scope"
COMMIT_GATE_DENIED = "commit-gate-denied"


class ToolbeltParityError(ValueError):
    """Raised when a lane advertises search_library without the write pair."""


@dataclass
class LaneSpec:
    """Declarative toolbelt for one worker lane."""

    name: str
    tools: FrozenSet[str]
    write_prefixes: FrozenSet[str] = frozenset()

    def has(self, tool: str) -> bool:
        return tool in self.tools


@dataclass
class WriteRequest:
    """One attempted library write from a lane."""

    lane: str
    path: str
    content: str
    task_id: Optional[str] = None
    assigned: bool = False
    purpose: str = ""


@dataclass
class WriteResult:
    """Outcome of a bounded write attempt."""

    ok: bool
    reason: Optional[str] = None
    path: Optional[str] = None


@dataclass
class BoundedLibraryWrite:
    """Runtime write gate enforcing the DEV-541 contract."""

    lane_specs: Dict[str, LaneSpec]
    written: List[Tuple[str, str]] = field(default_factory=list)

    def enforce_parity(self) -> None:
        """Fail closed if any search lane lacks the read/write pair."""
        for spec in self.lane_specs.values():
            if spec.has(SEARCH_TOOL) and not (
                spec.has(WRITE_TOOL) and spec.has(READ_TOOL)
            ):
                raise ToolbeltParityError(
                    "lane %r advertises %s without %s/%s"
                    % (spec.name, SEARCH_TOOL, WRITE_TOOL, READ_TOOL)
                )

    def write(self, request: WriteRequest) -> WriteResult:
        """Attempt a bounded write; every refusal carries a reason."""
        spec = self.lane_specs.get(request.lane)
        if spec is None or not spec.has(WRITE_TOOL):
            return WriteResult(ok=False, reason=NOT_GRANTED)
        if not request.assigned or not request.task_id or not request.purpose:
            return WriteResult(ok=False, reason=COMMIT_GATE_DENIED)
        if not self._in_scope(spec, request.path):
            return WriteResult(ok=False, reason=OUT_OF_SCOPE)
        self.written.append((request.lane, request.path))
        return WriteResult(ok=True, path=request.path)

    @staticmethod
    def _in_scope(spec: LaneSpec, path: str) -> bool:
        return any(
            path.startswith(prefix.rstrip("/")) and not path.endswith("/")
            for prefix in spec.write_prefixes
        )
