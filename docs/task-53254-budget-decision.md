# Decision Record: task-53254 [BUDGET] — more budget or close

- **Card:** task-53254 — decide more budget or close; focus next work on
  observatory (weak trailing grade 2.0/10).
- **Filed by:** dev, backlog refinement.
- **Situation:** the assigned worker is stuck with repeated content-execution
  failures on this card; the scrum master must choose between more budget,
  help, reassignment, or closure.
- **Prepared by:** Dante, Review Analyst (input to the scrum master's call).

## Decision

**CLOSE the card. Do not allocate more budget to it. Do not re-run it, and do
not re-staff the stuck worker on it unchanged.**

## Reasoning

1. **The card's purpose is already served.** It exists to force a decision,
   and the facts needed are in hand: the observatory's trailing grade is weak
   (2.0/10, per the card text) and the worker has failed repeatedly on
   content execution. Neither more time nor more spend on this card produces
   new information.
2. **Team rule: "A rejected card must come back changed, or not at all."**
   These are content-execution failures; refunding and re-running the same
   card unchanged is exactly the blind resubmission the rule forbids.
3. **Constitution rule 1.** Any actual budget move (credits, paid trials,
   metered API/compute fallback) requires explicit approval from the player.
   The recorded player answers for this story are empty (`answers: {}`), so
   "more budget" is not a branch the team can grant from inside. Closure is
   the only branch that requires no spend and no unauthorized authority.

## What happens instead of more budget

1. Close task-53254 with outcome: **closed — no additional budget; the
   observatory focus stands as backlog guidance, not as a funded work item.**
2. The stuck worker is **not** reassigned to this same card. The scrum master
   gives them help or a different assignment.
3. A short **fix/clarification card** is filed first (per the team lesson for
   unclear objections): its only job is to capture the exact failing checks /
   rejection reasons from the review notes and failure history, so any next
   observatory card comes back **changed** with those objections addressed.
4. Only after the clarification card lands does a new, changed observatory
   card get staffed — preferably to a different or better-supported worker.

## Five-category assessment (analyst)

- **Alignment — high.** Deliverable is exactly the decision the card asks
  for; no code touched, no drive-by changes.
- **Impact — low.** Docs-only decision record; no auth, money movement,
  schema, or shared component touched. No budget was actually moved (that
  would require player approval and none exists).
- **Verification — medium.** Grounds are the card's recorded facts (grade
  2.0/10, repeated content-execution failures) and governing rules; the grade
  figure is recorded-not-re-measured (flagged in residual).
- **Rollback cost — low.** Two-way door: amend this record and reopen via a
  fresh card if the player later approves budget.
- **Error detection — medium.** Explicit reopen conditions plus the mandatory
  clarification card make a silent wrong-close unlikely.

**Overall risk: medium**, driven only by the verification gap below.

### Residual gaps (unmitigated here, delegated deliberately)

- The 2.0/10 trailing grade was not independently re-measured in this pass;
  the follow-up card must re-baseline it from the observatory's actual
  recorded grades before any new work is staffed.
- The exact rejection criteria behind the worker's repeated failures were not
  captured on this card; capturing them is the clarification card's first
  deliverable, not an assumption carried forward.

## Reopen conditions

- The **player** explicitly approves additional budget for observatory work
  (Constitution rule 1). Approval cannot come from a director, a worker, or
  this memo.
- The clarification card returns concrete, changed content and the scrum
  master judges the work still needed — then a fresh card, never this one,
  carries it.

## Evidence inspected

- Card text for task-53254 (budget decision framing, observatory grade,
  worker failure pattern).
- Team lessons on rejected-card handling ("come back changed, or not at all")
  and test-coverage gating before review.
- Prior decision notes: reviewer objections on related prior work were not
  fully captured (unresolved question), which is why step 3 above is
  mandatory before any retry.
- Recorded player answers for this story: none (`answers: {}`) — no budget
  authority available to the team.
