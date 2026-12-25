# Contributing to ai-think-tank

Thank you for considering a contribution. This repository is the source
of truth for the think tank's server, simulation, agents, and tooling.
Changes land on `main` only through the gate below.

## What you can propose

- Bug fixes (wrong behavior, crashes, security gaps)
- Test additions (including adversarial/red-team probes -- valued)
- Documentation and runbook corrections
- Small, well-scoped features that fit the existing architecture

Large redesigns: open an issue first describing the problem and the
proposed shape before writing code. Unsolicited large PRs risk a close
without review.

## The change-request process

1. **Open an issue first** (except trivial doc fixes). State the
   problem, the observed behavior, and the expected behavior. For
   security issues, see "Reporting security problems" below -- do not
   open a public issue.
2. **Fork and branch.** Work on a branch named after the issue, e.g.
   `fix/customer-gate-431`.
3. **Write the change the way the codebase writes changes:**
   - Match the existing style. The codebase is plain Python 3.12;
     comments explain WHY with a date and an observed-live reference
     (`# live 2026-12-20: ...`), not what.
   - Every behavioral change ships with a test. Tests live under
     `world/tests/` mirroring the source tree; they run hermetically
     (temp dirs, no network, no live server).
   - Run locally: `python -m pytest world/tests -q` (set
     `TMPDIR=/var/tmp` if your /tmp is small) and
     `python -m flake8 --select=E4,W4,C4,F4 --extend-ignore=E402` on
     the files you touched.
4. **Open a pull request** against `main`. Describe what changed, why,
   and how you verified it. Link the issue.
5. **CI is the first reviewer.** `.github/workflows/ci.yml` runs the
   test suite, a flake8 gate, and a secret scan (gitleaks) against
   every PR. A red CI run is a request for changes, not a discussion.
6. **Review and merge.** A repository agent (the chief of staff) is the
   approval chain: every green PR gets a review card, and a sound PR is
   approved internally. The tank merges its own approved PRs (squash,
   branch deleted) -- the operator is not a required approver. Two
   standing gates apply to every merge:
   - **One-hour minimum notice**: at least an hour passes between the
     approval and the merge, so any reviewer has a window to object.
   - **Merge window**: merges never land during operator work hours
     (default 08:00-18:00 server-local time). Approved PRs queue and
     merge in the quiet.
   CI going red after approval cancels the merge until it is green
   again. The change is then deployed by the operator's pipeline;
   deployment is not part of the PR process.

## Reporting security problems

Do NOT open a public issue or PR for a security problem. Use GitHub's
"Report a vulnerability" (Security tab -> Private vulnerability
reporting) so the fix can land before the details are public. Include
what you did, what you expected, and what you actually got.

## Ground rules

- Never commit secrets, keys, tokens, or customer data. Gitleaks runs
  on every PR and history is not rewritten for leaks you create.
- Never add network calls to tests. Tests are hermetic by design.
- Never assume a library is available; check that the codebase already
  uses it.
- The codebase execs "part" files into shared namespaces
  (`world/server/serve_parts/`, `world/village/sim_parts/`,
  `world/integrations/bank_parts/`): cross-part names are deliberately
  shared. If you add a module-wide import, follow the part-file
  conventions; if you add a new standalone module, keep it standalone.
- State mutations go through the state machinery
  (`_state_begin` / `save_state_to_db`), never direct DB writes -- the
  running server's cache clobbers out-of-band writes (observed live
  2026-12-24).

## Licensing

By contributing, you agree that your contributions are licensed under
the repository's license.
