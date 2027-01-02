"""Staging-only regression checks for live contract availability.

The contract sweep must never be re-triggered against production while
validating.  Every check here is gated by :func:`require_staging_host`,
which refuses any base URL whose host is not an explicit staging host.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, List, Sequence
from urllib.parse import urlparse


class LiveContractGuardError(ValueError):
    """Raised when a check is pointed at anything other than staging."""


def require_staging_host(base_url: str) -> str:
    """Return the host of *base_url* if it is a staging host.

    A host counts as staging only when the literal label ``staging`` is
    one of its dot-separated labels (for example ``api.staging.internal``).
    Anything else -- production hosts, random workspaces -- is refused.
    """
    if not base_url:
        raise LiveContractGuardError("empty base URL is not a staging host")
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"}:
        raise LiveContractGuardError(
            f"base URL must use http(s): {base_url!r}"
        )
    host = (parsed.hostname or "").lower()
    labels = [label for label in host.split(".") if label]
    if "staging" not in labels:
        raise LiveContractGuardError(
            f"refusing non-staging host {host!r}; validation is staging-only"
        )
    return host


@dataclass
class CheckResult:
    """Outcome of a single regression check."""

    name: str
    passed: bool
    detail: str = ""


@dataclass
class RegressionReport:
    """Aggregated outcome of a staging regression run."""

    base_url: str
    results: List[CheckResult] = field(default_factory=list)

    @property
    def failures(self) -> List[CheckResult]:
        return [result for result in self.results if not result.passed]

    @property
    def ok(self) -> bool:
        return bool(self.results) and not self.failures


Check = Callable[[str], None]


def run_contract_regressions(
    base_url: str, checks: Sequence[Check]
) -> RegressionReport:
    """Run *checks* against the staging host *base_url*.

    Each check receives the validated base URL and raises on failure.
    The staging guard runs first, so a misconfigured production URL
    aborts the whole run before any check executes.
    """
    host = require_staging_host(base_url)
    report = RegressionReport(base_url=base_url)
    for check in checks:
        name = getattr(check, "__name__", repr(check))
        try:
            check(base_url)
        except Exception as exc:  # reported, never swallowed silently
            report.results.append(
                CheckResult(name=name, passed=False, detail=str(exc))
            )
        else:
            report.results.append(
                CheckResult(name=name, passed=True, detail=f"ok on {host}")
            )
    return report
