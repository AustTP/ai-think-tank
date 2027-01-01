"""Tests for observatory focus tracking."""
import pytest

from world.observatory_focus import CiRunFact, ObservatoryFocus, build_from_spike


def test_build_from_spike_matches_verified_findings() -> None:
    focus = build_from_spike()
    assert focus.grade == 1.8
    assert focus.is_weak
    assert focus.ci_fact.commit == "7b58904"
    assert focus.ci_fact.conclusion == "failure"
    assert not focus.ci_fact.root_cause_verified
    assert "capture task-40779 rejection reasons" in focus.items


def test_required_next_work_inserts_root_cause_first() -> None:
    focus = build_from_spike()
    assert focus.required_next_work()[0] == "verify CI root cause"


def test_root_cause_verified_drops_first_item() -> None:
    focus = build_from_spike()
    resolved = ObservatoryFocus(
        grade=1.8,
        ci_fact=CiRunFact(
            commit="7b58904",
            conclusion="failure",
            run_url="https://github.com/AustTP/ai-think-tank/actions/runs/53166093252",
            root_cause_verified=True,
        ),
    )
    for item in focus.items:
        resolved.add_item(item)
    assert resolved.required_next_work()[0] == "verify pivot_filters wiring"


def test_add_item_rejects_blank_and_duplicates() -> None:
    focus = build_from_spike()
    with pytest.raises(ValueError):
        focus.add_item("   ")
    before = len(focus.items)
    focus.add_item("verify pivot_filters wiring")
    assert len(focus.items) == before


@pytest.mark.parametrize(
    "bad_grade", [-0.1, 10.1]
)
def test_grade_bounds(bad_grade: float) -> None:
    with pytest.raises(ValueError):
        ObservatoryFocus(
            grade=bad_grade,
            ci_fact=CiRunFact(
                commit="abc",
                conclusion="success",
                run_url="https://github.com/AustTP/ai-think-tank/actions/runs/1",
                root_cause_verified=True,
            ),
        )


def test_ci_fact_validators() -> None:
    with pytest.raises(ValueError):
        CiRunFact(commit="", conclusion="failure", run_url="https://github.com/x/1",
                  root_cause_verified=False)
    with pytest.raises(ValueError):
        CiRunFact(commit="abc", conclusion="flaky", run_url="https://github.com/x/1",
                  root_cause_verified=False)
    with pytest.raises(ValueError):
        CiRunFact(commit="abc", conclusion="failure", run_url="http://example.com",
                  root_cause_verified=False)
