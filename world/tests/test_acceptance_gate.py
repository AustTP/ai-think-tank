"""Tests for the JUNE-180 acceptance-validation gate."""
import pytest

from world.acceptance_gate import (AcceptanceValidationError, HTTP_OK,
                                   transition_card_status)


def test_non_done_transitions_need_no_record():
    card = {"id": "c1", "status": "open"}
    resp = transition_card_status(card, "in_progress", None)
    assert resp["status"] == HTTP_OK
    assert card["status"] == "in_progress"


def test_done_without_record_is_rejected_422():
    card = {"id": "c2", "status": "in_progress"}
    with pytest.raises(AcceptanceValidationError) as exc:
        transition_card_status(card, "done", None)
    assert exc.value.to_response()["status"] == 422
    assert card["status"] == "in_progress"


def test_done_with_empty_record_is_rejected():
    card = {"id": "c3", "status": "in_progress"}
    with pytest.raises(AcceptanceValidationError):
        transition_card_status(card, "done", {})
    assert card["status"] == "in_progress"


def test_done_with_unmet_bar_is_rejected():
    record = {"evidence_url": "http://x", "met_bar": False,
              "recorded_at": "2026-01-01"}
    with pytest.raises(AcceptanceValidationError):
        transition_card_status({"id": "c4"}, "done", record)


def test_done_with_valid_record_succeeds():
    card = {"id": "c5", "status": "in_progress"}
    record = {"evidence_url": "http://x/proof", "met_bar": True,
              "recorded_at": "2026-01-01T00:00:00Z"}
    resp = transition_card_status(card, "done", record)
    assert resp["status"] == HTTP_OK
    assert card["status"] == "done"
    assert card["acceptance"] == record


def test_validation_error_carries_detail_list():
    err = AcceptanceValidationError(["a", "b"])
    assert err.errors == ["a", "b"]
    assert "a; b" in str(err)
