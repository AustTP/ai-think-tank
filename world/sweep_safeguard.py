"""Sweep close-gate that prevents closing live issue contracts during lock wedges.

Fix for DEV-560: the 01:07-01:33 stale_accepted_flagged sweep closed five live
issue contracts (DEV-550..554) and their GH mirrors because a state-lock wedge
had auto-closed them. The sweep now classifies before closing: while a lock
wedge is active nothing is closed, and outside a wedge only non-live
accepted-flagged contracts are closed.
"""

from __future__ import annotations

from typing import Any, Mapping

LIVE_STATES = frozenset({"open", "assigned", "active", "in_progress"})
ACCEPTED_FLAGGED_STATE = "accepted_flagged"


def is_lock_wedge_active(sweep_state: Mapping[str, Any]) -> bool:
    """Return True when the sweep state records an active state-lock wedge."""
    return bool(sweep_state.get("lock_wedge_active", False))


def contract_is_live(contract: Mapping[str, Any]) -> bool:
    """Return True when the contract is in a live (non-terminal) state."""
    return str(contract.get("status", "")).lower() in LIVE_STATES


def sweep_should_close(
    contract: Mapping[str, Any], sweep_state: Mapping[str, Any]
) -> bool:
    """Decide whether the sweep may close a single contract.

    Classification happens before any close action:

    * while a lock wedge is active the sweep closes nothing, because any
      auto-close during a wedge is a wedge side effect, not a legitimate
      staleness decision (the DEV-550..554 failure mode);
    * outside a wedge, only accepted-flagged contracts that are not live
      are closed; live contracts never auto-close.
    """
    if is_lock_wedge_active(sweep_state):
        return False
    if contract_is_live(contract):
        return False
    return str(contract.get("status", "")).lower() == ACCEPTED_FLAGGED_STATE


def run_sweep(
    contracts: list[Mapping[str, Any]], sweep_state: Mapping[str, Any]
) -> list[str]:
    """Return the ids of contracts the sweep closes under the current state."""
    return [
        str(contract["id"])
        for contract in contracts
        if sweep_should_close(contract, sweep_state)
    ]
