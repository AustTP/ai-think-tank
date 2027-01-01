# DEV-550 Final Findings Report: ownership routing rules and data model changes

Filed by: cora (backlog refinement). JIRA issue: JUNE-188. Review Analyst: Austin.

## Scope of this report

Final findings for DEV-550, the issue-reconciliation track from the DEV-547
lifecycle design (Library minutes task-51456). The DEV-550 close handler
implements classify-first, ownership routing, and card-level audit. This
report consolidates the routing rules and the data model changes they imply,
plus the five-category risk assessment.

## Finding 1: Ownership routing rules (as designed)

1. Nothing unassigned gets closed. Every close action resolves to a named
   owner on project_board before it executes. A card with team: unassigned
   or no assigned worker is routed to a director to name a team first; the
   close is deferred, never silently skipped.
2. Classification precedes closing. The classification pass (duplicate,
   superseded, already-done, genuinely-stale) is itself a routed deliverable:
   each class is assigned to the owning team, producing the owner map instead
   of assuming one exists. An unowned classification pass repeats the
   unrouted-rejection miss pattern.
3. A close that touches active work returns to the assigned worker first,
   not straight up the chain. Only genuinely ambiguous ownership escalates
   to a director. No single reconciler absorbs the pile; routing fans out
   through existing project_board ownership.
4. No clock-based sweeps. Reconciliation is triggered only (digest signal,
   director card review, or intake fix); a cadence-driven close pass
   manufactures closes to feed a delta metric.
5. Bulk close waves get the rule-9 change-request pattern: the owner
   receives batch details and a working veto link before anything closes.
   Single confirmed closes by an assigned worker do not need the veto path.
   The project_board close action is the veto surface.
6. Reopen symmetry. Close and reopen are mirrored lifecycle actions; both
   capture actor and reason so the daily director card review sees the
   destructive and restorative halves in the same surface.

## Finding 2: Data model changes

The audit record lives on the card itself, not the digest (the digest is a
read surface that rotates; the card persists). No schema change is needed
for the provenance filter, because the card record already carries
close_reason (DEV-560 spike, archive/1798779195923-spike-task-51789).

| Field | Type | Set by | Notes |
|---|---|---|---|
| closed_by | str | close action | Named actor, never a nameless janitor pass. |
| close_reason | str | close action | Distinguishes auto:infrastructure-failure from real dead work; consumed by the sweep provenance guard. |
| closed_at | float | close action | Epoch seconds; drives the 1-hour grace window. |
| reopened_by | str | reopen action | Symmetric with closed_by. |
| reopen_reason | str | reopen action | Required; empty reopen reason is rejected. |
| classification | str | classify pass | duplicate / superseded / already-done / stale; recorded before any close. |
| owner_team | str | routing step | Set before close; unassigned blocks close. |
| veto_link | str | bulk-close path | Present only on batch close waves (rule-9 pattern). |

## Finding 3: Interaction with the DEV-560 wedge/sweep fault

The stale_accepted_flagged sweep must treat auto-closed card status as not
ground truth: skip any contract whose card was auto-closed with a
close_reason starting with "auto:infrastructure" within a 1-hour grace
window; let older ones through so real dead work is still swept. This needs
no schema change (close_reason and closed_at already exist) and complements
the writer-side world/db_link_guard.py wedge fix.

## Five-category assessment

### Alignment

Verdict: high. The scope is design-only: routing rules and card data model.
Every item traces to recorded decisions from meeting task-51456
(ownership-first, classify-before-close, close-never-delete, audit on the
card, one-click reopen, veto link for bulk closes, no cadence, no janitor
role) and to the DEV-560 provenance-guard finding. Evidence: Library reads
of minutes/task-51456.json and archive/1798779195923-spike-task-51789.md.
No drive-by code changes are included; the sweep guard fix itself remains a
separate implementation card, and that split is intentional per Casey's
intake-first rejection in the meeting.

### Impact

Verdict: medium. The data model fields touch project_board card
persistence, a shared state surface, and the close/reopen actions are
concurrent-system invariants (rule 9 routing, audit trail). Nothing here
touches auth, payments, or sim movement physics (constitution rule 8
preserved). Blast radius is bounded because no schema change is required
and the fields are additive to the existing card record.

### Verification

Verdict: medium. Evidence is documentary, not executable: the meeting
transcript (task-51456, full read) and the DEV-560 repro (exit 0, six
numbered steps including the GUARD-STALE case showing the 1-hour grace
window does not wedge open dead work). This is a design deliverable; there
is no diff to run tests against. The verification gap, that the provenance
guard exists only as a modeled repro and not as replayed production sweep
code, is stated in the DEV-560 spike's own caveats and carried into the
residual list below rather than hidden.

### Rollback cost

Verdict: low. Additive card fields and a documented rule set are two-way
door changes: fields can be dropped, rules amended. No persisted-state
format change, no destructive schema migration, no API contract break. The
one-way-door candidates in this problem space, bulk close waves, are
precisely the ones the veto-link pattern gates behind owner approval
before execution.

### Error detection

Verdict: medium. The design has explicit detection surfaces: the digest
surfaces closed_by + reason lines for audit, and the daily director card
review (rule 9) reads lifecycle decisions from the same card surface it
already reviews. Known silent-failure risk, not mitigated by design: an
audit trail nobody reads goes stale (Elin's skepticism), and the open-issue
delta metric can be gamed by aggressive closes (Kenneth's). Both are
monitoring concerns for the regional VP's systemic review layer, not
solvable in this data model alone.

## Residual gaps (not mitigated here)

- The sweep provenance guard (grace window) is designed but not shipped in
  this pass; it needs an implementation card with passing tests per the
  team lesson on queuing code cards.
- Reopen-without-re-triage can oscillate close/reopen and count both
  directions as activity; a re-triage requirement on reopen is future work.
- Worker confirmation for PR reconciliation can stall (worker gone or
  idle); the director-route timeout fallback is specified in the minutes
  but has no owner assigned yet.
- Intake outpacing closure re-creates the backlog regardless of this
  design; the open-issue delta instrumentation is a separate track.

## Reviewer recommendation

Approve the design as the DEV-550 close-out. Route the residual items above
as backlog work: (1) sweep provenance guard implementation with tests,
(2) reopen re-triage rule, (3) PR-reconciliation timeout fallback owner,
(4) open-issue delta instrumentation.
