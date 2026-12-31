"""Replan guard: stale cards must not be re-staffed once terminal.

DEV-540 contract: ``_sm_replan_stale_work`` must not create or re-activate
staff assignments for cards whose status is resolved, superseded, or
otherwise no longer actionable.
"""

from __future__ import annotations

TERMINAL_STATUSES = frozenset(
    {"resolved", "superseded", "done", "closed", "cancelled"}
)


def is_not_actionable(card: dict) -> bool:
    """Return True when a card's status makes it terminal/unstappable."""
    status = str(card.get("status", "")).strip().lower()
    return status in TERMINAL_STATUSES


def guard_replan(card: dict) -> bool:
    """Return True if re-staffing this stale card is allowed."""
    return not is_not_actionable(card)
