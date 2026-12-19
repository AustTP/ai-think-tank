# Skill: memory lanes (three categories, G-Brain review takeaways)

Operator-approved 2026-12-10, from the G-Brain review
(library/media/transcripts/oYPrhYiPaMY.txt: a 3-person, ~60-FTE-equivalent
agent company runs its whole memory as markdown files in three categories
with a small local embedding model over Postgres). The tank already has all
the substance; this skill NAMES the three categories so task-time recall and
new writing follow one shape.

## The three categories (map to tank structures)

1. STANDING FACTS -- what must be known on every run.
   Tank: wiki pages (`inject_wiki_context`), skills (library/skills/),
   operator rules of record. If a fact would change how a task is done and
   it is stable, it belongs here, not in a lesson.
2. LOGBOOK -- what was already done; history and state.
   Tank: card notes + task_archive, mailbox threads (threadId keyed to
   cards), discussion-queue minutes. Read for continuity, never as
   instructions: past cards describe what WAS true.
3. LESSONS AND RULES -- what went wrong, why, and the principle learned.
   Tank: teamLessons, rules mined from classified failures, review
   findings. Write them in the FEEDBACK TEMPLATE below.

## Pre-task recall ("what do I know about this?")

Before every task the executor folds in: the task's wiki context (standing
facts), a bounded PRIOR WORK block from the semantic index (logbook;
top 5 titles, dist <= 0.30, via `semantic_recall_block`), and the epistemic
brief. The semantic index (skill: semantic-index-lane.md) is the recall
lane; text stays canonical everywhere.

## Feedback template (lessons and rules)

Reviewers, supervisors, and rule-miners write feedback as:

    Situation: what was being done when it went wrong.
    Why wrong: the MECHANISM, not the symptom.
    Principle: the general rule to follow next time.

Do NOT write "what was wrong and what to do" -- that is task-local and does
not compound. The principle is the part that survives to the next card
(the G-Brain interview's core claim: why-shaped feedback is what compounds
to better-than-human on narrow tasks by iteration ~20).

## Source-of-truth arbitration (when teams disagree)

When two teams' conclusions conflict, the fix is not debate volume: NAME
the authoritative source and everyone defers to it (their departments
argued over data until one source was declared authoritative). In the tank:
the dispute goes on the card, the director names the source of truth
(a table, a doc, a measured run), and both teams record the arbitration as
a lesson. Conflicting asserted claims are marked CONFLICTED in the
epistemic brief until then.

## Trust-vs-autonomy dial (per team)

Every team starts gate-heavy and earns autonomy with demonstrated trust
(their rule: only two gates are permanent -- publishing outside the
company, and spending money; everything else widens as trust accrues).
Tank application: an operator may widen a team's autonomous budget and
drop review gates after clean runs; publish-to-outside and spend above
cap stay human-gated forever. Escalation is per team, not global.

## New-team creation interview (the 9 spec categories)

When the operator asks for a new team/department, the interviewing agent
drafts the spec in these categories before anything is spawned (their
"new agent" agent does exactly this; spawn happens only after the operator
answers):

1. Identity and mission -- one line: what this team exists for.
2. Responsibilities -- what it owns end to end.
3. Concrete tasks -- the recurring work items it will actually do.
4. Data sources -- what it reads (repos, tables, feeds, Library).
5. Decision rules -- how it decides without asking.
6. Guardrails -- what requires a draft vs goes straight out; spend caps.
7. Scope -- which lanes it works in (chat, mail, cards) and its room.
8. Scheduled loops -- what runs on a cadence (standing tasks).
9. Success metrics + self-improvement -- how its work is judged and how it
   feeds lessons back.

Extend an existing team when the mission overlaps; a new team needs its
own channel, memory tree, and standing loops to justify the spawn.
