"""Owner veto link generation and pending-closure cancellation.

Implements the DEV-551 follow-up: when the tank prepares to close a
zombie PR card, the owner gets a signed veto link. If the owner vetoes,
any pending closure on the card is cancelled before it can execute.
"""
from __future__ import annotations

import hashlib
import hmac
from typing import Any, Dict, Optional

_LINK_TEMPLATE = "{base}/veto/{card_id}?sig={sig}"
_ACTIVE_STATES = frozenset({"pending", "scheduled"})


def _signature(card_id: str, secret: str) -> str:
    """Deterministic, short-lived-style signature for a card veto link."""
    return hmac.new(
        secret.encode("utf-8"),
        card_id.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def build_owner_veto_link(
    base_url: str, card_id: str, secret: str
) -> str:
    """Return the owner-facing veto link for ``card_id``.

    The secret is never embedded in or logged with the link; only the
    resulting signature travels on the URL.
    """
    if not base_url or not card_id or not secret:
        raise ValueError("base_url, card_id and secret are required")
    sig = _signature(card_id, secret)
    return _LINK_TEMPLATE.format(base=base_url.rstrip("/"), card_id=card_id, sig=sig)


def verify_owner_veto_token(
    card_id: str, secret: str, provided_sig: Optional[str]
) -> bool:
    """Constant-time check of a veto link signature."""
    if not provided_sig:
        return False
    return hmac.compare_digest(_signature(card_id, secret), provided_sig)


def cancel_pending_closure(
    closure: Dict[str, Any], vetoed_by: str, reason: str
) -> Dict[str, Any]:
    """Cancel a pending closure because the owner vetoed it.

    Returns a new record; the input dict is left untouched. Raises
    ``ValueError`` when the closure is not in a cancellable state so a
    veto can never resurrect an already-executed closure.
    """
    if not vetoed_by or not reason:
        raise ValueError("vetoed_by and reason are required")
    state = closure.get("state")
    if state not in _ACTIVE_STATES:
        raise ValueError(f"closure is not pending (state={state!r})")
    cancelled: Dict[str, Any] = dict(closure)
    cancelled["state"] = "veto_cancelled"
    cancelled["pending"] = False
    cancelled["vetoed_by"] = vetoed_by
    cancelled["veto_reason"] = reason
    return cancelled
