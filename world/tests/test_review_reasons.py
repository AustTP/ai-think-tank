"""Tests for review_reasons reason validation."""
from __future__ import annotations

from world.review_reasons import (
    EMPTY,
    GENERIC,
    INSUFFICIENT,
    SPECIFIC,
    classify,
    validate,
)


def test_empty_reason_is_rejected() -> None:
    assert classify("") == EMPTY
    assert classify("   ") == EMPTY
    assert classify(None) == EMPTY
    ok, problem = validate(None)
    assert not ok
    assert "empty" in problem


def test_action_descriptions_are_generic() -> None:
    for reason in [
        "Filed a review on 'Review: X' (text + visual), queued a fix",
        "queued a fix",
        "LGTM",
        "Nothing actionable found in this pass",
    ]:
        assert classify(reason) == GENERIC, reason
        ok, problem = validate(reason)
        assert not ok
        assert "generic" in problem


def test_short_reason_is_insufficient() -> None:
    reason = "typo in main"
    assert classify(reason) == INSUFFICIENT
    ok, problem = validate(reason)
    assert not ok
    assert "under 40" in problem


def test_specific_reason_passes() -> None:
    reason = (
        "health.py:12 divides by zero when the metrics directory is "
        "empty; reproduce with an empty scratch dir and restart"
    )
    assert classify(reason) == SPECIFIC
    ok, problem = validate(reason)
    assert ok
    assert problem == ""


def test_specific_reason_beats_generic_only_at_boundary() -> None:
    long_specific = (
        "auth token refresh uses a stale expiry check at line 40, so "
        "sessions die early under clock skew"
    )
    assert classify(long_specific) == SPECIFIC
