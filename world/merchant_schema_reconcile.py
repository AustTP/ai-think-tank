"""Reconcile merchant console UI components with the current schema.

The merchant console renders components (tables, forms, cards) whose
declared field bindings must match the columns the merchant schema
actually exposes.  This module performs that reconciliation:
it compares a component manifest against a schema definition and
reports every binding that would break at render time.

Both sides are plain data structures so the check can run in CI with
no database or network access:

    schema:   {"columns": {"name": {"type": "string", "required": True}, ...}}
    manifest: {"components": [{"name": ..., "fields": [{"name": ..., "binding": ...}], ...}]}
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Issue:
    """One unresolvable binding between a component and the schema."""

    component: str
    field: str
    binding: str
    reason: str

    def as_dict(self) -> dict[str, str]:
        return {
            "component": self.component,
            "field": self.field,
            "binding": self.binding,
            "reason": self.reason,
        }


@dataclass
class ReconciliationReport:
    """Result of reconciling a manifest against a schema."""

    checked: int = 0
    issues: list[Issue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues

    def as_dict(self) -> dict[str, Any]:
        return {
            "checked": self.checked,
            "ok": self.ok,
            "issues": [issue.as_dict() for issue in self.issues],
        }


def _columns(schema: dict[str, Any]) -> dict[str, Any]:
    columns = schema.get("columns")
    if not isinstance(columns, dict):
        raise ValueError("schema must define a 'columns' mapping")
    return columns


def _binding_column(binding: str) -> str:
    """Reduce a binding path like 'merchant.address.city' to 'address'."""
    return binding.split(".", 1)[0]


def reconcile(manifest: dict[str, Any], schema: dict[str, Any]) -> ReconciliationReport:
    """Check every component field binding against the schema columns."""
    columns = _columns(schema)
    components = manifest.get("components")
    if not isinstance(components, list):
        raise ValueError("manifest must define a 'components' list")

    report = ReconciliationReport()
    for component in components:
        name = str(component.get("name") or "<unnamed>")
        fields = component.get("fields") or []
        if not isinstance(fields, list):
            report.issues.append(
                Issue(name, "*", "*", "fields must be a list")
            )
            continue
        for fld in fields:
            report.checked += 1
            binding = str(fld.get("binding") or "")
            label = str(fld.get("name") or "<unnamed>")
            if not binding:
                report.issues.append(
                    Issue(name, label, binding, "missing binding")
                )
                continue
            column = _binding_column(binding)
            if column not in columns:
                report.issues.append(
                    Issue(name, label, binding, f"unknown column '{column}'")
                )
    return report


def reconcile_or_fail(manifest: dict[str, Any], schema: dict[str, Any]) -> ReconciliationReport:
    """Reconcile and raise if any binding is unresolvable."""
    report = reconcile(manifest, schema)
    if not report.ok:
        reasons = "; ".join(
            f"{i.component}.{i.field}: {i.reason}" for i in report.issues
        )
        raise ValueError(f"schema reconciliation failed: {reasons}")
    return report
