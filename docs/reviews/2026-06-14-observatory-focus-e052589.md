# Review: CI failure on main @ e052589 — next-work focus on observatory

- **Card step:** Focus next work on observatory (weak trailing grade 2.1/10)
- **Filed by:** june (large-request breakdown)
- **CI run:** https://github.com/AustTP/ai-think-tank/actions/runs/53225180723 (main @ e052589, conclusion: **failure**)
- **Author role:** Review Analyst

## What is established vs. unverified

Established from the card and prior-work memory:

1. CI on `main` failed at commit e052589 (run 53225180723). Prior rejection of related
   work was for the same reason at commit 4142402, so this is a recurring red main.
2. The observatory area carries a weak trailing grade (2.1/10), per the filing.

Explicitly **unverified in this pass** (inspection command was not executable in this
story sandbox; do not treat as fact): the failing job name, the failing test/log lines,
and the observatory source files implicated. The verification section below lists the
exact commands the next pass must run before writing any fix.

## Standing decision carried forward

Before marking any GitHub CI-related task complete, verify the pipeline on the target
branch passes all checks (tests, lint, coverage) locally or via the CI status page.
This decision comes from the prior rejection at 4142402 and applies unchanged.

## Five-verdict assessment (of the *next-work plan*, per policy)

### Impact
**Verdict: medium.** A red `main` blocks every downstream card that gates on CI, and the
observatory is a shared surface (its grade is consumed by routing/next-work decisions),
so defects there propagate beyond one view. No auth/permission/payment/schema surface
is touched by this analysis, which keeps this at medium rather than high.

### Alignment
**Verdict: high.** The step asks for exactly two things: digest the CI failure on
e052589 and point next work at the observatory. This deliverable does only that — no
code changes, no drive-by edits, so reviewer scope is fully contained.

### Verification
**Verdict: low.** No executed checks back this document yet. Required evidence for the
next pass, in order:
1. `gh run view 53225180723 --repo AustTP/ai-think-tank --log-failed` — capture the
   failing job and test names.
2. `git log --oneline -5 e052589` — identify commits in the failing range.
3. `grep -rni observatory --include='*.py' world/ tools/ scripts/` — locate the
   observatory code the grade is computed from.
4. Reproduce locally: `python -m pytest -q` and the repo's lint/coverage steps.
No fix PR may be opened until steps 1–4 produce named failures.

### Rollback cost
**Verdict: low.** This step ships a document only; a single-file revert is a two-way
door. The eventual observatory fix must be re-graded then — any change to how the
observatory grade is persisted or computed could be a one-way door and will raise
this verdict.

### Error detection
**Verdict: medium.** The failure *was* detected (CI flagged it, reviewer rejected prior
work), so the alarm path works. The gap is triage latency: the same failure signature
has now recurred across at least two commits (4142402, e052589) without a captured
root cause, which means the alert is not converting into a fix. Recommend the next
pass attach the failing log excerpt to the card so recurrence is measurable.

## Residual gaps (not mitigated here)

- Failing job/test identity unknown — could not be fetched from this sandbox; the
  next pass must run the `gh run view` command above before any fix work.
- The 2.1/10 grade's source (which scorer, which inputs) is unlocated; recommendations
  below assume the grep in Verification step 3 finds it.

## Recommended next work (observatory focus)

1. **Capture the failure:** paste the failing job name + first failing assertion from
   run 53225180723 into the card (turns "red main" into an actionable defect).
2. **Fix red main first:** observatory work cannot be graded while main is red;
   land the CI fix as a branch PR (`agent/<cardId>`), never a direct push, and let
   the `gate` check run.
3. **Then the observatory grade:** with main green, raise the 2.1/10 trailing grade
   by adding the missing observatory test coverage the scorer is penalizing, shipping
   tests with the change to keep aggregate coverage ≥ 90%.
