# docs/change-lane.md — The Change Lane

## Purpose

The change lane is the only path by which a deliverable file or code change
enters the published tree. Every card that says "publish X through the change
lane" follows the same contract: stage, verify, gate, publish. This document
is the reference for that flow.

## Contract

1. **Source of truth.** The deliverable is staged byte-exact from the Library
   source declared on the card. Staging copies; it never rewrites, reformats,
   or "improves" the source.
2. **Verify before publish.** The worker confirms the staged file exists, is
   non-empty, and matches the declared source. Size and `sha256sum` are
   recorded in the card note as the verification evidence.
3. **Quality gate.** The sandbox pipeline runs on the workspace and must be
   green before the deliverable is approved:
   - `python -m flake8 .`
   - `python -m mypy .`
   - `python -m bandit -r .`
   - `python -m pytest --cov=. --cov-fail-under=90`
   Docs-only changes (Markdown, HTML, CSS and other non-code assets) are
   exempt from Python coverage and flake8. JS/HTML changes additionally
   require `node --check` on every `.js`/`.mjs` file written, and any
   `*.test.mjs` must pass under `node --test`.
4. **Publish.** The worker returns the executable shell command that writes
   or updates the file. A pass with no executable command is a pipeline
   failure, not a deliverable.
5. **Review.** The published deliverable is re-reviewed. A review sent back
   for a fix must be addressed on the next pass against the same path; the
   existing workspace is preserved between passes.

## Veto and escalation

- Only the player may amend the constitution, grant an exception, or veto a
  change. A veto is final and is never retried or worked around
  (Constitution rules 5 and 12).
- Never commit, push, print, log, or expose a credential, token, API key,
  `.env` value, cookie, private key, or personal data while staging or
  publishing. Use the secret stores (Constitution rule 6).
- Never acquire credits, top up, purchase, subscribe, or run a metered API or
  compute fallback as part of publishing (Constitution rule 1).

## What does NOT go through the change lane

- Code changes to the tank repo (`AustTP/ai-think-tank`) go branch → PR,
  never a direct push to `main`: branch `agent/<cardId>` (suffix `-<slug>`
  only when one card genuinely needs two PRs), `Refs: issue #N` on the card,
  `Closes #<issue number>` plus the card id in the PR body, five-verdict
  impact assessment in the PR description, `gate` check green, squash merge,
  branch deleted. A failing gate means fix and push to the SAME branch;
  never bypass or force-push.
- `sim.py` movement physics (pathfinding, collision, step/slide geometry) is
  frozen unless the player explicitly asks (Constitution rule 8).
- Directors, the admin, and the regional VP file backlog work and assign a
  worker; they do not edit code directly (Constitution rule 9).

## Rollback

Publishing a docs file is a two-way door: the previous version is recoverable
from git history, so rollback is a plain revert commit. One-way-door changes
(schema, persisted formats, API contracts) do not belong in this lane and
must be split out and escalated per the impact-assessment policy.
