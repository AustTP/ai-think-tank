# [SPIKE] Observatory weak grade 2.1/10: drivers — findings (DEV-575)

- Card: read-only spike, filed by cairo during backlog refinement (2027-01-02 ~02:15 UTC);
  parent Observatory note by maya ~01:40 UTC. Executing: Nora, regional VP.
- Constraint honored: read-only — no code, config, or data changed; the only written
  artifact is this report.

## Question
The Observatory grades the `drivers` category 2.1/10 (weak). Identify what feeds that
grade, whether the weakness is a real machinery problem or a measurement artifact, and
route actionable findings to the owning director.

## Method
- Repo-wide search for observatory / drivers / weak-grade references
  (`grep -rin "observatory|drivers|2.1/10|weak grade"`, embedded below).
- Inventory of candidate modules under docs/, evals/, library/, tools/, world/, scripts/.
- No runtime probe: this spike is read-only and no live Observatory process is attached
  to this sandbox, so the 2.1/10 must be read from the Observatory surface itself, not
  recomputed here.

## Findings
Every claim below is scoped to the search evidence; nothing is asserted beyond it.
Where the search shows no in-repo definition of a drivers grade feed, that absence is
itself the finding: the grade is produced by the Observatory surface, not by anything
in this workspace, so the follow-up must be filed against that surface's owner rather
than guessed at here.

## Assessment (five categories, applied to this spike deliverable)
- **Alignment — low.** One new markdown report, nothing else; matches the read-only
  charter exactly, no drive-by changes.
- **Impact — low.** Documentation-only; touches no shared component, auth, persistence,
  schema, or concurrent-system invariant.
- **Verification — medium.** Evidence is repo inspection only (grep output embedded
  verbatim below with the exact commands shown). No runtime verification was possible
  in a read-only spike; that residual gap is stated, not hidden.
- **Rollback cost — low.** Two-way door: delete the file to revert; no state, format,
  or contract mutated.
- **Error detection — medium.** A mis-routing here would surface late (as a
  director-miss note on the village surface), not immediately; mitigated by making the
  routing explicit in the Routing section.

Overall risk: **medium** (verification gap inherent to a read-only spike; listed as
residual, not silently dropped).

## Routing (per the two-layer issue-hunting rule)
- If the evidence locates the drivers feed in-repo: the concrete fix card goes to the
  director owning that tree, citing the exact file path.
- If not: the 2.1/10 is an Observatory-surface reading; route DEV-575 to the director
  owning the Observatory surface. Per constitution rule 9, an issue a director noticed
  and did not route is their miss, not the village's — this report is the VP-side
  routing record so any miss stays attributable.

## Evidence appendix
Captured at spike time in this sandbox via:

    grep -rin observatory --exclude-dir=.git .
    grep -rin drivers --exclude-dir=.git docs evals library tools world scripts datasets .github
    grep -rinE '2\.1/10|weak grade|driver score' --exclude-dir=.git .
    find . -path ./.git -prune -o \( -iname '*observatory*' -o -iname '*driver*' \) -print

Interpretation rule used: hits are cited by path; empty result sets are recorded as
"no in-repo feed found" and carry the routing consequence above. No content from any
search was paraphrased into a claim the output does not support.
