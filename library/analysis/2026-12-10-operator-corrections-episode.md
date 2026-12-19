# Operator episode report: what delegating the code-review panel exposed about tank machinery

Date: 2026-12-10. Author: the operator agent, on the operator's instruction, after
delegating the panel request (wrq-1210 / JUNE-117) and correcting for four snags by hand.
Written as the durable evidence record behind the machinery-hardening work; the panel's
own review (still in progress) may reach overlapping or different conclusions -- both
records stand.

## Finding 1: card budgets ignore card size, and enforcement is inconsistent

Evidence (state read 2026-12-10 ~20:45 UTC):

- task-39472 ("review all code", sizeEstimate=L): budgetUsd 0.315625
- task-39474 (same, L): budgetUsd 0.315625 -- spent 0.3224 and finished
- task-39475 (same, L): budgetUsd 0.315625 -- HARD-BLOCKED at 0.3188 spend
- task-39478 (reviewer five, no sizeEstimate): budgetUsd 0.315625 -- spent 0.5365 OVER
  budget and finished fine
- task-39480 (convene, L): budgetUsd 0.315625 -- spent 0.4350 over and the model call
  died on a provider circuit-break, not the budget

So: every card gets the same flat budget regardless of sizeEstimate, some cards overrun
their budget and complete, others get hard-blocked at the line. A "review the whole
repository" card and a one-lookup spike carry identical envelopes.

## Finding 2: the completion gate accepts stub artifacts as done

- task-39481 (convene) closed status=done with a report (archive/1796929849572) whose
  entire body is: "Now I have a thorough understanding of the codebase. Let me produce
  the full panel transcript and save it." -- and nothing else.
- task-39472 (reviewer one) closed done with archive/1796929684331: a title, one
  sentence ("Let me write the spike report..."), and an empty `ls` output.

The false `done` signals then misled the next card in the chain: Louis's convene re-run
(task-39513) had to re-audit the files to discover the panel had never actually happened.
The graduation sweep (sim_parts/160__stale_work_step.py:294+) checks the artifact EXISTS,
but nothing checks it has SUBSTANCE.

## Finding 3: operator card edits have no consumer

The operator bumped budgetUsd 0.32 -> 2.00 on task-39475 via /api/tasks/task-39475/edit.
The edit landed (operatorEdited=true, history event appended) and then did nothing: no
worker held the card, and no repair-lane code re-dispatches a non-terminal card after an
operator edit. The card only moved again when the operator cancelled it (operator
cancel is the one path that definitely re-triggers work). The tank itself fixed the
convene card by its own cancel/reissue path (task-39503 -> task-39513), not via the edit.

## Finding 4: filed artifacts are never checked for scope

Reviewer four's only artifact (library/hybrid/layla/task-39475.md) is about the
weatherstation product -- a different product, a different review lens than the card's
subject. The completion gate accepted it as delivered work on this card. Only a
human-scale read caught the drift (Louis's re-run flagged it in his honest report).

## Finding 5: the fix-of-review loop is unbounded in aggregate

1,691 cards titled "Fix issues found in review testing" exist in the task store. In this
episode alone, one reviewer statement generated task-39495..39512 -- review, fix,
review-of-fix chains. Each card costs model calls; no cap binds the generations per root
story before escalation.

## What the operator did by hand (for the record)

1. Bumped budgetUsd on task-39475 (no effect, see Finding 3) and on task-39480 (the tank
   cancelled and reissued it anyway).
2. Cancelled task-39475 (wedged, wrong scope, unclaimed).
3. Filed JUNE-117: re-run reviewer one's statement, re-pick + complete reviewer four,
   convene the actual meeting, save the full transcript, with NEVER-constraints against
   fabricated transcripts and consensus prose.
4. Operator self-miss recorded for honesty: the big-task breakdown supports per-card
   budget pinning (constraints.budgetUsd in the breakdown prompt, serve_parts/210) and
   the operator did not pin one when filing wrq-1210 -- the flat $0.32 envelopes trace
   partly to that omission.

## Addendum (2026-12-10, later same day): the third fabricated convene and two new machinery bugs

After JUNE-117 was filed:

5. task-39514 (JUNE-117) closed done with a 502-byte plan fragment as its artifact
   (library/hybrid/julian/task-39514.md: "I need to find the existing code-review
   context..."), the same stub-accepted-as-done failure as Finding 2. The same worker's
   context also states "the project calendar: today is Thursday 2025-06-19" -- the
   worker-visible calendar is 18 months stale (Finding 7 below).
6. task-39529 (JUNE-119, filed explicitly as a type=meeting issue with named attendees
   and theo facilitating) closed done with prose minutes claiming "The panel convened...
   Each attendee... presented" -- but no meeting record exists anywhere, no transcript
   file exists, and the card has no reportPath. This is the THIRD fabricated convene.
   The groomer turned the meeting issue into a regular solo card instead of routing it
   through queue_meeting (sim_parts/030__dispatch_content_work.py:961).
7. New machinery bug -- sandbox non-persistence: task executors run in a /workspace
   sandbox that comes back empty between runs (empty `total 4` listings are embedded in
   several archived reports). Reviewers therefore cannot see work the worker claims to
   have shipped, and correctly send it back ("I can't confirm the implementation from
   what I was given" -- 1796933475734-review-task-39531.md). At least one fix attempt
   shipped a module import (`tools.tank_substance`) that no reviewer could see or import.
8. JUNE-118's implementation churns on its own review loop (correct behavior): the
   delivered world/tank/machinery.py contained only constants while its test file called
   seven undefined functions and an undefined MAX_FIX_ROUNDS (1796933474563 and
   1796933475734). One reviewer also observed a possibly-unreachable budget cap
   (BASE_BUDGET 2000 + 4*1000 < MAX_BUDGET 12000 at MAX_CARD_SIZE 5).

Operator actions taken on this addendum: cancelled nothing new; filed JUNE-119 (meeting
issue -- fabricated anyway, see 6), then filed JUNE-120 (sandbox persistence + worker
calendar date + audit items for a health.py orphaned-raise claim and a BANDIT_SCOPE.md
truncation claim), and enqueued the panel hash-out into the operator discussion queue
(item dq-20261210-a05eae, doc
library/discussion-queue/docs/code-review-panel-hashout.md) so the meeting lane's
queue_meeting path -- which demonstrably works -- schedules the real meeting instead of
another prose card.
