"""Sweep guard for stale_accepted_flagged issue-contract sweeps.

DEV-560 regression fix: during the 01:07-01:33 window a state-lock wedge
auto-closed five live issue contracts (DEV-550..554) and their GitHub
mirrors. The sweep treated "closed while flagged stale_accepted" as proof
of staleness without checking *why* the contract closed. This module
classifies each candidate before closing:

- A contract that was LIVE at the start of a state-lock wedge window and
  whose close falls inside that window is a wedge-induced close, not a
  legitimate staleness signal. It is excluded from the sweep and reported.
- A contract that is still live is never closed by this sweep.
- Only contracts that are already closed outside any wedge window (or
  closed while the contract was not live) count as legitimately stale.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Sequence


LIVE_STATES = frozenset({"live", "open", "in_progress"})
WEDGE_INDUCED = "wedge_induced"
LEGITIMATE = "legitimate"
STILL_LIVE = "still_live"


@dataclass(frozen=True)
class Contract:
    """An issue contract with its lifecycle timestamps."""

    key: str
    state: str
    closed_at: float | None = None
    live_at_wedge_start: bool = False


@dataclass(frozen=True)
class LockWedge:
    """A state-lock wedge window during which closes are untrustworthy."""

    start: float
    end: float

    def contains(self, timestamp: float) -> bool:
        return self.start <= timestamp <= self.end


@dataclass
class SweepReport:
    """Outcome of one sweep pass, split by classification."""

    closed: List[str] = field(default_factory=list)
    wedge_excluded: List[str] = field(default_factory=list)
    live_skipped: List[str] = field(default_factory=list)


def classify_contract(
    contract: Contract, wedges: Sequence[LockWedge]
) -> str:
    """Classify one contract against the known lock-wedge windows.

    Returns WEDGE_INDUCED when the contract was live at a wedge start and
    closed inside that wedge window, STILL_LIVE when it has no close at
    all and is currently in a live state, and LEGITIMATE otherwise.
    """
    if contract.state in LIVE_STATES and contract.closed_at is None:
        return STILL_LIVE
    if contract.closed_at is not None and contract.live_at_wedge_start:
        for wedge in wedges:
            if wedge.contains(contract.closed_at):
                return WEDGE_INDUCED
    return LEGITIMATE


def run_stale_accepted_sweep(
    contracts: Sequence[Contract],
    wedges: Sequence[LockWedge],
    mirror_close: Dict[str, str] | None = None,
) -> SweepReport:
    """Run the sweep, closing only legitimately stale contracts.

    ``mirror_close`` maps contract keys to mirror identifiers that must be
    closed together with the contract. Wedge-induced and still-live
    contracts are never closed and never mirrored.
    """
    report = SweepReport()
    mirrors = mirror_close or {}
    for contract in contracts:
        verdict = classify_contract(contract, wedges)
        if verdict == WEDGE_INDUCED:
            report.wedge_excluded.append(contract.key)
        elif verdict == STILL_LIVE:
            report.live_skipped.append(contract.key)
        else:
            report.closed.append(contract.key)
            if contract.key in mirrors:
                report.closed.append(mirrors[contract.key])
    return report
