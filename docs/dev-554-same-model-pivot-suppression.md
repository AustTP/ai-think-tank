# DEV-554: Suppressing same-model tier-pivot noise

Issue: [DEV-554 / #150](https://github.com/AustTP/ai-think-tank/issues/150)

## Behavior change

A tier pivot whose **destination model equals its source model** is no longer
treated as a pivot. Such a transition does not change the model actually in
use, so recording it as a pivot was pure noise: it inflated pivot counts and
dragged the observatory's trailing grade without representing any real model
switch.

## What is suppressed

- Same-model tier transitions (destination model == source model) are not
  recorded as pivot events and are excluded from pivot counts and grading.
- Real pivots — where the destination model differs from the source model —
  are unaffected and continue to be recorded as before.

## Scope and limits

- This documents the filter at the level specified by issue #150. The
  authoritative comparison semantics live in the companion implementation
  ("Implement filter to ignore pivots with identical source and destination
  models"); if that implementation settles on normalized or provider-prefixed
  model identity (e.g. `openai/gpt-4` vs `gpt-4`), this page must be updated
  to match so the docs do not drift from the code.
- Historical telemetry recorded before this change is not rewritten; the
  suppression applies to newly observed transitions.

## Changelog

See `CHANGELOG.md`, "Unreleased" section, entry referencing DEV-554 / #150.
