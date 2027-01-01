"""Tests for world.veto_gate (DEV-551 owner veto link + cancel)."""
from __future__ import annotations

import pytest

from world.veto_gate import (
    build_owner_veto_link,
    cancel_pending_closure,
    verify_owner_veto_token,
)

SECRET = "test-secret-not-a-real-credential"
BASE = "https://tank.example"


def test_link_shape_and_determinism() -> None:
    link = build_owner_veto_link(BASE, "card-1", SECRET)
    again = build_owner_veto_link(BASE + "/", "card-1", SECRET)
    assert link.startswith(BASE + "/veto/card-1?sig=")
    assert SECRET not in link
    assert link == again


def test_link_requires_arguments() -> None:
    with pytest.raises(ValueError):
        build_owner_veto_link("", "card-1", SECRET)


def test_verify_token_roundtrip() -> None:
    link = build_owner_veto_link(BASE, "card-2", SECRET)
    sig = link.split("sig=")[1]
    assert verify_owner_veto_token("card-2", SECRET, sig)
    assert not verify_owner_veto_token("card-2", SECRET, "0" * 64)
    assert not verify_owner_veto_token("card-2", SECRET, None)


def test_cancel_pending_closure() -> None:
    pending = {"card_id": "card-3", "state": "pending", "pending": True}
    out = cancel_pending_closure(pending, "owner", "keep it open")
    assert out["state"] == "veto_cancelled"
    assert out["pending"] is False
    assert out["vetoed_by"] == "owner"
    assert pending["state"] == "pending"


def test_cancel_rejects_non_pending_and_bad_args() -> None:
    done = {"card_id": "card-4", "state": "closed", "pending": False}
    with pytest.raises(ValueError):
        cancel_pending_closure(done, "owner", "too late")
    live = {"card_id": "card-5", "state": "pending"}
    with pytest.raises(ValueError):
        cancel_pending_closure(live, "", "no actor")
