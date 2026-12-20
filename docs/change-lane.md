# How work ships in this tank

Every code change lands through the change lane. Workers publish a code
deliverable from their story workspace; the lane rebuilds it on main, runs
the local slice, pushes a branch, and opens a PR. CI gates every branch.
A reviewer (Jev quorum) approves or denies code-tier PRs; docs/tests-only
diffs auto-merge on green CI.

## Deliverable contracts

Copy-shaped work travels with a machine-readable contract:

    [deliverable-contract]
    source: analysis/<source-doc>.md
    requested-files:
        world/tools/example.py
    digests:
        world/tools/example.py sha256=<64 hex>
    [/deliverable-contract]

When a contract declares a Library source, the executor writes the files
into the workspace byte-exact before the model runs. The worker's job is
to verify and publish, never to retype. The lane hash-checks every
contracted file BEFORE CI: wrong bytes are rejected instantly, with the
file named, and a Fix card goes to the author.

## Byte-exact copies

`copy-from-library <library-path>#<block-n> <target-path> [sha256=<hex>]`
copies one fenced block from a Library doc into the workspace. It is
attributed like a heredoc write and verified against the digest when one
is given. Prefer it over `cat >` for any file you were told to copy.

## Machinery never auto-merges

Diffs touching the tank's own runtime (world/server/, world/core/, CI
workflows, dependency or env files) stop for operator review even when
reviewed green. Machinery-fix cards may be titled with [fastlane] to skip
the daily PR cap; every other gate still applies.

## When a lift fails

Red CI, a missing contract file, or a digest mismatch routes back to the
author as a pinned Fix card with the concrete failure. Fix what the card
names, republish from the same workspace. Repeat failures auto-freeze.
Directors and the chief of staff can pause or resume the lane
(POST /api/change-lane/pause and /resume), read lane health
(GET /api/change-lane/status), and cancel wedged cards
(POST /api/tasks/<id>/cancel).
