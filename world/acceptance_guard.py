"""Guard rail preventing task closure below the acceptance bar.

Issue JUNE-179: a scrum-master agent could close a card whose work
evidence did not meet the card's acceptance criteria. This module is
the gate: ``check_closure`` returns a decision the closure path must
obey before any card can reach a terminal status.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

TERMINAL_STATUSES = frozenset({"resolved", "closed", "done", "completed"})


def check_closure(
    evidence: Optional[Dict[str, Any]],
    acceptance_bar: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Decide whether a card may be closed.

    ``evidence`` describes what the closer is claiming:
      - ``status``: the target status (must be terminal to be gated).
      - ``deliverable_path``: path of a real written artifact (optional).
      - ``checks_passed``: list of quality-pipeline checks that ran green.
      - ``criteria_met``: dict of acceptance criterion -> bool.

    ``acceptance_bar`` describes the bar:
      - ``required_criteria``: list of criterion names that must be met.
      - ``required_checks``: list of pipeline checks that must have passed.

    Returns ``{"allowed": bool, "reason": str}``. Never raises on bad
    input; missing bar or evidence is a rejection, not a crash.
    """
    if not isinstance(acceptance_bar, dict) or not acceptance_bar:
        return {"allowed": False, "reason": "no acceptance bar defined"}
    if not isinstance(evidence, dict) or not evidence:
        return {"allowed": False, "reason": "no closure evidence provided"}

    status = str(evidence.get("status", "")).strip().lower()
    if status and status not in TERMINAL_STATUSES:
        return {"allowed": True, "reason": f"non-terminal status {status!r} is not a closure"}

    missing: List[str] = []
    for criterion in acceptance_bar.get("required_criteria", []):
        met = evidence.get("criteria_met", {})
        if not (isinstance(met, dict) and met.get(criterion) is True):
            missing.append(f"criterion not met: {criterion}")
    for check in acceptance_bar.get("required_checks", []):
        passed = evidence.get("checks_passed", [])
        if not (isinstance(passed, list) and check in passed):
            missing.append(f"check not green: {check}")

    if missing:
        return {"allowed": False, "reason": "; ".join(missing)}
    return {"allowed": True, "reason": "all acceptance criteria and checks satisfied"}
