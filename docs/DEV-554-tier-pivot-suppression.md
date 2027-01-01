# DEV-554 - Same-model tier pivots are not pivots

Issue: AustTP/ai-think-tank#150 ([DEV-554] Suppress same-model tier-pivot noise)

## Behavior

A tier pivot is recorded only when the destination model differs from the
source model. When a transition's destination model equals its source
model, the pivot path treats it as a no-op: no pivot event, no pivot log
line, no pivot metric increment is emitted.

## Why

Same-model transitions were previously surfaced as tier pivots, flooding
pivot logs and metrics with entries that describe no actual tier change.
Suppressing them keeps pivot reporting limited to genuine model-to-model
moves.

## Operator impact

- Pivot logs and metrics now contain only real model changes.
- A silent (suppressed) same-model transition is expected behavior, not a
  lost event.
- No configuration change is required; the suppression is built into the
  pivot check itself.
