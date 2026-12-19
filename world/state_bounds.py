"""Bound the hot state blob without dropping history.

Terminal task cards move to an append-only archive list. Settled mail
(delivered or read) beyond a per-mailbox cap moves to a mail archive.
Unread, undelivered mail is never touched, and open cards keep their
exact shape.
"""

from __future__ import annotations

from typing import Any, Dict, List, Set

TERMINAL_STATUSES = frozenset({"done", "closed", "rejected", "cancelled"})

Record = Dict[str, Any]


def is_terminal(card: Record) -> bool:
    """Return True when a task card is in a terminal status."""
    return str(card.get("status", "")).lower() in TERMINAL_STATUSES


def archive_terminal_cards(
    cards: List[Record],
    archive: List[Record],
) -> List[Record]:
    """Move terminal cards into ``archive``; return the open cards unchanged."""
    open_cards: List[Record] = []
    for card in cards:
        if is_terminal(card):
            archive.append(card)
        else:
            open_cards.append(card)
    return open_cards


def is_settled(message: Record) -> bool:
    """Return True when mail has been delivered or read."""
    return bool(message.get("delivered", False) or message.get("read", False))


def bound_mailbox(
    messages: List[Record],
    archive: List[Record],
    cap: int,
) -> List[Record]:
    """Keep at most ``cap`` settled messages in the hot mailbox.

    Unsettled messages always stay. Overflow settled messages, oldest
    first, move to ``archive`` in their original order.
    """
    if cap < 0:
        raise ValueError("cap must be non-negative")
    settled = [message for message in messages if is_settled(message)]
    overflow = max(0, len(settled) - cap)
    to_archive: Set[int] = {id(message) for message in settled[:overflow]}
    kept: List[Record] = []
    for message in messages:
        if id(message) in to_archive:
            archive.append(message)
        else:
            kept.append(message)
    return kept
