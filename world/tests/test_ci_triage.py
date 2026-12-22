"""Tests for world.ci_triage triage helpers."""

import pytest

from world.ci_triage import RunRecord, is_failure, short_sha, summarize


def make_record(**overrides):
    defaults = {
        "run_id": 50931624697,
        "head_sha": "156a053abcde",
        "conclusion": "failure",
    }
    defaults.update(overrides)
    return RunRecord(**defaults)


def test_is_failure_true_for_failure():
    assert is_failure(make_record()) is True


def test_is_failure_false_for_success():
    assert is_failure(make_record(conclusion="success")) is False


def test_short_sha_default_length():
    assert short_sha(make_record()) == "156a053"


def test_short_sha_custom_length():
    assert short_sha(make_record(), length=9) == "156a053ab"


def test_short_sha_rejects_nonpositive_length():
    with pytest.raises(ValueError):
        short_sha(make_record(), length=0)


def test_summarize_failure():
    assert summarize(make_record()) == "CI run 50931624697 on 156a053: failure"


def test_summarize_success():
    record = make_record(conclusion="success")
    assert summarize(record) == "CI run 50931624697 on 156a053: success"


def test_summarize_missing_conclusion_is_unknown():
    record = make_record(conclusion="")
    assert summarize(record) == "CI run 50931624697 on 156a053: unknown"
