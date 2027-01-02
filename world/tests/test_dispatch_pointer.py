"""Tests for the restart-free dispatch task-pointer store."""

from pathlib import Path
from typing import Iterator
from contextlib import contextmanager

try:
    from world.dispatch_pointer import DispatchPointerStore
except ImportError:
    from dispatch_pointer import DispatchPointerStore


@contextmanager
def store(tmp_path: Path) -> Iterator[DispatchPointerStore]:
    yield DispatchPointerStore(tmp_path / "pointers.json")


def test_write_then_read_roundtrip(tmp_path):
    with store(tmp_path) as pointer_store:
        written = pointer_store.write("agent-1", "card-9", 3)
        assert written == {"card_id": "card-9", "attempt": 3}
        assert pointer_store.read("agent-1") == {
            "card_id": "card-9",
            "attempt": 3,
        }


def test_assignment_without_pointer_gets_recorded(tmp_path):
    with store(tmp_path) as pointer_store:
        pointer = pointer_store.ensure_recorded("agent-1", "card-9", 1)
        assert pointer["card_id"] == "card-9"
        assert pointer_store.read("agent-1") is not None


def test_existing_pointer_for_same_card_is_preserved(tmp_path):
    with store(tmp_path) as pointer_store:
        pointer_store.write("agent-1", "card-9", 7)
        pointer = pointer_store.ensure_recorded("agent-1", "card-9", 1)
        assert pointer == {"card_id": "card-9", "attempt": 7}


def test_reassignment_overwrites_pointer(tmp_path):
    with store(tmp_path) as pointer_store:
        pointer_store.write("agent-1", "card-9", 1)
        pointer_store.ensure_recorded("agent-1", "card-42", 1)
        assert pointer_store.read("agent-1")["card_id"] == "card-42"


def test_clear_removes_only_target_agent(tmp_path):
    with store(tmp_path) as pointer_store:
        pointer_store.write("a", "c1", 1)
        pointer_store.write("b", "c2", 1)
        assert pointer_store.clear("a") is True
        assert pointer_store.read("a") is None
        assert pointer_store.read("b") == {"card_id": "c2", "attempt": 1}
        assert pointer_store.clear("a") is False


def test_corrupt_store_reads_as_empty_then_recovers(tmp_path):
    path = tmp_path / "pointers.json"
    path.write_text("not json", encoding="utf-8")
    pointer_store = DispatchPointerStore(path)
    assert pointer_store.read("agent-1") is None
    pointer_store.write("agent-1", "card-1", 1)
    assert pointer_store.read("agent-1") == {
        "card_id": "card-1",
        "attempt": 1,
    }


def test_dispatch_wedge_clears_without_restart(tmp_path):
    """Simulate issue #174: frozen attempts + empty pointer at dispatch.

    ensure_recorded() must land a pointer for the assignment immediately
    so no boot reconcile (restart) is required to clear the wedge.
    """
    with store(tmp_path) as pointer_store:
        assert pointer_store.read("agent-1") is None
        pointer_store.ensure_recorded("agent-1", "card-174", 4)
        landed = pointer_store.read("agent-1")
        assert landed is not None
        assert landed["card_id"] == "card-174"
        assert landed["attempt"] == 4
        assert pointer_store.ensure_recorded("agent-1", "card-174", 4) == landed
