"""Tests for the observatory settlement webhook and lot ledger."""

import base64
import hashlib
import hmac
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from world import observatory_settlement as obs  # noqa: E402

KEY = b"square-signing-key"


def build_body(amount=1500, currency="USD", sid="SETT-1", status="PAID",
               occurred="2026-12-29T12:00:00Z"):
    body = {
        "data": {
            "object": {
                "settlement": {
                    "id": sid,
                    "status": status,
                    "amount_money": {
                        "amount": amount,
                        "currency": currency,
                    },
                    "occurred_at": occurred,
                }
            }
        }
    }
    return json.dumps(body).encode("utf-8")


def make_settlement(sid="SETT-1", amount=1500,
                    occurred="2026-12-29T12:00:00Z"):
    return obs.parse_settlement_payload(
        build_body(sid=sid, amount=amount, occurred=occurred)
    )


def window(start, end):
    return obs.ReserveWindow(start, end)


def make_ledger(balance=10000):
    ledger = obs.LotLedger()
    ledger.add_lot("LOT-A", balance)
    ledger.add_lot("LOT-B", balance)
    return ledger


def make_window_around(moment, minutes=10):
    return window(moment - timedelta(minutes=minutes),
                  moment + timedelta(minutes=minutes))


# --- signature verification -------------------------------------------------

def test_valid_signature_matches():
    payload = b'{"type": "settlement.updated"}'
    mac = hmac.new(KEY, payload, hashlib.sha256)
    expected = base64.b64encode(mac.digest()).decode("ascii")
    assert obs.verify_square_signature(KEY, payload, expected) is True


def test_wrong_key_or_payload_fails():
    payload = b'{"type": "settlement.updated"}'
    good = obs.build_signature(KEY, payload)
    assert obs.verify_square_signature(KEY, payload, good) is True
    assert obs.verify_square_signature(b"other", payload, good) is False
    assert obs.verify_square_signature(KEY, b"tampered", good) is False


def test_str_key_accepted():
    payload = b"payload"
    good = obs.build_signature(KEY, payload)
    assert obs.verify_square_signature("square-signing-key", payload,
                                       good) is True


def test_non_str_signature_raises_value_error():
    try:
        obs.verify_square_signature(KEY, b"x", None)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for None signature")


def test_build_signature_is_digest_before_base64():
    payload = b"payload"
    mac = hmac.new(KEY, payload, hashlib.sha256)
    manual = base64.b64encode(mac.digest()).decode("ascii")
    assert obs.build_signature(KEY, payload) == manual


# --- payload parsing --------------------------------------------------------

def test_parse_valid_payload():
    settlement = obs.parse_settlement_payload(build_body())
    assert settlement.settlement_id == "SETT-1"
    assert settlement.amount == 1500
    assert settlement.currency == "USD"
    assert settlement.status == "PAID"
    assert settlement.occurred_at.tzinfo is not None


def test_parse_invalid_json_raises():
    for raw in [b"", b"{", b"not json", b"\xff"]:
        try:
            obs.parse_settlement_payload(raw)
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError for %r" % raw)


def test_parse_non_dict_payload_raises():
    for raw in [b"[]", b'"str"', b"null", b"123"]:
        try:
            obs.parse_settlement_payload(raw)
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError for %r" % raw)


def test_parse_missing_levels_raise():
    cases = [
        b"{}",
        json.dumps({"data": {}}).encode(),
        json.dumps({"data": {"object": {}}}).encode(),
        json.dumps({"data": {"object": {"settlement": {}}}}).encode(),
    ]
    for raw in cases:
        try:
            obs.parse_settlement_payload(raw)
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError for %r" % raw)


def test_parse_amount_money_null_raises():
    body = {
        "data": {"object": {"settlement": {
            "id": "S", "status": "PAID", "amount_money": None,
            "occurred_at": "2026-12-29T12:00:00Z",
        }}}
    }
    try:
        obs.parse_settlement_payload(json.dumps(body).encode())
    except ValueError as exc:
        assert "amount_money" in str(exc)
    else:
        raise AssertionError("expected ValueError for null amount_money")


def test_parse_amount_money_missing_raises():
    body = {
        "data": {"object": {"settlement": {
            "id": "S", "status": "PAID",
            "occurred_at": "2026-12-29T12:00:00Z",
        }}}
    }
    try:
        obs.parse_settlement_payload(json.dumps(body).encode())
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for missing amount")


def test_parse_amount_bool_raises():
    try:
        obs.parse_settlement_payload(build_body(amount=True))
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for bool amount")


def test_parse_amount_float_raises():
    try:
        obs.parse_settlement_payload(build_body(amount=1.5))
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for float amount")


def test_parse_missing_or_empty_strings_raise():
    try:
        obs.parse_settlement_payload(build_body(sid=""))
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for empty id")
    try:
        obs.parse_settlement_payload(build_body(currency=None))
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for null currency")
    try:
        obs.parse_settlement_payload(build_body(status=None))
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for null status")


def test_parse_bad_timestamp_raises():
    try:
        obs.parse_settlement_payload(build_body(occurred="not-a-time"))
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for bad timestamp")
    try:
        obs.parse_settlement_payload(build_body(occurred=None))
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for null timestamp")


def test_parse_naive_timestamp_normalized_to_utc():
    settlement = obs.parse_settlement_payload(
        build_body(occurred="2026-12-29T12:00:00")
    )
    assert settlement.occurred_at.tzinfo is not None
    assert settlement.occurred_at.utcoffset() == timedelta(0)


def test_parse_z_timestamp_normalized_to_utc():
    settlement = obs.parse_settlement_payload(build_body())
    assert settlement.occurred_at.utcoffset() == timedelta(0)


# --- reserve windows --------------------------------------------------------

def test_window_contains_is_start_inclusive_and_end_exclusive():
    window = make_window_around(datetime(2026, 12, 29, 12, 0,
                                         tzinfo=timezone.utc))
    assert window.contains(datetime(2026, 12, 29, 11, 50,
                                    tzinfo=timezone.utc)) is True
    assert window.contains(datetime(2026, 12, 29, 12, 0,
                                    tzinfo=timezone.utc)) is True
    assert window.contains(datetime(2026, 12, 29, 12, 10,
                                    tzinfo=timezone.utc)) is False


def test_window_normalizes_naive_boundaries_to_utc():
    naive = datetime(2026, 12, 29, 12, 0)
    window = obs.ReserveWindow(naive, naive + timedelta(minutes=5))
    assert window.start.tzinfo is not None
    assert window.end.utcoffset() == timedelta(0)


def test_window_reversed_bounds_raise():
    start = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
    try:
        obs.ReserveWindow(start + timedelta(minutes=5), start)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for reversed window")


def test_window_requires_datetime_boundaries():
    try:
        obs.ReserveWindow("2026-12-29", "2026-12-30")  # type: ignore[arg-type]
    except AttributeError:
        pass
    else:
        raise AssertionError("expected AttributeError for str boundary")


# --- lot ledger: application and idempotency --------------------------------

def test_apply_settlement_increases_lot_balance():
    ledger = make_ledger()
    result = ledger.apply_settlement(make_settlement(), "LOT-A")
    assert result == "applied"
    assert ledger.lots["LOT-A"] == 11500


def test_apply_unknown_lot_raises_and_mutates_nothing():
    ledger = make_ledger()
    try:
        ledger.apply_settlement(make_settlement(), "LOT-Z")
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for unknown lot")
    assert ledger.lots["LOT-A"] == 10000
    assert ledger.applied == {}


def test_apply_negative_or_bool_amount_raises():
    ledger = make_ledger()
    bad = make_settlement()
    object.__setattr__(bad, "amount", -5)
    try:
        ledger.apply_settlement(bad, "LOT-A")
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for negative amount")
    bool_settlement = make_settlement(sid="SETT-BOOL")
    object.__setattr__(bool_settlement, "amount", True)
    try:
        ledger.apply_settlement(bool_settlement, "LOT-A")
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for bool amount")
    assert ledger.lots["LOT-A"] == 10000


def test_idempotency_is_ledger_global_not_per_lot():
    ledger = make_ledger()
    assert ledger.apply_settlement(make_settlement(), "LOT-A") == "applied"
    # Same settlement id against a DIFFERENT lot must be a duplicate.
    result = ledger.apply_settlement(make_settlement(), "LOT-B")
    assert result == "duplicate"
    assert ledger.lots["LOT-A"] == 11500
    assert ledger.lots["LOT-B"] == 10000
    assert len(ledger.applied) == 1


def test_apply_different_settlement_ids_both_apply():
    ledger = make_ledger()
    ledger.apply_settlement(make_settlement(sid="S-1"), "LOT-A")
    ledger.apply_settlement(make_settlement(sid="S-2"), "LOT-A")
    assert ledger.lots["LOT-A"] == 13000
    assert len(ledger.applied) == 2


# --- reserve windows hold settlements ---------------------------------------

def test_settlement_inside_active_window_is_held_not_applied():
    occurred = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
    ledger = make_ledger()
    ledger.add_reserve_window(make_window_around(occurred))
    settlement = make_settlement(
        occurred="2026-12-29T12:00:00+00:00"
    )
    result = ledger.apply_settlement(settlement, "LOT-A")
    assert result == "held"
    assert ledger.lots["LOT-A"] == 10000
    assert "SETT-1" in ledger.held
    assert "SETT-1" not in ledger.applied


def test_settlement_outside_window_is_applied():
    occurred = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
    ledger = make_ledger()
    ledger.add_reserve_window(make_window_around(occurred))
    settlement = make_settlement(
        occurred="2026-12-29T20:00:00+00:00"
    )
    result = ledger.apply_settlement(settlement, "LOT-A")
    assert result == "applied"
    assert ledger.lots["LOT-A"] == 11500


def test_held_settlement_id_blocks_second_application():
    occurred = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
    ledger = make_ledger()
    ledger.add_reserve_window(make_window_around(occurred))
    settlement = make_settlement(
        occurred="2026-12-29T12:00:00+00:00"
    )
    assert ledger.apply_settlement(settlement, "LOT-A") == "held"
    assert ledger.apply_settlement(settlement, "LOT-B") == "duplicate"
    assert ledger.lots["LOT-B"] == 10000


def test_release_held_applies_to_recorded_lot():
    occurred = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
    ledger = make_ledger()
    ledger.add_reserve_window(make_window_around(occurred))
    settlement = make_settlement(
        occurred="2026-12-29T12:00:00+00:00"
    )
    ledger.apply_settlement(settlement, "LOT-B")
    result = ledger.release_held("SETT-1")
    assert result == "applied"
    assert ledger.lots["LOT-B"] == 11500
    assert ledger.held == {}


def test_release_held_rejections_before_mutation():
    ledger = make_ledger()
    ledger.apply_settlement(make_settlement(), "LOT-A")
    before = dict(ledger.lots)
    for sid in ["SETT-1", "UNKNOWN"]:
        try:
            ledger.release_held(sid)
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError for %s" % sid)
    assert ledger.lots == before
    assert ledger.held == {}


# --- refunds ----------------------------------------------------------------

def test_refund_reduces_balance_and_nets_against_refunded():
    ledger = make_ledger()
    ledger.apply_settlement(make_settlement(amount=1500), "LOT-A")
    assert ledger.refund("LOT-A", "SETT-1", 500) == 500
    assert ledger.lots["LOT-A"] == 11000
    assert ledger.refund("LOT-A", "SETT-1", 400) == 900
    assert ledger.lots["LOT-A"] == 10600
    assert ledger.refunded["SETT-1"] == 900


def test_refund_exceeding_remainder_raises_before_mutation():
    ledger = make_ledger()
    ledger.apply_settlement(make_settlement(amount=1500), "LOT-A")
    ledger.refund("LOT-A", "SETT-1", 500)
    before = dict(ledger.lots)
    try:
        ledger.refund("LOT-A", "SETT-1", 1001)
    except ValueError as exc:
        assert "1000" in str(exc)
    else:
        raise AssertionError("expected ValueError for over-refund")
    assert ledger.lots["LOT-A"] == before["LOT-A"]
    assert ledger.refunded["SETT-1"] == 500


def test_refund_rejections_before_mutation():
    ledger = make_ledger()
    ledger.apply_settlement(make_settlement(), "LOT-A")
    before = dict(ledger.lots)
    bad_cases = [
        ("LOT-Z", "SETT-1", 100),      # unknown lot
        ("LOT-A", "UNKNOWN", 100),     # unapplied settlement
        ("LOT-A", "SETT-1", 0),        # non-positive
        ("LOT-A", "SETT-1", -5),
        ("LOT-A", "SETT-1", True),     # bool where int required
    ]
    for lot, sid, amount in bad_cases:
        try:
            ledger.refund(lot, sid, amount)
        except ValueError:
            pass
        else:
            raise AssertionError(
                "expected ValueError for %r" % (bad_cases,)
            )
    assert ledger.lots == before


def test_refund_to_wrong_lot_raises_before_mutation():
    ledger = make_ledger()
    ledger.apply_settlement(make_settlement(), "LOT-A")
    before = dict(ledger.lots)
    try:
        ledger.refund("LOT-B", "SETT-1", 100)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for wrong lot")
    assert ledger.lots["LOT-B"] == before["LOT-B"]


def test_refund_held_settlement_raises():
    occurred = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
    ledger = make_ledger()
    ledger.add_reserve_window(make_window_around(occurred))
    settlement = make_settlement(
        occurred="2026-12-29T12:00:00+00:00"
    )
    ledger.apply_settlement(settlement, "LOT-A")
    before = dict(ledger.lots)
    try:
        ledger.refund("LOT-A", "SETT-1", 100)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for held settlement")
    assert ledger.lots["LOT-A"] == before["LOT-A"]


def test_add_lot_rejects_bad_inputs():
    ledger = obs.LotLedger()
    try:
        ledger.add_lot("", 100)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for empty lot id")
    try:
        ledger.add_lot("LOT-A", True)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for bool balance")
