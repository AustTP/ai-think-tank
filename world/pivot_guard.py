"""Suppress no-op tier pivots whose destination equals the source (DEV-554).

Review of the first filter pass flagged three gaps: case-only model
differences slipped through, surrounding whitespace defeated the match,
and entries with a missing source model were silently dropped.  This
module is the corrected, importable guard used by the pivot pipeline.
"""

from __future__ import annotations

from typing import Any, Iterable


def normalise_model_name(model: Any) -> str:
    """Return a comparable form of *model*: trimmed and lower-cased."""
    if not isinstance(model, str):
        return ""
    return model.strip().lower()


def is_same_model_pivot(source_model: Any, destination_model: Any) -> bool:
    """Return True when the pivot would leave the model unchanged.

    A pivot whose destination model equals its source model is not a
    pivot at all; callers skip it instead of logging tier noise.
    Matching ignores surrounding whitespace and letter case so that
    ``" GPT-4o "`` -> ``"gpt-4O"`` is still treated as a no-op.
    """
    source = normalise_model_name(source_model)
    if not source:
        return False
    return source == normalise_model_name(destination_model)


def filter_noop_pivots(pivots: Iterable[Any]) -> list:
    """Return *pivots* minus entries whose destination equals the source.

    Accepts mappings with ``source_model``/``destination_model`` keys or
    objects exposing those attributes; order of surviving entries is
    preserved.  Entries without a source model are kept, never dropped.
    """
    kept = []
    for pivot in pivots:
        if isinstance(pivot, dict):
            source = pivot.get("source_model")
            destination = pivot.get("destination_model")
        else:
            source = getattr(pivot, "source_model", None)
            destination = getattr(pivot, "destination_model", None)
        if is_same_model_pivot(source, destination):
            continue
        kept.append(pivot)
    return kept
