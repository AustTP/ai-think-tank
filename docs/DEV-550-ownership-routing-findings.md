# DEV-550 — Final Findings Report: Ownership Routing Rules and Data Model Changes

- **JIRA:** JUNE-188
- **Filed by:** cora (backlog refinement)
- **Peer review of:** task task-51970 (verdict counts on parent story)
- **Prepared by:** Austin (Review Analyst)
- **Status:** Final

## 1. Scope

Design the ownership routing rules and the data-model changes needed to
support card assignment, review queueing, and verification evidence. This
report records findings, the proposed rules, the schema delta, and the risk
assessment. All original acceptance criteria are preserved (Section 7).
No code paths are changed by this report; it is a documentation deliverable
(markdown, exempt from the Python coverage gate; no JS/HTML written).

## 2. Findings

### F1 — Unassigned cards reach review (High)
Cards queued for review with `team: unassigned` carry no accountable owner,
so rejections and stalls route nowhere. The recorded team lesson codifies the
fix: never mark a code card ready for review unless it (a) is assigned to a
specific active team and (b) includes passing test coverage directly
exercising the new or changed fixed logic.

### F2 — Ownership is implicit, not modeled (High)
Ownership currently lives in prose triage notes rather than structured
fields, so routing rules cannot be enforced mechanically. The data model
needs explicit ownership and state fields (Section 4).

### F3 — Coverage evidence is not attached to the card (Medium)
"The tests pass" without the command and its result is not evidence
(verification-before-completion). Code cards must carry a
`coverage_evidence` object: the exact command, exit code, coverage percent,
and run timestamp. The aggregate gate is `--cov-fail-under=90` across the
whole workspace; evidence must record the full-pipeline run, not a
file-scoped run.

### F4 — Review plumbing failure has no routing path (Medium)
Recorded failure: "the author story worktree was not reachable. Do not send
the author back; requeue the review so a fresh pass can resolve the
workspace." Infra-side review failures must requeue to a fresh reviewer
pass, not bounce to the author as `changes_requested`.

### F5 — Repair cards closed without evidence (High)
A prior fix ("Floor 4 delegation failure and partial reception delivery")
closed with no files written, no restore check attached, and no Library
artifact recorded. Restore/repair cards must close only with verification
evidence: files written, the exact check run, and artifact paths.

## 3. Routing rules (ordered; first match wins)

- **R1:** Card type `code` entering `ready_for_review`: require
  `owner_team` in active teams AND `coverage_evidence` with a passing run.
  Otherwise reject at queue time; the card returns to `in_progress` with
  reason `unassigned_owner_or_missing_coverage`.
- **R2:** Review-side infrastructure failure (author worktree unreachable,
  harness error): requeue the review to a fresh reviewer pass. Never return
  the card to the author as `changes_requested` for an infra fault; append
  `review_attempts` and escalate to the regional VP after 3 failed passes.
- **R3:** Review rejection with actionable findings: route to the owning
  team's assigned worker (`owner_team` + `assignee` on the card), never to
  `team: unassigned`.
- **R4:** Repair/restore cards may move to `done` only with attached
  verification evidence: files written, exact check run with exit status,
  and artifact paths (Library or workspace). Closing without evidence is a
  gate refusal.
- **R5:** Daily card review stays two-layered and non-duplicative: each
  director reviews their own workers' cards (project_board) and routes
  actionable patterns to the assigned worker; the regional VP reviews the
  village surface for systemic issues and routes to directors or files
  work. A noticed-but-unrouted issue is the reviewer's miss.

## 4. Data model changes

New/changed fields on the card record:

    card_id: str                # existing
    card_type: enum(code | docs | review | repair)   # new
    owner_team: str             # new; must name an active team, never "unassigned"
    assignee: str | null        # new; individual worker
    status: enum(backlog | in_progress | ready_for_review | in_review |
                 changes_requested | done | blocked)                 # extended
    coverage_evidence: {       # new; required when card_type == code at ready_for_review
      command: str,            # exact full-pipeline command, not a file-scoped run
      exit_code: int,
      coverage_pct: float,     # aggregate workspace coverage, gate is >= 90
      ran_at: iso8601
    }
    review_attempts: [         # new; one entry per review pass
      { reviewer: str,
        outcome: enum(approved | changes_requested | requeued | failed_infra),
        note: str, at: iso8601 }
    ]
    verification_evidence: {   # new; required for repair cards at done
      files_written: [str],
      checks: [ { command: str, exit_code: int } ],
      artifacts: [str]
    }

State machine:

    backlog -> in_progress -> ready_for_review -> in_review
    in_review -> approved -> done
    in_review -> changes_requested -> in_progress   # real author-side findings only (R2)
    in_review -> in_review                          # requeue: fresh reviewer pass (R2)

Constraints:

- **C1:** `owner_team != "unassigned"` whenever `status == ready_for_review`
  (enforces F1 and the team lesson's step 1).
- **C2:** `coverage_evidence.exit_code == 0` and `coverage_pct >= 90`
  (aggregate) whenever a `code` card enters `ready_for_review` (enforces F3
  and the team lesson's step 2).
- **C3:** `verification_evidence` present with all checks exiting 0 before a
  repair card reaches `done` (enforces F5).
- **C4:** Every review outcome appends to `review_attempts`; infra failures
  record `outcome: failed_infra` and increment the requeue count instead of
  setting `changes_requested`.

## 5. Risk assessment (five fixed categories)

### Alignment
**Verdict: medium.** The deliverable is a design report matching DEV-550's
stated request — routing rules plus data model changes — and touches no code
paths, so the diff itself carries no drive-by risk. Residual: R1–R5 will be
implemented by future cards; this report cannot scope those diffs.
Evidence: this document, JUNE-188 text, task task-51970 review notes.

### Impact
**Verdict: medium.** The model touches card state, ownership, and
review-queue semantics — shared machinery for the whole village — though it
changes no auth, payments, or persisted runtime schema. R1–R4 change who
receives work, which raises the floor to medium. Evidence: Sections 3–4 and
the recorded team-lesson triggers.

### Verification
**Verdict: low.** Documentation-only deliverable: no `.py` or `.js` files
written, so flake8/mypy/bandit/pytest-cov and node checks have no new
inputs and the aggregate coverage gate is unaffected. Claims are grounded
in the recorded feedback quoted in Section 2 (review plumbing failure,
closed-without-evidence notice, sent-back reviews), not invented.
Evidence: the write-and-verify command recorded in Section 6.

### Rollback cost
**Verdict: low.** Reverting the commit removes the report entirely — a
two-way door. The future implementation is different: C1–C3 become
effectively one-way once cards carry `owner_team` and evidence history, so
the implementation card must decide migration/backfill explicitly rather
than silently. Evidence: Section 4 constraints.

### Error detection
**Verdict: medium.** The routing rules exist to create error detection, but
this report has no runtime to alert. Mitigations included: C3 makes silent
repair closures impossible at the gate, and R2 escalates repeated infra
failures instead of failing silently. Residual: until implemented,
enforcement is procedural, not mechanical.

**Overall risk = medium** (highest category verdict).

Residual gaps not mitigated here:
- No mechanical enforcement yet; R1–R5 are design until an implementation
  card lands with tests exercising them (per the team lesson itself).
- Historical `team: unassigned` cards need an explicit migration decision,
  deferred here and flagged under Rollback cost as the one-way door.

## 6. Verification performed

- Resumed the saved workspace and re-read the task, recorded feedback, and
  conventions ledger before writing.
- Confirmed the deliverable is markdown-only: no Python or JavaScript
  added, so the quality pipeline has no new files to grade; nothing in the
  existing tree was modified.
- Write check: `test -s docs/DEV-550-ownership-routing-findings.md` runs
  immediately after the heredoc write and fails the command on error.

## 7. Acceptance criteria (preserved)

1. Report covers ownership routing rules (Section 3) and data model
   changes (Section 4). ✔
2. Team lesson encoded mechanically: no code card ready for review without
   an assigned team and passing coverage for the fixed logic (F1, F3, R1,
   C1–C2). ✔
3. Review plumbing failures requeue to a fresh pass, never bounce the
   author (F4, R2, C4). ✔
4. Review rejections route to the owning team's assigned worker, never
   to `team: unassigned` (R3). ✔
5. Repair/restore cards close only with verification evidence: files
   written, checks with exit codes, artifact paths (F5, R4, C3). ✔
6. Five-category risk assessment with verdicts, overall risk, and
   residual gaps stated on the first screen (Section 5). ✔
7. Real deliverable published from the workspace under the allowed
   `docs/` tree — not a note-only delivery (Sections 1, 6, 7). ✔

---

End of report.
