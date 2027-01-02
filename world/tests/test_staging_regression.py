"""Tests for the staging-only contract regression runner."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from world.staging_regression import (  # noqa: E402
    CheckResult,
    LiveContractGuardError,
    RegressionReport,
    require_staging_host,
    run_contract_regressions,
)


def test_accepts_explicit_staging_host() -> None:
    host = require_staging_host("https://api.staging.internal")
    assert host == "api.staging.internal"


def test_rejects_production_host() -> None:
    with pytest.raises(LiveContractGuardError):
        require_staging_host("https://api.example.com")


def test_rejects_staging_only_as_substring() -> None:
    with pytest.raises(LiveContractGuardError):
        require_staging_host("https://staginghost.example.com")


def test_rejects_empty_url_and_bad_scheme() -> None:
    with pytest.raises(LiveContractGuardError):
        require_staging_host("")
    with pytest.raises(LiveContractGuardError):
        require_staging_host("ftp://staging.internal")


def test_check_results_recorded() -> None:
    def good(base_url: str) -> None:
        assert base_url.startswith("https://staging")

    def bad(base_url: str) -> None:
        raise AssertionError("contract drifted")

    report = run_contract_regressions(
        "https://staging.internal", [good, bad]
    )
    assert isinstance(report, RegressionReport)
    assert report.ok is False
    assert [r.name for r in report.failures] == ["bad"]
    assert [r.name for r in report.results if r.passed] == ["good"]


def test_report_requires_results() -> None:
    empty = RegressionReport(base_url="https://staging.internal")
    assert empty.ok is False
    assert empty.failures == []


def test_check_result_defaults() -> None:
    result = CheckResult(name="probe", passed=True)
    assert result.detail == ""
