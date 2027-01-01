"""Mechanical validation of peer-review rejection reasons.

A review that sends work back must name the specific defect.  Generic
statements such as "queued a fix" or "filed a review" describe the
reviewer's own actions, not the problem, and give the fixer nothing to
act on.  This module encodes that rule so the pipeline can reject such
reasons instead of bouncing them to a human every time.
"""
from __future__ import annotations

import re

GENERIC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bqueued a fix\b", re.IGNORECASE),
    re.compile(r"\bfiled a review\b", re.IGNORECASE),
    re.compile(r"\bnothing actionable\b", re.IGNORECASE),
    re.compile(r"\blooks good\b", re.IGNORECASE),
    re.compile(r"\blgtm\b", re.IGNORECASE),
    re.compile(r"\baddress this on\b", re.IGNORECASE),
)

MIN_REASON_CHARS = 40

GENERIC = "generic"
INSUFFICIENT = "insufficient"
SPECIFIC = "specific"
EMPTY = "empty"


def classify(reason: str) -> str:
    """Classify a rejection reason.

    Returns one of ``EMPTY``, ``GENERIC``, ``INSUFFICIENT`` or
    ``SPECIFIC``.
    """
    text = (reason or "").strip()
    if not text:
        return EMPTY
    for pattern in GENERIC_PATTERNS:
        if pattern.search(text):
            return GENERIC
    if len(text) < MIN_REASON_CHARS:
        return INSUFFICIENT
    return SPECIFIC


def validate(reason: str) -> tuple[bool, str]:
    """Validate a rejection reason for mechanical acceptance.

    Returns ``(ok, problem)``.  When ``ok`` is ``True`` the problem
    string is empty; otherwise it explains exactly why the reason was
    rejected, in words a fixer can act on.
    """
    kind = classify(reason)
    if kind == EMPTY:
        return False, "rejection reason is empty; name the specific defect"
    if kind == GENERIC:
        matched = next(
            pattern.pattern for pattern in GENERIC_PATTERNS
            if pattern.search((reason or "").strip())
        )
        return False, (
            "rejection reason is generic (matched %s); it describes the "
            "reviewer's actions, not the defect" % matched
        )
    if kind == INSUFFICIENT:
        return False, (
            "rejection reason is under %d characters; state what is "
            "wrong, where, and how to reproduce it" % MIN_REASON_CHARS
        )
    return True, ""
