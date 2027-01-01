"""Tests for DEV-550 classify-first issue close handling."""

import pytest

from world.issue_close_handler import (
    DEFAULT_ROUTES,
    Classification,
    CloseRefused,
    IssueCloseHandler,
    classify_trigger,
)


def test_classify_prefers_labels() -> None:
    result = classify_trigger({"labels": ["bug"], "title": "How to?"})
    assert result == Classification("bug", 1.0)


def test_classify_title_question_mark() -> None:
    assert classify_trigger({"title": "Does this exist?"}).category == "question"


def test_classify_title_feature_keyword() -> None:
    assert classify_trigger({"title": "Add enhancement"}).category == "feature"


def test_classify_unclassifiable_returns_none() -> None:
    assert classify_trigger({"title": "random noise"}) is None


def test_route_for_unknown_category() -> None:
    assert IssueCloseHandler().route_for("spike") is None


def test_successful_close_audits_and_routes() -> None:
    log = []
    handler = IssueCloseHandler(audit_log=log)
    outcome = handler.close({"issue": "#10", "labels": ["bug"]})
    assert outcome.routed_to == DEFAULT_ROUTES["bug"]
    assert len(log) == 1
    assert log[0].outcome == "closed"
    assert log[0].routed_to == "triage-bugs"


def test_unclassifiable_close_is_refused_and_audited() -> None:
    log = []
    handler = IssueCloseHandler(audit_log=log)
    with pytest.raises(CloseRefused):
        handler.close({"issue": "#11", "title": "nonsense"})
    assert log[0].outcome == "refused"
    assert log[0].category is None


def test_unrouted_close_is_refused_and_audited() -> None:
    log = []
    handler = IssueCloseHandler(routes={"bug": "team-x"}, audit_log=log)
    with pytest.raises(CloseRefused):
        handler.close({"issue": "#12", "title": "How to do it?"})
    assert log[0].outcome == "refused"
    assert log[0].category == "question"
    assert log[0].routed_to is None


def test_audit_log_snapshot_is_isolated() -> None:
    handler = IssueCloseHandler()
    before = handler.audit_log()
    handler.close({"issue": "#13", "labels": ["feature"]})
    assert before == []
    assert len(handler.audit_log()) == 1
