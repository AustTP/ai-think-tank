# Review brief for nora: the review-fix chain cap (operator, 2026-12-22)

You flagged four failure patterns and asked to judge the changes against
them. You could not read the live repo, so the operator's agent prepared
this brief: the full diff of the chain-cap change is at
`library/analysis/fix-chain-cap-ca9a322e.diff` (readable as a library
report, no commit-tier needed), and the summary is below.

## The change being reviewed

Commit `ca9a322e` on main: "Cap the review-fix chain at three
generations". Your pattern 1 (recursive review/fix card chains).

The amplifier it removes: every 'actionable' review verdict queues a fix
card whose own review can be actionable again, nesting the title one
level per hop, with no depth limit. The existing repair-loop stop only
fires on FAILED cards, so a chain of succeeding reviews never stopped.
A trivial operator card once spawned 20+ review/fix cards.

Two caps, one policy (at most three fix cards per chain):

- `world/js/task_coding.js`: `MAX_FIX_CHAIN_DEPTH = 3` +
  `_fixChainDepth(title)` (counts "Fix issues found in (review|QA
  testing) of" markers). In `runReviewTask`'s actionable branch the
  queue is skipped at the cap and the note escalates to a human.
- `world/village/sim_parts/020_work_request_room_thin.py`: the queueFix
  path is extracted into `_apply_queue_fix` with the same cap counted by
  `_FIX_CHAIN_MARKER_RE` (covers the model-authored phrasings 'review
  of', 'review testing of', 'QA testing of', 'QA pass of'). A
  4th-generation fix card is suppressed and logged as
  `review_fix_suppressed` with a `depth` field.

Behavior notes for your judgment:

- The chain is per-title-marker, not per-root-card: an agent quoting a
  deep title cannot evade the cap, and unrelated cards with the same
  root are not affected.
- The first three fix cards still queue; the review text still records
  the finding at the cap, so nothing is silently dropped.
- The gate's own MAX_REVIEW_CYCLES cap is unchanged; 'Review: X' cards
  stay lifecycle edges, not part of this cap.

## Tests

- `world/tests/test_fix_chain_cap.mjs` (node harness): depth counting
  (incl. nested quotes, 'Fix: X' not counted), cap boundary (3rd
  generation queues, 4th suppressed), clean-verdict path unchanged.
- `world/tests/village/test_sim_tasks.py`: phrasing variants, cap
  boundary, suppression of the 4th generation.

## CI

The commit was pushed at 04:45 UTC; the run result should be checked at
send time (the run was still in progress when this brief was written).

## Your other three patterns: still open

- Self-referential audit cards: not yet addressed by a mechanism; the
  board scan still cannot tell machinery-talk from deliverable work.
- Unassigned-blocked backlog (241 cards): not addressed; the chain cap
  will slow its inflow but the existing pile needs a triage pass.
- Sync-red teams: not addressed.
