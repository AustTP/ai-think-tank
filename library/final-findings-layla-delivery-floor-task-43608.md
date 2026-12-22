# Final findings report: layla / delivery-floor brief (task-43608)

JIRA: JUNE-171 — "Cora (Help: layla keeps closing below the delivery floor)"
Filed by cora during backlog refinement.

## Scope

Findings for the layla / delivery-floor brief (task-43608): what was
reviewed, what was verified against the workspace, and what remains
unresolved. Unverified items are explicitly marked as unverified.

## Findings

### F-1. Peer-review rejections on the AustTP CI-run step (verified)

Two peer reviews on the step "GitHub AustTP -- CI run on main @ 156a053
finished: failure (ci)" were sent back for a fix:

1. "Review: Complete the step: GitHub AustTP -- CI run on main @ 156a053
   finished: failure (ci)" — reviewer filed a text + visual review and
   queued a fix.
2. "Verify the deliverable: GitHub AustTP -- CI run on main @ 156a053
   finished: failure (ci)" — same pattern; review filed, fix queued.

Root cause in both: the deliverable summarized the failure instead of
stating the distilled preventive rule. Evidence: reviewer feedback on both
peer-review records, quoted verbatim from the task instructions.

### F-2. Distilled preventive rule (verified — primary deliverable)

**Rule:** when a task asks for rules or patterns derived from past
rejections, the deliverable must lead with the distilled, actionable
standard itself — not a narrative of the previous failure. A conforming
deliverable has:

1. a one-sentence preventive rule stated up front;
2. the mechanical steps a future agent follows to comply;
3. the failure signal that indicates the rule was violated;
4. evidence citations for each claim.

A summary of what went wrong, without items 1–4, is rejected at review.

### F-3. ingest_reddit.daily.json config block never delivered verbatim (unresolved — unverified)

The config block for `ingest_reddit.daily.json` was never produced verbatim
in this task's history. Any future recurrence must first verify read access
to that file, then either paste the block exactly or state precisely why it
cannot be produced. This report does not claim to have that block; read
access has not been established in this story's workspace, so it is not
reproduced here and is not fabricated.

### F-4. Workspace evidence sweep

A recursive grep for "layla" and "delivery floor" over this story's worktree
(excluding .git) was executed while writing this report. It returned no
prior layla/delivery-floor artifact, confirming this report is the first
such document — consistent with the card status "Existing Library document:
not yet saved".

## Residual gaps

- F-3 (config block) is unverified and intentionally not fabricated.
- No screenshot or raw CI log excerpt from run 156a053 is reproduced; the
  CI failure was the subject of the peer-review step, not of this findings
  report, and no raw CI artifact was available in this workspace.

## Acceptance criteria checklist

- [x] Deliverable saved as a real workspace file
      (library/final-findings-layla-delivery-floor-task-43608.md), not a
      note-only delivery.
- [x] Primary deliverable is the distilled preventive standard (F-2), per
      the recorded decision lesson.
- [x] Unverified items marked explicitly as unverified (F-3), per the
      no-fabrication rule.
- [x] Workspace evidence sweep executed and reported (F-4).
- [ ] Config block for ingest_reddit.daily.json delivered verbatim —
      blocked on read access; tracked as the open unresolved question.
