"""Tests for the closure guard rail (issue JUNE-179)."""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from acceptance_guard import check_closure  # noqa: E402

BAR = {
    "required_criteria": ["tests ship with change"],
    "required_checks": ["flake8", "pytest"],
}
GOOD = {
    "status": "resolved",
    "criteria_met": {"tests ship with change": True},
    "checks_passed": ["flake8", "pytest"],
}


def test_allows_closure_meeting_the_bar():
    assert check_closure(GOOD, BAR) == {
        "allowed": True,
        "reason": "all acceptance criteria and checks satisfied",
    }


def test_rejects_missing_check():
    ev = dict(GOOD, checks_passed=["flake8"])
    decision = check_closure(ev, BAR)
    assert decision["allowed"] is False
    assert "check not green: pytest" in decision["reason"]


def test_rejects_unmet_criterion():
    ev = dict(GOOD, criteria_met={"tests ship with change": False})
    decision = check_closure(ev, BAR)
    assert decision["allowed"] is False
    assert "criterion not met" in decision["reason"]


def test_rejects_missing_bar_and_evidence():
    assert check_closure(None, BAR)["allowed"] is False
    assert check_closure(GOOD, None)["allowed"] is False
    assert check_closure(GOOD, {})["allowed"] is False


def test_non_terminal_status_is_not_a_closure():
    decision = check_closure(dict(GOOD, status="in_progress"), BAR)
    assert decision["allowed"] is True


def test_missing_evidence_fields_rejected():
    decision = check_closure({"status": "resolved"}, BAR)
    assert decision["allowed"] is False
    decision2 = check_closure({}, BAR)
    assert decision2["allowed"] is False
