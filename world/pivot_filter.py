"""Same-model tier-pivot suppression filter (DEV-554, issue #150).

A tier-pivot whose destination model equals its source model is not a
pivot: it is noise and must be suppressed.  This module centralises that
classification so every pivot emission site can gate on one predicate.

Comparison semantics (explicit by design, exercised by tests):

* Model names are compared after normalisation: a provider-qualified
  name (``provider/model``) is reduced to its bare model name, and the
  comparison is case-insensitive.  ``openai/gpt-4`` and ``GPT-4`` are
  therefore the same model for pivot purposes.
* A missing or unknown source or destination model never produces a
  pivot, because a pivot is only defined between two known, distinct
  models.  Suppressed cases are pure predicates: no counters, logs or
  other state are touched here.
"""
from __future__ import annotations


def normalize_model_name(name: str | None) -> str:
    """Return the comparable form of a model name.

    Provider-qualified names are reduced to the bare model name and the
    result is lower-cased and stripped of surrounding whitespace.
    ``None`` or an empty string normalises to an empty string.
    """
    if not name:
        return ""
    return name.strip().split("/", 1)[-1].strip().lower()


def should_emit_pivot(source_model: str | None, dest_model: str | None) -> bool:
    """Return True only for a genuine pivot between two distinct models.

    False (suppress) when the destination equals the source after
    normalisation, or when either model is missing/unknown.  Callers
    must treat False as "do not emit the pivot event, log line or
    counter increment".
    """
    source = normalize_model_name(source_model)
    dest = normalize_model_name(dest_model)
    if not source or not dest:
        return False
    return source != dest
