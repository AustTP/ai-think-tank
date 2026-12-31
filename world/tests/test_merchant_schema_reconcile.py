"""Tests for merchant console / schema reconciliation."""

import pytest

from world.merchant_schema_reconcile import reconcile, reconcile_or_fail

SCHEMA = {
    "columns": {
        "merchant_id": {"type": "string", "required": True},
        "name": {"type": "string", "required": True},
        "address": {"type": "object", "required": False},
        "token_balance": {"type": "integer", "required": False},
    }
}

GOOD_MANIFEST = {
    "components": [
        {
            "name": "merchant_table",
            "fields": [
                {"name": "id", "binding": "merchant_id"},
                {"name": "display", "binding": "name"},
                {"name": "city", "binding": "address.city"},
            ],
        }
    ]
}


def test_clean_manifest_reports_ok():
    report = reconcile(GOOD_MANIFEST, SCHEMA)
    assert report.ok is True
    assert report.checked == 3
    assert report.as_dict()["issues"] == []


def test_unknown_column_is_reported():
    manifest = {
        "components": [
            {
                "name": "mint_form",
                "fields": [{"name": "qty", "binding": "mint_quantity"}],
            }
        ]
    }
    report = reconcile(manifest, SCHEMA)
    assert not report.ok
    issue = report.issues[0]
    assert issue.component == "mint_form"
    assert issue.reason == "unknown column 'mint_quantity'"


def test_missing_binding_is_reported():
    manifest = {
        "components": [
            {"name": "card", "fields": [{"name": "x", "binding": ""}]}
        ]
    }
    report = reconcile(manifest, SCHEMA)
    assert not report.ok
    assert report.issues[0].reason == "missing binding"


def test_non_list_fields_reported_as_issue():
    manifest = {"components": [{"name": "card", "fields": "oops"}]}
    report = reconcile(manifest, SCHEMA)
    assert not report.ok
    assert report.issues[0].field == "*"


def test_bad_manifest_shape_raises():
    with pytest.raises(ValueError):
        reconcile({"components": None}, SCHEMA)


def test_bad_schema_shape_raises():
    with pytest.raises(ValueError):
        reconcile(GOOD_MANIFEST, {"no_columns": True})


def test_reconcile_or_fail_passes_clean_manifest():
    report = reconcile_or_fail(GOOD_MANIFEST, SCHEMA)
    assert report.ok


def test_reconcile_or_fail_raises_on_issues():
    bad = {
        "components": [
            {"name": "c", "fields": [{"name": "f", "binding": "ghost"}]}
        ]
    }
    with pytest.raises(ValueError, match="reconciliation failed"):
        reconcile_or_fail(bad, SCHEMA)
