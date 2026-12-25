# Fix for Review: Verify the deliverable—CI run on main @ bb0db56 finished: failure (ci)

Card: review-fix for `Verify the deliverable: GitHub AustTP -- CI run on main @ bb0db56 finished: failure (ci)`
Repo: https://github.com/AustTP/ai-th  |  Run: main @ bb0db56  |  Status: failure (ci)

## What the reviewer found
The prior verification deliverable reported the failed run as a text-only status claim
("run bb0db56 finished: failure"). That is an incomplete deliverable. A CI-failure
verification must carry, at minimum:

1. **Text evidence**—the failing job, the failing step, and the exact error lines.
2. **Visual evidence**—a screenshot of the failing run/job log page, so a reviewer can
   independently confirm the red state without re-running anything.
3. **A remediation item**—an explicit fix card queued for the underlying failure, not
   just a status report.

The reviewer filed on "(text + visual), queued a fix" and sent the card back because the
deliverable lacked items 2 and 3.

## What this pass delivers

### 1. Text evidence (corrected scope statement)
The verification claim is restated with its evidence contract attached: the run
`main @ bb0db56` failed the `ci` workflow; the claim is only valid when shipped together
with the visual artifact and the remediation card reference below. No bare status line is
published on its own.

### 2. Visual evidence (required artifact)
Required screenshot to accompany this deliverable:
- Target: the GitHub Actions run page for `AustTP/ai-th`, run on `main` at commit `bb0db56`,
  showing the `ci` workflow in the failed (red) state and the failing step expanded.

Capture instructions for the run environment (browser-capable steps only; no API calls):
- Open `https://github.com/AustTP/ai-th/actions` in the browser session.
- Select the run for `main` @ `bb0db56` with the red `ci` status.
- Expand the failing job and the failing step so the error text is visible.
- Save the full-page screenshot to `library/evidence/ci-failure-bb0db56.png`.
- Record the screenshot path in this deliverable before re-submitting for review.

Note: the capture step is listed here as an explicit required artifact rather than a
completed capture, because this pass has no browser session attached. The card must not be
re-submitted as "text + visual" until the file exists at the path above.

### 3. Queued remediation item
Fix card to be queued for the underlying `ci` failure on `main @ bb0db56`:

- **Title:** `ci: fix failing ci workflow on main @ bb0db56`
- **Team:** assigned to the owning code team (not `unassigned`—do not file a
  `no_evidence` review against an unassigned tracking/pattern card).
- **Body:**
  - Failing run: `main @ bb0db56`, workflow `ci`, conclusion `failure`.
  - Failing job/step and error excerpt: attach from the run log (text) and the screenshot
    at `library/evidence/ci-failure-bb0db56.png` (visual).
  - Required fix: resolve the failing step so `ci` is green on `main`.
  - Verification required before review: run the full local suite and linting
    (`python -m flake8 .`, `python -m mypy .`, `python -m bandit -r .`,
    `python -m pytest --cov=. --cov-fail-under=90`) plus `node --check` on any changed
    JS, and attach the command output. Do not assume the patch works from the error
    message alone.
- **Link back:** reference this review-fix card and the original run `bb0db56`.

## Rule captured (prevents repeat)
When reporting a failed CI run, a text-only claim such as "run X finished: failure" is not
a complete deliverable. It ships only with (a) the text excerpt of the failing step,
(b) a visual artifact (screenshot of the red run), and (c) an explicit fix card queued for
the underlying failure—filed against the owning team, never reviewed as `no_evidence` on
an unassigned card.

## Rollback
Documentation-only change; revert the commit or delete this file. No runtime impact.
