"""Regression tests for the DEV-560 sweep close-gate fix."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from world.sweep_safeguard import (  # noqa: E402
    contract_is_live,
    is_lock_wedge_active,
    run_sweep,
    sweep_should_close,
)


def _wedge_state(wedge: bool) -> dict:
    return {"lock_wedge_active": wedge}


def test_wedge_active_closes_nothing_even_live_contracts():
    contracts = [
        {"id": f"DEV-{n}", "status": "active"} for n in range(550, 555)
    ]
    assert run_sweep(contracts, _wedge_state(True)) == []


def test_wedge_active_blocks_even_accepted_flagged():
    contracts = [
        {"id": "DEV-560", "status": "accepted_flagged"},
        {"id": "DEV-561", "status": "in_progress"},
    ]
    assert run_sweep(contracts, _wedge_state(True)) == []


def test_outside_wedge_live_contracts_survive_sweep():
    contracts = [
        {"id": "DEV-550", "status": "active"},
        {"id": "DEV-551", "status": "in_progress"},
        {"id": "DEV-552", "status": "open"},
        {"id": "DEV-553", "status": "assigned"},
    ]
    assert run_sweep(contracts, _wedge_state(False)) == []


def test_outside_wedge_stale_accepted_flagged_closes_legitimately():
    contracts = [
        {"id": "DEV-499", "status": "accepted_flagged"},
        {"id": "DEV-500", "status": "closed"},
    ]
    assert run_sweep(contracts, _wedge_state(False)) == ["DEV-499"]


def test_sweep_should_close_unknown_status_is_false():
    assert sweep_should_close(
        {"id": "DEV-1", "status": "weird"}, _wedge_state(False)
    ) is False


def test_is_lock_wedge_active_defaults_false():
    assert is_lock_wedge_active({}) is False
    assert is_lock_wedge_active({"lock_wedge_active": True}) is True


def test_contract_is_live_case_insensitive_and_unknown_false():
    assert contract_is_live({"status": "ACTIVE"}) is True
    assert contract_is_live({"status": "In_Progress"}) is True
    assert contract_is_live({"status": "closed"}) is False
    assert contract_is_live({}) is False
