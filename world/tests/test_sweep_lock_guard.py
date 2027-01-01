"""Regression tests for the DEV-560 stale_accepted_flagged sweep wedge."""

from world.sweep_lock_guard import (
    LEGITIMATE,
    STILL_LIVE,
    WEDGE_INDUCED,
    Contract,
    LockWedge,
    classify_contract,
    run_stale_accepted_sweep,
)

WEDGE = LockWedge(start=3960.0, end=4380.0)  # 01:07-01:33 window


def _dev550_through_554() -> list:
    """The five live contracts the wedge auto-closed, with mirrors."""
    keys = ["DEV-550", "DEV-551", "DEV-552", "DEV-553", "DEV-554"]
    return [
        Contract(
            key=key,
            state="live",
            closed_at=4100.0,
            live_at_wedge_start=True,
        )
        for key in keys
    ]


def test_wedge_induced_closes_are_excluded() -> None:
    """DEV-550..554 survive the sweep during the lock wedge."""
    contracts = _dev550_through_554()
    mirrors = {c.key: c.key + "-GH" for c in contracts}
    report = run_stale_accepted_sweep(contracts, [WEDGE], mirrors)
    assert report.wedge_excluded == [c.key for c in contracts]
    assert report.closed == []
    assert report.live_skipped == []


def test_legitimately_stale_contract_is_still_closed() -> None:
    """A contract closed outside the wedge is swept as before."""
    stale = Contract(
        key="DEV-400",
        state="accepted_flagged",
        closed_at=1000.0,
        live_at_wedge_start=False,
    )
    report = run_stale_accepted_sweep([stale], [WEDGE], {"DEV-400": "GH-400"})
    assert report.closed == ["DEV-400", "GH-400"]
    assert report.wedge_excluded == []


def test_still_live_contract_is_skipped() -> None:
    """A live contract with no close timestamp is never touched."""
    live = Contract(key="DEV-600", state="live", closed_at=None)
    assert classify_contract(live, [WEDGE]) == STILL_LIVE
    report = run_stale_accepted_sweep([live], [WEDGE])
    assert report.live_skipped == ["DEV-600"]
    assert report.closed == []


def test_close_inside_wedge_without_live_start_is_legitimate() -> None:
    """A wedge-window close only counts if the contract was live at start."""
    contract = Contract(
        key="DEV-700",
        state="accepted_flagged",
        closed_at=4000.0,
        live_at_wedge_start=False,
    )
    assert classify_contract(contract, [WEDGE]) == LEGITIMATE


def test_close_outside_all_wedges_is_legitimate() -> None:
    contract = Contract(
        key="DEV-701",
        state="accepted_flagged",
        closed_at=4381.0,
        live_at_wedge_start=True,
    )
    assert classify_contract(contract, [WEDGE]) == LEGITIMATE


def test_wedge_window_boundaries_are_inclusive() -> None:
    inside_start = Contract(
        key="A", state="live", closed_at=3960.0, live_at_wedge_start=True
    )
    inside_end = Contract(
        key="B", state="live", closed_at=4380.0, live_at_wedge_start=True
    )
    assert classify_contract(inside_start, [WEDGE]) == WEDGE_INDUCED
    assert classify_contract(inside_end, [WEDGE]) == WEDGE_INDUCED


def test_report_defaults_are_fresh_per_sweep() -> None:
    first = run_stale_accepted_sweep([], [])
    second = run_stale_accepted_sweep([], [])
    assert first.closed == []
    assert second.closed is not first.closed
