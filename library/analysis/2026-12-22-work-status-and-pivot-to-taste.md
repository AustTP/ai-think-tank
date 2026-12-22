# Work status and the stability vs pivot-to-taste question (2026-12-22)

Written for the operator in reply to the 2026-12-21 digest. Two parts: what the
tank has been doing, and the direction answer.

## Part 1: work status

### Shipped this week (operator-visible)

- Slack is now the operator's command surface. The bridge mirrors management
  comms to `#chief-of-staff`, per-team channels exist for all 14 teams, and
  regional VP channels take direct orders. A message in a team or VP channel
  mints a card; any reply or emoji reaction is a command (done, cancelled,
  reopen, duplicate); status transitions come back as reactions on the thread.
  Telegram now carries failures only; everything else moved to Slack.
- Model-routing verdict: the flash tier (GLM 5.3 Flash) passed the
  well-specified puzzle test end to end (task-43180, verified on 331,776
  candidates) and the escalation ladder fired correctly when the gate rejected
  it. Flash stays for well-specified work; freeform descriptions must ride the
  canonical GWT/userStory shapes or the tank normalizes the clue to null.
- The tank filed and self-fixed its own CI failure twice on 2026-12-22 morning
  (tasks 43306 and 43337). A one-line review/fix card also spawned 20+ fix
  cards; filed as DEV-344 with a proposed chain-depth cap.
- CI is green on main after 21 bridge commits; the env-template guard now
  documents every key the tank reads.

### Known loose ends

- Review-storm amplification (DEV-344): a trivial card can still spawn a fix
  chain with no depth cap.
- BEN-224 sits ungroomed in ben's queue and is redundant with what june's lane
  already validated; it can be cancelled.
- Natural VP round-trip (operator posts in vp-nora, response threads back) is
  wired but not yet exercised by a real message.

## Part 2: stability vs pivot to taste

The question behind the 2027 brief: keep investing in platform stability, or
pivot the tank's output from scraping and expansion toward curation, taste, and
editorial judgment.

**Stability is not the bottleneck anymore.** The tank restarts clean from one
command, CI enforces its own coverage floor, failures re-mint as bug cards, and
the outage classes that used to ping the operator daily (credits, provider
ladders, sandbox evaporation) now self-recover or route to the right channel.
Further stability work has diminishing returns; the remaining risks are review
amplification and incentive concentration, not uptime.

**Taste is the right pivot, with one condition.** The tank's cheapest and best
work this quarter was judgment-shaped: the flash-routing verdict, the
rubik's-cube proof, the multiplicity theorem, the branch-triage rulings. What
it does badly at scale is volume (scrape more, triage 2,105 repos, ingest
everything). Scraping grows surface; taste grows value per surface. The 2026
digests show the pattern: alerts that mattered were about judgment calls, not
about data volume.

The condition: taste needs a reviewer, not just a generator. The Gini 0.56
concentration is exactly what you get when there is no shared bar. A pivot to
taste must ship a taste bar (a small set of named criteria plus 3 to 5 held-out
examples per medium) before asking agents to be curators, or it will produce
confident mush at lower token cost.

**Concrete 2027 direction:** one flagship judgment product (a weekly curated
brief the operator would actually read, with the bar and examples fixed in
advance), one proof product per quarter, and a hard stop on ingestion-style
expansion. Measure it by rejection rate at the bar, not by card count.

## What to stop in 2027

- Repo and corpus triage at scale (the 2,105-repo class).
- Fix-card chains without a depth cap (DEV-344 fix lands this first).
- Any stability work that does not trace to a recurring incident class.
