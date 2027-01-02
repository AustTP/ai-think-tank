"""Task-pointer writes for village dispatch.

The dispatch wedge (issue #174): assigned cards sat at frozen attempts
while every agent's task pointer stayed empty, and only a restart's boot
reconcile cleared the wedge. This module makes the pointer write part of
the dispatch path itself so an assignment lands its pointer immediately,
without waiting for a restart.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

PointerDict = Dict[str, Any]


class DispatchPointerStore:
    """Atomic, restart-free task-pointer store keyed by agent id."""

    def __init__(self, store_path: Path) -> None:
        self._path = Path(store_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> Dict[str, PointerDict]:
        if not self._path.exists():
            return {}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def _atomic_write(self, pointers: Dict[str, PointerDict]) -> None:
        handle = tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=str(self._path.parent),
            delete=False,
        )
        try:
            json.dump(pointers, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            handle.close()
        os.replace(handle.name, self._path)

    def read(self, agent_id: str) -> Optional[PointerDict]:
        return self._load().get(agent_id)

    def write(self, agent_id: str, card_id: str, attempt: int) -> PointerDict:
        pointers = self._load()
        pointer = {"card_id": card_id, "attempt": int(attempt)}
        pointers[agent_id] = pointer
        self._atomic_write(pointers)
        return dict(pointer)

    def clear(self, agent_id: str) -> bool:
        pointers = self._load()
        if agent_id not in pointers:
            return False
        del pointers[agent_id]
        self._atomic_write(pointers)
        return True

    def ensure_recorded(
        self,
        agent_id: str,
        card_id: str,
        attempt: int,
    ) -> PointerDict:
        """Boot-reconcile semantics at dispatch time.

        If the assignment has no pointer (the wedge), write one now so no
        restart is needed. If a pointer already exists for the same card,
        keep it instead of resetting its attempt counter.
        """
        existing = self.read(agent_id)
        if existing and existing.get("card_id") == card_id:
            return existing
        return self.write(agent_id, card_id, attempt)
