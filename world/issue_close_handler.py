"""DEV-550: triggered issue close with classify-first ordering.

Ordering contract for every close attempt:

1. classify the trigger payload first,
2. refuse the close when classification is missing or unrouted,
3. route the classified issue to the owning team,
4. record a card-level audit entry for the attempt.

A close is never performed on an unclassifiable or unrouted trigger;
the refusal itself is audited instead.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

Classifier = Callable[[Dict[str, object]], Optional["Classification"]]


@dataclass(frozen=True)
class Classification:
    """Outcome of classifying a close trigger."""

    category: str
    confidence: float


@dataclass(frozen=True)
class AuditRecord:
    """Card-level audit entry for one close attempt."""

    issue: str
    outcome: str
    category: Optional[str]
    routed_to: Optional[str]
    detail: str


@dataclass(frozen=True)
class CloseOutcome:
    """Successful result of a classified close attempt."""

    issue: str
    category: str
    routed_to: str


class CloseRefused(RuntimeError):
    """Raised when a close attempt is refused before side effects."""


DEFAULT_ROUTES: Dict[str, str] = {
    "bug": "triage-bugs",
    "feature": "triage-features",
    "question": "triage-support",
}

_TITLE_HINTS: tuple = (
    (("bug", "regression"), "bug"),
    (("feature", "enhancement"), "feature"),
    (("question", "how to"), "question"),
)


def classify_trigger(payload: Dict[str, object]) -> Optional[Classification]:
    """Classify a trigger payload by labels first, then title keywords.

    Returns ``None`` when the payload cannot be classified.
    """
    labels = payload.get("labels")
    if isinstance(labels, (list, tuple, set)):
        for label in labels:
            text = str(label).strip().lower()
            if text in DEFAULT_ROUTES:
                return Classification(text, 1.0)
    title = str(payload.get("title", ""))
    lowered = title.lower()
    if "?" in title:
        return Classification("question", 0.6)
    for keywords, category in _TITLE_HINTS:
        if any(keyword in lowered for keyword in keywords):
            return Classification(category, 0.6)
    return None


class IssueCloseHandler:
    """Close issues only after a usable classification and route exist."""

    def __init__(
        self,
        routes: Optional[Dict[str, str]] = None,
        classifier: Optional[Classifier] = None,
        audit_log: Optional[List[AuditRecord]] = None,
    ) -> None:
        self._routes: Dict[str, str] = dict(routes) if routes is not None else dict(DEFAULT_ROUTES)
        self._classifier: Classifier = classifier or classify_trigger
        self._audit_log: List[AuditRecord] = audit_log if audit_log is not None else []

    def audit_log(self) -> List[AuditRecord]:
        """Return the audit entries recorded so far."""
        return list(self._audit_log)

    def route_for(self, category: str) -> Optional[str]:
        """Resolve the owning team for a classification category."""
        return self._routes.get(category)

    def _audit(self, issue: str, outcome: str, category: Optional[str],
              routed_to: Optional[str], detail: str) -> AuditRecord:
        record = AuditRecord(issue, outcome, category, routed_to, detail)
        self._audit_log.append(record)
        return record

    def close(self, payload: Dict[str, object]) -> CloseOutcome:
        """Classify first, then route, audit, and only then close."""
        issue = str(payload.get("issue", payload.get("title", "unknown")))
        classification = self._classifier(payload)
        if classification is None:
            self._audit(issue, "refused", None, None, "unclassifiable trigger")
            raise CloseRefused("close refused: trigger could not be classified")
        category = classification.category
        routed_to = self.route_for(category)
        if routed_to is None:
            self._audit(issue, "refused", category, None,
                        "no owning team for category " + category)
            raise CloseRefused("close refused: no owning team for " + category)
        self._audit(issue, "closed", category, routed_to,
                    "classified " + category + " then routed to " + routed_to)
        return CloseOutcome(issue, category, routed_to)
