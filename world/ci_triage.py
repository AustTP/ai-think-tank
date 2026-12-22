"""Triage helpers for GitHub Actions CI run failures.

Small, dependency-free module so a CI-failure card can record the
run outcome, short SHA, and a one-line summary without scraping the
Actions web UI.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class RunRecord:
    """Minimal snapshot of a GitHub Actions run."""

    run_id: int
    head_sha: str
    conclusion: str
    html_url: Optional[str] = None


def is_failure(record: RunRecord) -> bool:
    """Return True when the run concluded as a failure."""
    return record.conclusion == "failure"


def short_sha(record: RunRecord, length: int = 7) -> str:
    """Return the short form of the run's head SHA."""
    if length <= 0:
        raise ValueError("length must be positive")
    return record.head_sha[:length]


def summarize(record: RunRecord) -> str:
    """Return a one-line human summary of the run outcome."""
    sha = short_sha(record)
    conclusion = record.conclusion or "unknown"
    return f"CI run {record.run_id} on {sha}: {conclusion}"
