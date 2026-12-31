"""Acceptance-validation interface between chain cards and the board service.

Implements JUNE-180: a chain card may only transition to ``done`` via the
board service when a valid acceptance record exists proving it met its bar.
Without one the API layer must return HTTP 422 and never mutate the card.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

HTTP_UNPROCESSABLE = 422
HTTP_OK = 200

REQUIRED_EVIDENCE_KEYS = ("evidence_url", "met_bar", "recorded_at")


class AcceptanceValidationError(ValueError):
    """Raised when a card cannot prove it met its acceptance bar."""

    def __init__(self, errors: List[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors

    def to_response(self) -> Dict[str, Any]:
        return {"status": HTTP_UNPROCESSABLE, "error": "acceptance_bar_unmet",
                "detail": self.errors}


def validate_acceptance_record(record: Optional[Dict[str, Any]]) -> List[str]:
    """Return a list of validation failures for the acceptance record."""
    if record is None:
        return ["no acceptance record exists for this card"]
    if not isinstance(record, dict):
        return ["acceptance record must be an object"]
    errors: List[str] = []
    for key in REQUIRED_EVIDENCE_KEYS:
        value = record.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            errors.append(f"acceptance record missing field: {key}")
    if record.get("met_bar") is not True:
        errors.append("acceptance record does not assert the bar was met")
    return errors


def transition_card_status(card: Dict[str, Any], new_status: str,
                           acceptance_record: Optional[Dict[str, Any]] = None
                           ) -> Dict[str, Any]:
    """Board-service gate for card status transitions.

    Any transition is allowed EXCEPT to ``done``, which requires a valid
    acceptance record. There is no bypass: a card without recorded evidence
    stays unchanged and the caller receives a 422-shaped response.
    """
    if new_status != "done":
        card["status"] = new_status
        return {"status": HTTP_OK, "card": card}
    errors = validate_acceptance_record(acceptance_record)
    if errors:
        raise AcceptanceValidationError(errors)
    card["status"] = "done"
    card["acceptance"] = dict(acceptance_record or {})
    return {"status": HTTP_OK, "card": card}
