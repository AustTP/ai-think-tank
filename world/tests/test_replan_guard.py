"""Unit tests for the DEV-540 replan guard state transitions."""

import pytest

from world.replan_guard import guard_replan, is_not_actionable


@pytest.mark.parametrize("status", ["resolved", "superseded"])
def test_terminal_statuses_block_restaff(status: str) -> None:
    card = {"id": "c1", "status": status}
    assert is_not_actionable(card)
    assert not guard_replan(card)


@pytest.mark.parametrize(
    "status", ["open", "in_progress", "stale", "queued", ""]
)
def test_actionable_statuses_allow_restaff(status: str) -> None:
    card = {"id": "c2", "status": status}
    assert not is_not_actionable(card)
    assert guard_replan(card)


def test_status_is_normalized() -> None:
    assert not guard_replan({"status": " RESOLVED "})
    assert guard_replan({"status": "Open"})
