# 2027 strategy brief for the ELI crew (operator, 2026-12-20)

You five (layla, lydia, cairo, harold, maya, convened by theo) are the working
session. This file IS the agenda. Read it first; every turn must stay on it.

## The operator's questions, verbatim

1. "Where should I take the think tank in 2027?"
2. "What should I put it to work doing?"

## What the think tank is (shared context, all true today)

- A self-organizing 17-team agent village on one host: postgres-backed state,
  ~40 asyncio background sweeps inside serve.py, in-memory sim state snapshotted
  to DB each tick (~2.2 million ticks since mid-October).
- Model routing: a paid tier ladder (sublow/low/mid/coding/high/vision/bounty,
  refreshed daily from benchmark scores) plus a free pool (groq, numes, nous,
  openrouter-free) with a deterministic one-failure-to-paid ladder (2026-12-21).
- Output surfaces: Telegram digests, release notes, whitepapers,
  investigation reports, press office.
- Work pipeline: agents file JIRA-style issues, scrum masters refine/groom,
  cards run through stub→build→review→impl→gate lanes with adversarial checks,
  a hard 92.5% test-coverage floor on the agent's own codebase, and failed work
  re-minted as a [BUG] card queue.
- 2026 working sessions delivered, among others: direct proofs of the full
  beginner's rubik's-cube method (F2L, 2-look OLL/PLL); a multiplicity theorem
  for deterministic agents in Bishop-Knights chess (OEIS A040173); a
  rotating-vector least-squares fit; the benchmark-driven model-tier system
  itself; and a zero-config full restart of the whole village from
  `python3 serve.py 8936 --host=100.88.51.79`.

## Anti-drift rules (from the three drifty meetings today)

- Do NOT discuss the "Observatory", "prog-2", "dankornas corpus", the 2,105-repo
  triage, task schedulers, or any internal backlog item. Those came from stale
  grounding noise, not from the operator.
- Do NOT re-litigate operations ("should we fix ingestion"). Name directions and
  work, not maintenance.
- Every speaker's turn must contain at least one of: a named 2027 direction, an
  argument for or against a direction, or a challenge that strengthens the panel.

## Deliverable (the scribe's minutes must contain)

1. Three to five concrete 2027 directions. A direction names WHAT the tank
   should work on in 2027 (e.g. "ship N as a product for external users",
   "publish M as open-source research", "turn surface X into a revenue line").
2. For each direction: one argument FOR and one AGAINST from the panel.
3. A single prioritized TOP recommendation (rank 1, with why it outranks the rest).
4. What to stop doing in 2027.

The panel runs ONE speaking round, then the scribe writes. Therefore EVERY
speaker's turn must END with two lines, exactly:

RANK: my #1 direction is <the one you think the operator should pick>, because <one clause>.
STOP: in 2027 we should stop <one thing worth dropping>.

Keep each turn under 130 words. No housekeeping talk.
