"""Square settlement webhook parsing and observatory lot ledger.

Carried fixes from the 2026-12-29 live defect and the task-47610 /
task-47625 review record:

* HMAC signature verification materializes the digest with
  ``.digest()`` before base64 encoding; calling ``b64encode`` on the
  HMAC object itself raised ``TypeError``.
* Malformed settlement payloads raise ``ValueError`` for every shape,
  including ``amount_money`` present but null, and booleans are
  rejected wherever an int is required.
* Settlement application consults reserve windows, is idempotent
  ledger-globally on ``settlement_id``, runs every rejection check
  before mutating state, nets refunds against already-refunded
  amounts, and normalizes timestamps to UTC.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Tuple


def verify_square_signature(
    signing_key: bytes | str,
    payload: bytes,
    signature: str,
) -> bool:
    """Return True when *signature* matches HMAC-SHA256 of *payload*.

    Square signs webhooks with HMAC-SHA256 and base64-encodes the
    digest. The digest must be materialized with ``.digest()`` before
    base64 encoding.
    """
    if isinstance(signing_key, str):
        signing_key = signing_key.encode("utf-8")
    if not isinstance(signature, str):
        raise ValueError("signature must be a base64 string")
    mac = hmac.new(signing_key, payload, hashlib.sha256)
    expected = base64.b64encode(mac.digest()).decode("ascii")
    return hmac.compare_digest(expected, signature)


def _require_mapping(value: object, label: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be an object")
    return value


def _require_str(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _require_int(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{label} must be an integer")
    return value


def _parse_timestamp(value: object, label: str) -> datetime:
    _require_str(value, label)
    assert isinstance(value, str)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{label} is not an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


@dataclass(frozen=True)
class Settlement:
    """A parsed Square settlement event."""

    settlement_id: str
    status: str
    amount: int
    currency: str
    occurred_at: datetime


def parse_settlement_payload(raw: bytes) -> Settlement:
    """Validate a Square settlement webhook body.

    Raises ``ValueError`` for every malformed shape, including
    ``amount_money`` present but null and booleans where an int is
    required.
    """
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("payload is not valid JSON") from exc
    data = _require_mapping(payload, "payload")
    data = _require_mapping(data.get("data"), "data")
    obj = _require_mapping(data.get("object"), "data.object")
    settlement = _require_mapping(
        obj.get("settlement"), "data.object.settlement"
    )
    settlement_id = _require_str(settlement.get("id"), "settlement.id")
    status = _require_str(settlement.get("status"), "settlement.status")
    money = _require_mapping(
        settlement.get("amount_money"), "amount_money"
    )
    amount = _require_int(money.get("amount"), "amount_money.amount")
    currency = _require_str(money.get("currency"), "amount_money.currency")
    occurred_at = _parse_timestamp(
        settlement.get("occurred_at"), "settlement.occurred_at"
    )
    return Settlement(
        settlement_id=settlement_id,
        status=status,
        amount=amount,
        currency=currency,
        occurred_at=occurred_at,
    )


def _ensure_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


@dataclass(frozen=True)
class ReserveWindow:
    """A UTC interval during which settlements are held, not applied."""

    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        start = _ensure_utc(self.start)
        end = _ensure_utc(self.end)
        object.__setattr__(self, "start", start)
        object.__setattr__(self, "end", end)
        if start >= end:
            raise ValueError("reserve window start must precede end")

    def contains(self, moment: datetime) -> bool:
        moment = _ensure_utc(moment)
        return self.start <= moment < self.end


@dataclass
class LotLedger:
    """Lot balances with ledger-global settlement idempotency."""

    lots: Dict[str, int] = field(default_factory=dict)
    reserve_windows: List[ReserveWindow] = field(default_factory=list)
    applied: Dict[str, Tuple[str, Settlement]] = field(
        default_factory=dict
    )
    held: Dict[str, Tuple[str, Settlement]] = field(default_factory=dict)
    refunded: Dict[str, int] = field(default_factory=dict)

    def add_lot(self, lot_id: str, balance: int) -> None:
        _require_str(lot_id, "lot_id")
        _require_int(balance, "balance")
        self.lots[lot_id] = balance

    def add_reserve_window(self, window: ReserveWindow) -> None:
        self.reserve_windows.append(window)

    def _check_rejections(self, settlement: Settlement, lot_id: str) -> None:
        """Run every rejection check before any state mutation."""
        _require_str(lot_id, "lot_id")
        if lot_id not in self.lots:
            raise ValueError(f"unknown lot: {lot_id}")
        _require_int(settlement.amount, "settlement.amount")
        if settlement.amount <= 0:
            raise ValueError("settlement.amount must be positive")

    def apply_settlement(self, settlement: Settlement, lot_id: str) -> str:
        """Apply or hold a settlement. Returns applied/held/duplicate.

        Idempotency is keyed ledger-globally on ``settlement_id``: the
        same settlement id cannot be applied to a second lot.
        """
        self._check_rejections(settlement, lot_id)
        if settlement.settlement_id in self.applied:
            return "duplicate"
        if settlement.settlement_id in self.held:
            return "duplicate"
        for window in self.reserve_windows:
            if window.contains(settlement.occurred_at):
                self.held[settlement.settlement_id] = (lot_id, settlement)
                return "held"
        self.applied[settlement.settlement_id] = (lot_id, settlement)
        self.lots[lot_id] += settlement.amount
        return "applied"

    def release_held(self, settlement_id: str) -> str:
        """Release a held settlement so it is applied to its lot."""
        _require_str(settlement_id, "settlement_id")
        if settlement_id in self.applied:
            raise ValueError(
                f"settlement {settlement_id} was already applied"
            )
        if settlement_id not in self.held:
            raise ValueError(f"no held settlement {settlement_id}")
        lot_id, settlement = self.held.pop(settlement_id)
        self.applied[settlement_id] = (lot_id, settlement)
        self.lots[lot_id] += settlement.amount
        return "applied"

    def refund(self, lot_id: str, settlement_id: str, amount: int) -> int:
        """Net a refund against the already-refunded amount.

        Returns the running total refunded for the settlement. Raises
        ``ValueError`` before mutating state when the refund exceeds
        the not-yet-refunded remainder.
        """
        self._check_rejections_for_refund(lot_id, settlement_id, amount)
        applied_entry = self.applied[settlement_id]
        if applied_entry[0] != lot_id:
            raise ValueError(
                f"settlement {settlement_id} was applied to "
                f"{applied_entry[0]}, not {lot_id}"
            )
        already = self.refunded.get(settlement_id, 0)
        remainder = applied_entry[1].amount - already
        if amount > remainder:
            raise ValueError(
                f"refund exceeds remainder {remainder} for "
                f"settlement {settlement_id}"
            )
        self.lots[lot_id] -= amount
        self.refunded[settlement_id] = already + amount
        return already + amount

    def _check_rejections_for_refund(
        self, lot_id: str, settlement_id: str, amount: int
    ) -> None:
        _require_str(lot_id, "lot_id")
        _require_str(settlement_id, "settlement_id")
        _require_int(amount, "refund amount")
        if amount <= 0:
            raise ValueError("refund amount must be positive")
        if lot_id not in self.lots:
            raise ValueError(f"unknown lot: {lot_id}")
        if settlement_id not in self.applied:
            raise ValueError(
                f"settlement {settlement_id} is not applied "
                "(held or unknown)"
            )


def build_signature(signing_key: bytes, payload: bytes) -> str:
    """Compute the expected Square signature (helper for senders/tests)."""
    mac = hmac.new(signing_key, payload, hashlib.sha256)
    return base64.b64encode(mac.digest()).decode("ascii")
