# Think tank failure taxonomy: the recurring machinery failure classes

Operator + session analysis, 2026-12-29. This is the data side of the
self-maintenance loop: an auditor (machine or director) reads these classes
as INVARIANTS to check, not as war stories. Each class names the evidence
that proves or refutes it. Receipts (tool_receipts table, landed 2026-12-29,
commit bfb6622c) and round traces (action_log.trace_id) make every class
checkable by query instead of operator archaeology.

## Class 1: delivery-gate mismatch (the card did the work; the gate refused it)

The completion gate or reviewer requires evidence in a form the worker never
had. Historical instances: research cards refused "for having no fetches"
(fixed 2026-11-30, library reads now anchor); report cards whose reportPath
check ran before the closer saved the file; meeting cards refused for "no
file added or modified" although a meeting's deliverable is minutes, not a
file.

INVARIANT: a task closed done with a required deliverable must have a
tool_receipt (or task_archive artifact record) whose path is inside the
allowed trees for its taskType. A refusal whose reason contradicts the
receipts is a gate bug, not worker failure.

## Class 2: toolbelt starvation by task type (the worker could never succeed)

task_tool_policy grants library-write tools only to code/review/qa tasks or
spikes that name a library path. A report card with no sourcePaths got a
near-empty toolbelt (task-47954: exactly one tool reached the run). The
worker then fails honestly, and the grade punishes a structural constraint.

INVARIANT: for every failed or 0-graded task, the count of receipts must be
>= 2 (the run touched more than its first tool) OR the card must be tagged
as intentionally tool-less. A 0-toolbelt run graded below the floor is a
provisioning bug.

## Class 3: routing decay (the room was renamed/retired but geometry or
roadmap was not)

The atlas-door bug: door_triggers*.json still keyed the workstations rect as
weatherstation, so _assign_due_item found no door and rewrote the room to
pressoffice. The weatherstation roadmap starvation: routing was cut but the
roadmap kept the room at priority 3, so the consensus relay pointed every
card at a room that could not receive work.

INVARIANT: every room named in VALUED_QUEUE_ROOMS must resolve to a real
door in door_triggers*.json AND appear in _ROOM_COLLISION with a valid
image. A queued item whose assigned room differs from its queued room is a
routing bug (receipts carry both).

## Class 4: restart flush hazard (async state saves eat fresh writes)

A tank restart within minutes of a queue insert loses the item (the async
save worker had not flushed). Two cards filed 12:57 vanished in the 13:1x
restart.

INVARIANT: every schedule_once_created action_log row must have a
corresponding work_queue or task_live/task_archive record within one save
cycle. An accepted-but-vanished card is a save-path bug.

## Class 5: duplicate-or-suppressed work (dedup and pattern suppression
misfiring either way)

Twin dedup once swallowed legitimate re-mints (fixed: reissueOf now rides
reissues, 7432ef7a). Pattern suppression once ate a correctly-filed meeting
card (task-47911) whose parent had been reaped. queue_once returns ok even
when queue_work silently drops the item.

INVARIANT: every accepted schedule_once/queue insert must mint a task id
within one cycle, and every pattern-suppression decision must cite the
matched pattern in its log row. Suppression without a citation is a bug.

## Class 6: repair churn (fix chains that loop instead of converge)

Fix-chains spawned Fix-chains after the disk-full event (2026-11-05) and
around the webhook re-landing (2026-12-29). The repair-loop breaker now
stops them after 3 failures (observed working 2026-12-29, 16:37).

INVARIANT: a fix chain deeper than 3 hops must have a repair_loop_stopped
or review_fix_suppressed row. Deeper chains without a breaker row mean the
breaker regressed.

## How to use this file

An auditor pass runs the invariants, files a bug card per violation with the
trace_id/receipts attached, and never fixes anything itself. New classes
land here with the same shape: name, historical instance, invariant.
