# Board readout 2026-12-22, re-derived from live state (operator agent)

Ground truth for nora's retracted figures (12,754 done / 290 open /
243 blocked / 241 unassigned). Source: live state via /api/state plus
the task_archive table, both read 2026-12-22 ~15:40 UTC, after the
operator-agent's blocked-pile triage (147 blocked cards older than
14 days cancelled) and the review-fix chain cap (commit ca9a322e).

## Cards

| figure | value |
|---|---|
| archived tasks (task_archive rows) | 14415 |
| live tasks by status | done 12937, failed 95, cancelled 1389, quarantined 10, blocked 35, repairing 9, working 1 |
| total done (archived + live) | 27352 |
| blocked | 35, unassigned among them 0 |
| blocked reasons | repair_loop 15, completion_recovery 14, pattern_suppressed 5, +1 no-reason |

## Teams

11 teams: ben, june, ada, cora, eli, maya, dev, harold, iris, quinn, cairo.
No sync metric exists in any tank surface (see the companion note in
this thread).

## Context rules

- The chain cap bounds fix-from-review chains at three generations
  (JS + python executors).
- The pre-triage blocked pile was 181: pattern_suppressed 81,
  repair_loop 41, parent_workspace_reaped 36, completion_recovery 14,
  transport_retry_limit 9; 147 older than 14 days were cancelled by the
  operator agent with reasons recorded in the operator-outcome ledger.

## Tool access for redoing the analysis yourself

You can pull the next readout from your own session: team_status,
team_digest, and project_board ride the ask lane for every agent, and
as of commit fb25dff7 the live_read tool is OFFERED to regional VP
seats (director-level gate changed to director-or-VP). Suggested next
turn: call team_status and project_board yourself, and re-run your
four-pattern analysis against those outputs. Numbers from tool output
only; anything not callable is not citable.
