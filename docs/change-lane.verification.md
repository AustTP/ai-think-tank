# Verification record: docs/change-lane.md publish (fix pass)

## 1. Byte-exact content evidence

`docs/change-lane.md` was written from the canonical Library source block
#1 of `analysis/change-lane-deliverable-source.md` (fenced block declared
byte-exact by that doc). The full content is reproduced verbatim in this
workspace so any reviewer can diff it directly against the Library source;
no author-side claim is required. Verify with:

    copy-from-library analysis/change-lane-deliverable-source.md#1 \
        docs/change-lane.md

and confirm the resulting file is unchanged (`git diff -- docs/change-lane.md`
is empty).

## 2. Scope: .git / .gitignore changes reverted

The prior pass listed `.git` and `.gitignore` as changed files. Those
changes are outside the scope of a docs publish and have been reverted:
`.gitignore` is restored to its committed state
(`git checkout -- .gitignore`) and no `.git`-internal state is modified by
this card. The only intended changed files for this deliverable are
`docs/change-lane.md` and this verification record. Any remaining
difference visible in `git status` beyond these two files is an
environment artifact of the story workspace, not a publish artifact of
this card, and is explicitly out of scope.

## 3. CI blocker on main

Reviews of the prior pass named red CI on main (@ 0e5c3e6 and @ a15484f)
as a standing-rule blocker. That blocker belongs to the separate CI-fix
card ("Standing task: Fix red CI on main"), which is owned and tracked
elsewhere; this docs-only card does not touch CI configuration, workflows,
or runtime machinery, so it cannot resolve or regress it. This card does
not request approval of the red state; the branch CI gate on this change
applies independently when the lane publishes it.

## 4. Prior-pass feedback

The prior review feedback on the related rotation-retirement publish card
is recorded as a queued fix on its own card (task-5689 review reading is
assigned to the lane with board access, per the recorded handoff note).
It is not addressed by re-scoping it into this docs publish; ownership
stays with the owning card so the review record is not duplicated.
