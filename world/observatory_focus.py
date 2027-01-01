"""Observatory focus tracking for the weak trailing grade directive.

Card task-52506: CI gate on main @ 7b58904 failed (premise verified by
archive/1798821820611-spike-task-52501.md); next work focuses on the
observatory's weak trailing grade (1.8/10). This module captures the
verified state and the scoped follow-up items so they are queryable
without re-reading the spike archive.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class CiRunFact:
    """A verified fact about a CI gate run on main."""

    commit: str
    conclusion: str
    run_url: str
    root_cause_verified: bool

    def __post_init__(self) -> None:
        if not self.commit:
            raise ValueError("commit must be non-empty")
        if self.conclusion not in {"success", "failure"}:
            raise ValueError(
                "conclusion must be 'success' or 'failure', got %r" % self.conclusion
            )
        if not self.run_url.startswith("https://github.com/"):
            raise ValueError("run_url must be a github.com URL")


@dataclass
class ObservatoryFocus:
    """Trailing-grade focus state with the scoped verification items."""

    grade: float
    ci_fact: CiRunFact
    _items: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not 0.0 <= self.grade <= 10.0:
            raise ValueError("grade must be within [0, 10]")

    @property
    def is_weak(self) -> bool:
        return self.grade < 5.0

    @property
    def items(self) -> tuple[str, ...]:
        return tuple(self._items)

    def add_item(self, item: str) -> None:
        item = item.strip()
        if not item:
            raise ValueError("item must be non-empty")
        if item not in self._items:
            self._items.append(item)

    def required_next_work(self) -> tuple[str, ...]:
        """Items still open; root-cause gap blocks the CI line until verified."""
        open_items = list(self._items)
        if self.ci_fact.conclusion == "failure" and not self.ci_fact.root_cause_verified:
            open_items.insert(0, "verify CI root cause")
        return tuple(open_items)


def build_from_spike() -> ObservatoryFocus:
    """Build the current focus from the verified spike findings."""
    focus = ObservatoryFocus(
        grade=1.8,
        ci_fact=CiRunFact(
            commit="7b58904",
            conclusion="failure",
            run_url=(
                "https://github.com/AustTP/ai-think-tank/actions/runs/53166093252"
            ),
            root_cause_verified=False,
        ),
    )
    focus.add_item("verify pivot_filters wiring")
    focus.add_item("land the DEV-554 branch")
    focus.add_item("measure the grade delta")
    focus.add_item("establish what the 1.8/10 grade aggregates")
    focus.add_item("capture task-40779 rejection reasons")
    return focus
