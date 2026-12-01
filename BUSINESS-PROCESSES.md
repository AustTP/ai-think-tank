# Think Tank Business Processes

Status: review draft, code-checked 2026-11-21
Date: 2026-10-25
Freshness: per section. A "Last checked" date records the last review pass for
THAT section; sections absent from the 2026-10-26..2026-11-21 change log were
last checked 2026-11-02 and may lag the code.
Owner: operator (the player)
Scope: the operating processes of the AI think tank as implemented in this repository


## Contents

- 0. How to use this document
- 0.1 Change log
- 1. Executive summary
- 2. Operating model
- 3. Process inventory
- 4. Core delivery processes (BP-01 to BP-12)
- 5. Planning and governance (BP-13 to BP-25)
- 6. Scheduling and standing operations (BP-26 to BP-33)
- 7. Knowledge and evidence (BP-34 to BP-41)
- 8. Money and resources (BP-42 to BP-46)
- 9. Security, risk, and human oversight (BP-47 to BP-56)
- 10. Communication and lifecycle (BP-57 to BP-87)
- 11. Player and operator processes
- 12. Control framework
- 13. State and record model
- 14. Cadence and SLA table
- 15. Roles and permissions matrix
- 16. Improvement candidates
- 17. Appendix A: glossary
- 18. Appendix B: configuration and policy files
- 19. Appendix C: process to code map
- 20. Appendix D: review checklist

## 0. How to use this document

This document describes what the think tank does, in what order, who owns each
step, which control gates each step, and which records each step leaves behind.
It is written for process review, not for code review. The code remains the
authoritative source. Where this document and the code disagree, the code wins
and this document should be corrected. A `Last checked` date records the last
review pass, not a claim that every step was re-read. Section 16 lists the
points still open.

Each process has an ID (`BP-nn`). Use the IDs when proposing changes so a
review comment points at one process, not at a whole subsystem.

**Prompt changes need evidence.** Any edit to model-facing text (the
constitution, seeded instructions, tool descriptions, router prompts) is a
behavior change. Run `evals/run_evals.py` before the edit and again after, and
record both results in the change note. If no eval was run, say so plainly;
do not claim the wording is safe because it reads well. Keep times, ids and
counts out of the cached prefix. `python scripts/prompt_change_report.py
--base HEAD~1` lists the usual model-facing files changed in a revision so
the note cannot miss one; pass `--path` for files outside that list.

Three source documents were used:

- `README.md` for purpose and operator setup.
- `DESIGN.md` for architecture and design intent.
- The implementation: `world/serve.py` with `world/server/`, `world/sim.py`
  with `world/village/`, `world/content.py` with `world/agents/content_parts/`,
  and the package modules (`world/integrations/bank.py`, `world/core/evidence.py`,
  `world/agents/memory.py`, `world/core/theo_policy.py`, `world/core/config.py`,
  `world/core/fs.py`, `world/core/auth.py`, `world/integrations/notify.py`).

## 0.1 Change log

This is a dated change record. Git history carries commit detail; this section
states only what changed in the operating model.

**2026-11-30**

- Page-request accounting is lane-accurate (amends BP-46): the monthly cap
  charges one request per real `browse_page` fetch (the tank's own repo and
  control plane included) and one per paid Tavily fallback search. The free
  lanes never accrue: the local SearXNG instance (`SEARXNG_URL`, searched
  first), the Hacker News / Wikipedia / GitHub / arXiv fan-out, and the
  GitHub REST tools (spend kind `none`). Live evidence: the November ledger
  hit 1000/1000 on browse volume while free searches kept working.
- Tool grants survive repair and delegation (amends BP-10): peer-repair and
  pipeline send-back re-cards copy the parent's `approvedTools`, and
  `supervisor_delegate` carries an explicit `approvedTools` argument onto
  the delegated card. Free-text instructions never grant commit-tier
  authority (live: task-36984, task-36989, task-36993).
- Free search lanes count as fetch evidence (amends BP-11 and Appendix B):
  `searxng_search` and `free_source_search` log their result URLs in the
  action row, so a report citing only free-lane results passes the
  completion provenance gate instead of being refused for "no fetch
  evidence" (live: task-36967, task-36994).
- Queued-card cancel with exact-undo (new BP-87): an operator-gated
  endpoint removes a queued card under an `expect` prove-before-mutate map
  (409 on stale), parks the full card in a bounded `cancelledWorkQueue`
  ticket, and restores byte-for-byte by ticket. See BP-87.
- Typed work objects (amends BP-04): `world/core/work_types.py` is the one
  task-type table and `world/core/work_contract.py` whitelists the work
  objects at every hop; refinement and the queue builder validate through
  them.

**2026-11-21**

- The JEV routing rule is codified in `world/core/jev.py`: place a decision in
  the first lane that applies -- deterministic code for closed-form rules,
  calibrated ML for closed-label classification with labeled history and cheap
  mistakes, JEV for open-ended judgment, the operator for the irreversible.
  The read-only command parse (BP-52) is the first named application.
- Read-only commands are pre-approved before the JEV classifier runs: a
  command that parses as provably read-only (`_readonly_shell_command`) or a
  single read-only git invocation is decided by the rule table, and refusals
  now run BEFORE allows so path containment outranks every table. See BP-52.
- Digest quiet-window skip + scheduled items documentation: a 30-minute
  Telegram digest window with no alerts, no internal signals, and no
  integrity anomalies writes nothing and logs `telegram_digest_quiet`
  instead of minting a "Total alerts: 0" file every half hour. The
  `since_ts` window-collapse bug (the stamp was applied before the window
  was computed, collapsing every window to zero) is fixed. See BP-82.
- Finding-triage escalation: a spike finding whose JEV file verdict lands
  below the operator's confidence floor is NOT minted as a backlog card;
  it logs `finding_triage_unsure` and surfaces through the digest's
  internal-signals section instead. See BP-82.
- Review judges run on a different model family than the coder: the
  review/QA lane prefers the mid tier and falls back coding -> low, so a
  glm author is not graded by glm (self-agreement bias). See BP-43.
- Peer-gate reviewer diversity: gated deliverables now face four distinct
  judges -- the mint stamps `reviewSlot` (critic rides the mid tier's
  deepseek family, the standard reviewer rides the coding tier's glm
  family), plus the JEV cross-check and the mechanical quality pipeline.
- Captcha autonomy knob: the owner can set a default host policy
  (`CAPTCHA_DEFAULT_HOST_MODE=attempt`) so hosts without an explicit
  policy row inherit it instead of staying default-off. See BP-32.
- Free-pool picker (ops research pass): the free pool picks the
  LEAST-UTILIZED ready endpoint first (max of rpm/tpm/rpd utilization),
  paces daily-quota keys with an elapsed-day penalty, and adds bounded
  jitter to cooldown windows while keeping Retry-After and daily-limit
  windows exact. See BP-43.
- Cross-village mail queue (the sharding seam): mail between villages
  rides a durable `state['villageMail']` queue with claim, stale-claim
  recovery, and TTL expiry, delivered by a relay pass on the global tick.
  A village never touches another village's agents directly -- the relay
  is the boundary a process-per-village split needs. See BP-85.
- Agent-improvable rule tables: the hot hard-coded rule lists move into
  `world/agent_rules.json`, an additive-only overlay over the code's
  built-in base, stat-guard reloaded without a restart. Corrupt edits
  fail closed to the built-in base. See BP-86.
- Change-request runway tightened on 2026-11-20: the minimum lead is now 6h
  (was 12h earlier in the month, 24h before 2026-11-01), and the window must
  sit OUTSIDE Eastern-time business hours (Mon-Fri 09:00-17:00
  America/New_York), with `tankDown=True` the only exception. See BP-60.
- The route-shadow net (a tiny trained classifier shadowing the live triage
  lane) and a unified daily briefing endpoint became code-checked surfaces
  on 2026-11-18; they amend BP-80 and BP-81.
- Session-vault logins and the gVisor sandbox runtime are documented under
  BP-80.

**2026-11-16**

- Live external feeds became an operator-managed registry with agent-granted
  temporary access: websocket and RSS/Atom registries seed into the database,
  and an agent can open a 1-24 h collection window on a disabled feed through
  the `manage_feed_access` tool or `POST /api/feeds/access` (rate-limited,
  logged, owner-visible) without touching the feed's permanent status. See
  BP-77.
- The Ops board at `/n` is team-first: cards group into team sections with
  per-team counts, newest-activity-first, and a `Group by: Team | Project`
  toggle keeps the old project view. Project is secondary metadata on every
  card. See BP-78.
- Institutional retrieval (RAG) gained a memory contract: a transient
  Postgres failure returns an empty result set and never falls back to the
  full-table row cache, and the SQL scorer's placeholder/parameter layout is
  pinned by tests. Amends BP-40.

**2026-11-02**

- Task dependencies became a DAG: `dependsOn` accepts one task id or a list, a
  gated card releases only when EVERY predecessor lands, and self-edges plus
  closing edges are pruned where the durable task record is born. See BP-07.
- A URL reputation score sits in front of the JEV classify gate for browser and
  `api_call` requests: RDAP domain age, URLhaus, VirusTotal, and Safe Browsing,
  banded trusted / checkable / untrusted. Trusted reads pass without JEV;
  untrusted requests are refused; writes never ride reputation. See BP-70 and
  BP-52.
- The keyed reputation sources are Bank-accounted, day-keyed quotas:
  VirusTotal 400/day with at least 15s between calls, Safe Browsing 10,000/day.
  A spent quota skips its source for the rest of the UTC day and the verdict
  notes the skipped source.
- The ask lane auto-allowlists links the player sends for the reply task, and a
  shared bookmarks library (global plus per-team) is curated by the player and
  admin agents. See BP-71.
- Knowledge sources: append-only truth documents and read-only template
  repositories (GitHub repos or granted local folders), global or per-team,
  registered by the player or an admin agent. See BP-72.
- Outbound webhooks: a subscription registry that POSTs signed action-log
  records to external receivers. See BP-73.
- The village authority tier is renamed regional VP (role `regional_vp`). The
  appointing route `/api/villages/chief` and the `villageChief` /
  `chiefOfVillage` state keys keep their historic names.
- The shipped MCP registry is restored with an operator-local override layer
  (`mcp_servers.local.json`, gitignored), a read-only GitHub repo tool joins
  the toolset, and GitHub's official remote MCP server is registered,
  bearer-authenticated by `GITHUB_TOKEN`.
- `/api/villages/chief` returns 400 on a malformed body instead of a 500.
- `.env` values may be quoted; the server's loader strips one matching quote
  pair, so `source .env` no longer trips on unquoted pipe characters.

**2026-11-01**

- Org structure: every village gets an appointed authority (twice renamed in
  one day, settling on regional VP, role `regional_vp`), installed at village
  creation and backfilled on the tick so the first village self-installs. The
  senior-director layer became a shared, availability-aware tier: every
  director without a director of her own, plus top-level team directors, can
  stand in for the admin, and the first AVAILABLE senior is picked. A
  subdirector layer emerged as middle management (reports to a director who
  leads people, rebalances at 3+ direct workers, ceiling of 6, promoted via
  the player). Subdirector foundings require the parent director's approval.
- Large asks that name a product an existing team OWNS now route to the
  owning team and wait there if it is mid-sprint; the split ceremony consults
  the owning director's line and inherited pieces carry the ownership scope.
- Scale readiness: the roster, live agents, and the player inbox left the
  whole-state blob into per-row tables; the active-agent cap rose from 25 to
  81 (policy can go to 1,000); an operator switch (`scaleTierWorkers`, off by
  default) can pin plain workers' non-code calls to the sublow band without
  JEV escalation. Anti-entropy card dedup refuses a second open card under
  the same normalized title; the operator can force.
- A broadcast primitive delivers one operator note to many mailboxes without
  ever becoming work.
- The board grew a parked column, worker narration on the card face, a
  Markdown export of live world state, and a read-only MCP edge.
- Breakdown gained phase plans: a prep-then-build ask tags every card with a
  phase and the assignment barrier holds later-phase cards until every
  earlier-phase card is done.
- Escalations walk the requester's own reporting chain rung by rung, then the
  senior layer, then the chief of staff, instead of jumping to the senior
  tier; an escalation nobody acted on within six hours expires with a player
  warning; no Telegram ping when the chain itself can decide.
- Health checks moved to every 12 hours on the operator file (aligned with
  the 12h alert-dedup window); the in-process snapshot loop is unchanged.
- Memory grew four organs: sprint close auto-writes a team wiki page, judged
  deliverables distill typed work-learnings into agent long-term memory,
  RAG indexes are village-scoped, and the prior-incident runbook retrieves
  the most relevant incident instead of the last one. Institutional-memory
  retrieval merged semantic hits under the keyword matches for library
  search, escalations, and grader anchors.
- The database backend can be Postgres via `THINK_TANK_DB_URL` (the live tank
  migrated; 67 tables verified), with a repeatable migration script, a boot
  banner naming the backend, a read-only replica mode, and pg_dump backups.
  The tank's state got an integrity layer: a state checksum verified at boot,
  action-log parity rows every 64 entries, and the decision-tape HMAC chain
  surfaced as a health signal. An enterprise posture and audit surface
  reports what is actually configured, read-only.
- Every product team keeps what it learned: see BP-76 (workflow templates)
  and the change-log lines above for grading and memory.

**2026-10-31**

- The south village regenerates as schematic-native data with flood-fill
  verified reachability; village capacity is policy (12 top-level teams per
  village, the admin's aide cluster and subdirector sub-teams excluded);
  founding the next village is the senior-most directors' job through the
  `generate_village` tool, self-gated on the cap.
- Scale slices landed: agentRoster / live agents / playerInbox became
  per-row tables; card dedup refused twin open cards; a broadcast primitive
  delivered operator notes; the subdirector layer emerged; workers can be
  pinned to the sublow band; a grade at or below 1.0 on a task with real
  artifact evidence is annotated `gradeSuspect` and never triggers coaching.
- Grading: the all-zeros judge regression was fixed (the honest-absence line
  fired on every prompt that carried a completion note), the calibration
  loop now receives a checklist with every breakdown card, and a band-router
  trainer writes a correlational spend model with honest-limits notes.

**2026-10-30**

- Model tiers: the low band holds an absolute evaluation-score floor
  (`model_bands.json` `min_score`, default 30); the sublow band resolves the
  free pool first; Gemini free keys ride Google's per-model daily allowance
  with per-model rpd caps. An argon band was pinned for operator audio work.
- The ask lane carries the real date in the prompt, seeds the `api_call`
  commit grant when no explicit tool list is passed, forces the registry tool
  on live-data questions, announces truncated previews loudly, and documents
  verified query syntaxes.
- Vault credentials unwrap through the api_call gateway; TomTom rides the
  generic registry.
- The draft desk pilot: the tank PREPARES short grounded local posts and the
  OPERATOR decides each from Telegram; nothing is ever posted by the tank.
  See BP-75.
- Telegram operator messages now wake a dormant tank and reset the idle
  clock. See BP-59.
- The wake trigger measures capable supply, not raw supply: idle bystanders
  no longer suppress the off-duty wake for cards nobody awake is eligible
  for. See BP-59.
- The sim gained a pile-up guard and progress heartbeats after a profile
  found 378 overlapping passes starving operator HTTP.

**2026-10-29**

- The api-call registry grew the signal-source services (TomTom, Ticketmaster
  Discovery after Eventbrite retired, Overpass, Redfin) and feed/channel
  seeds moved to JSON. See BP-51.
- The tick cadence was restored to 1s after the event-loop starvation fix
  landed; whole-state deepcopy left the save path.

**2026-10-28**

- Tier-0/1/2 operational findings: the sim pile-up guard, the telegram wake,
  truncated-preview announcements, the ask date stamp, and the api_call grant
  seed. See the 2026-10-30 entry for the surviving rules.
- Grading became evidence-based: the judged artifact (not just its title) is
  presented to JEV, decision-tape appends are serialized (39 chain breaks
  were a two-writer race), a calibration ledger rates only the 0-10 buckets,
  and tape decisions feed a nightly, eval-gated retrain for the groom
  cascade that must beat the majority-class baseline before it publishes.
  See BP-21 and BP-22.
- Rank-differentiated JEV: workers are judged on task scope, directors on
  team stewardship, the chief of staff on org-wide authority, and each
  escalation rung gets its own vantage point. See BP-47 and BP-48.
- Institutional memory: the tank can now find its own past work through a
  hashed sparse retrieval layer over the Library and archived deliverables.
  See BP-40.
- Workflow templates: scrum masters learn and reuse card templates from
  single-deliverable goals, run weekly, evaluated against the next cards.
  See BP-76.

**2026-10-27**

- External watches went from one-way to a listening tank: a GitHub watch
  loop turns CI failures and new issues on the watched repo into asks, OSV.dev
  dependency audits surface as health alerts, a dead-man switch pages the
  owner when the pings stop, free-model discovery diffs the OpenRouter
  catalog, and provider status feeds are scanned for incident keywords. (The
  bot-law watch later retired on 2026-11-01.) See BP-56.
- Change requests got a runway: every dormancy-window change must be
  scheduled at least 24 hours ahead (owner veto needs a real review
  opportunity) and no more than 7 days out; an `emergency` changeType may use
  a 1-hour minimum but is loud (logged and Telegram-announced) and keeps the
  supervisor review and owner veto. Constitution Rule 9 names the lane. See
  BP-60.
- The integrity layer, access lattice, and fire-parity verdict landed: a torn
  or edited state blob is stashed and alerted rather than booted, the access
  lattice answers can-actor-X-do-action-Y fail-closed, and an irreversible
  fire now takes a second opinion from a different provider before it
  executes. See BP-53 and BP-55.
- The free-tier provider pool is governable: directors disable a provider for
  their team, the chief of staff for all teams, and a paid-low-tier switch
  plus an evaluation-score quality floor keep the pool honest. Circuit
  breakers open for 900s for free providers. See BP-42.
- Tier escalation reviews: director and senior-director escalations use the
  mid tier, the chief of staff uses the high tier. See BP-48.

**2026-10-26**

- Facilitation: three open stuck cards require a scrum master for a small
  team unless the director explicitly owns facilitation, and two of the last
  five closed sprints missing the retrospective count toward the lean-team
  trigger. See BP-19.
- Laptop capacity is governed by village: sandbox CPU, memory, pids, and
  timeouts moved to deployment.json, and a lease governor exposes live usage
  and director-editable limits per village, with media and GPU work capped
  at one host job at a time. See BP-53.
- Prose deliverables are reviewed as prose: note and report cards carry the
  text through review, and a fix subtask re-arms its gate.
- Task ids mint monotonically so retired ids are never reused.

**2026-10-25**

- Large requests now pass a durable plan approval gate before any filing or
  staffing. Approval binds the exact plan revision hash; apply is one-shot.
  See BP-66.
- The ops page now has a per-agent trace feed that joins actions, tool calls,
  model replies, JEV decisions, and task plan checkpoints. See BP-67.
- All prose-producing agent calls now carry the no-slop writing directive and
  strip em and en dashes on the way out. See BP-68.
- The public `/api/intent/ask` lane now keeps conversation memory. The
  Telegram-only memory claim in BP-40 and section 16 item 7 is closed.
- The director review chain now continues after a low-confidence deny. A
  confident deny is final; a hesitant deny goes to the next reviewer. See
  BP-47.
- Sim-watchdog alerts now queue a research card, not a code card. A senior
  director who cannot work code can still take the investigation. See BP-56.
- The change-request approver rule is two-person and fails closed when the
  only director is the chief of staff. See BP-60 and the roles matrix.
- This review was run as a six-agent panel: chief of staff plus five directors.
  Every corrected claim below was checked against the current code. Sections
  still marked unverified are listed in section 16.

**2026-10-20**

- Durable confirmations are recorded in `confirmation_proposals`. The player
  confirms an exact phrase; the action endpoint rechecks actor, target, and
  arguments before running. `/api/execute` and `/api/pipeline` can require this
  with `REQUIRE_CONFIRMATION_FOR_EXECUTION=1`.
- SQLite schema changes now use versioned `world/migrations/` files with
  checksums instead of another inline migration block.
- CI now runs a secret scan, an env-template guard, a monolith growth guard,
  and a model-config validator.
- Player asks now use a FIFO backlog capped at 20. A second issue waits instead
  of replacing the first; overflow is logged as `player_ask_dropped`.
- The peer gate requires two distinct clean votes. The one-vote timeout is
  gone; after 15 minutes the gate requests a fresh second reviewer. A sprint
  staffed with at most two workers (`_sprint_worker_pool` length <= 2) needs
  only ONE clean vote: two workers cannot supply two reviewers besides the
  author without pulling in a third agent. The gate stamps
  `requiredApprovals` at open time (1 for a lean sprint, else 2) and the close
  rule, reviewer pick, and stuck-gate sweep all read it.
- `tierGateMinConfidence` is player-only. Agents can still escalate it, but
  cannot change it through `policy_edit`.
- Incident restore evidence now requires a restore note paired with the command
  that produced it, the executor's file inventory, or a Library artifact.
- Photo review is owner-only or `PHOTO_REVIEW_KEY` only. Director and chief of staff
  agent keys are refused.
- Safari cookie sync requires `SAFARI_COOKIE_CONSENT=1` and a per-agent
  `SAFARI_COOKIE_AGENTS` allowlist. The current allowlist is Ada.
- CAPTCHA vision auto-attempt is off by default. It requires
  `CAPTCHA_AUTO_ATTEMPT=1`, a host policy of `attempt`, and a 0.95 confidence
  floor.
- Photo-review images and notes are pruned after 30 days. The Shortcut key can
  be rotated or revoked by the player.
- Device check-ins are capped at 1,000 and pruned after 30 days. The player can
  read or rotate `DEVICE_API_KEY` without digging through startup logs.
- The high-tier monthly budget defaults to $5, not a disabled 0.
- The 6-point tier quality gap is `quality_floor_gap.default` in
  `model_bands.json`, not a hidden constant.
- A sprint containing only non-gated lanes closes when those tasks finish.
- Owner-identity data, consent, and retention are named in BP-52.1.
- The Verifier role has one definition: player, or a capped director/chief of staff
  agent.
- `DESIGN.md` numbers are current; the stale-number action item is closed.
- Report citations are gated to URLs a tool actually discovered.
- Review diagnostics now include artifact inspection and citation errors, and
  either one blocks a clean vote.
- The review contract is frozen and carried from the parent story into the
  review task.
- CAPTCHA relay crops to the challenge rectangle. No rectangle means no image;
  the owner gets a text notice instead. Stored answers are cleared on solve,
  failure, and expiry.
- State saves merge archived tasks and protect terminal task rows from stale
  overwrites, so a completed task cannot be resurrected as live work.
- Escalation prune can delete rows without the merge re-adding them.
- Theo approvals are locked, written atomically, and consumed once.
- Credential access config fails closed. An empty `autoGrant` is a deliberate
  revocation, not a cue to restore defaults.
- Pipeline execution is capped at 64 steps and 256 concurrent jobs, with a
  per-sandbox lock. Model transport timeouts are capped at 3,600 seconds.
- Browser profiles are per agent. Facebook and Instagram browser actions seed
  the profile from Safari's current cookie file before every run.
- Runtime schema creation runs on the uvicorn lifespan, not only the
  `__main__` boot path.
- Social access is need-based and read-only: public pages are tried logged out
  first, login fields must come from a task-scoped capability handle, and
  fill/click/submit are disabled on social hosts.
- The browser driver reads `div[role=article]` text when Facebook leaves
  `document.body.innerText` empty.
- TOTP tank accounts use the credential vault and single-use owner code grants.
- Photo review reads one macOS Photos album read-only, reviews only new
  additions on a 30-second watch, and writes notes to the Library.
- Model tiers carry ranked fallback models and fail over immediately on an
  availability error.
- `serve.py` is a signed kernel edit with preflight, full test gate, process
  restart, and a 120-second health watchdog that restores the prior bytes.
- Spend ledger mutators are serialized; the shared cap excludes attribution
  rollups; the forecast uses the UTC day.
- Escalation saves merge concurrent decisions under a lock.
- Every model call verifies external-data HMAC blocks at the chokepoint.
- Page probe results are bounded and screenshot/page-probe browsers route all
  connections through a dead proxy.

**2026-10-19**

- Completion recovery observes unfinished stories, then performs bounded
  repair or investigation with backoff and a manual-attention stop.
- Coding uses isolated story workspaces, publishes only validated changes,
  and reuses a quality result only when the tree and step set are unchanged.
- Repeated failures with unchanged evidence and repair plan stop instead of
  minting a fresh retry with a new task id.
- Transient coding model transport failures retry with the saved workspace and
  a bounded backoff, without treating the fault as a quality failure.
- Research and spike runs record `sourceUrls`; review uses that ledger for the
  citation gate.

## 1. Executive summary

The think tank is a persistent, server-owned organization of LLM agents. The
human owner gives direction, approves gated actions, and reviews outcomes. The
agents do the work: they take in requests, groom a backlog, plan sprints, walk
to rooms, produce deliverables, review each other, hire and fire, and keep a
shared memory.

The operating model has five properties:

1. **The server is the state machine.** The browser is a viewport. Every
   position, task, decision, and record lives in `think_tank.db`.
2. **Work is gated before it costs money.** A JEV classifier decides every
   consequence-bearing choice. A budget gate sits in front of every model call.
3. **Idle is free.** If no work is due and no agent is active, the task cycle
   returns without spending.
4. **Deliverable work is reviewed against evidence.** Deliverable work passes
   a two-reviewer peer gate. The review reads the filed document, checks the
   artifacts it cites, and rejects any URL the tools never discovered. Research
   passes a claim-level evidence review. The gates cover deliverables only:
   bugs, spikes, and meeting cards close with no review gate. Failures become
   rule proposals.
5. **Authority is structural.** The `director` pointer defines teams and
   escalation. The owner is the only human. Theo is the chief of staff agent, not the
   owner.

### Key operating numbers

Appendix B is the source of truth for configuration. This table is the short
list a process reader needs in hand.

| Item | Value | Source |
|---|---|---|
| Simulation tick | 1s | `sim.SIM_TICK_S` |
| Task cycle | 6s | `_task_cycle` cadence |
| Idle gate | No due work and no active agent -> no spend | `think_tank_has_work` |
| Peer review gate | 2 distinct approvals | `sim._peer_gate_should_close` |
| Review cycle cap | Team policy, default 8 cycles, then freeze and escalate | `team_policy(..., 'maxReviewCycles')`, `sim.MAX_REVIEW_CYCLES` |
| Citation gate | Cited URL must be in the task's discovered-URL ledger | `url_evidence.citation_errors` |
| Pipeline cap | 64 steps per run, 256 concurrent jobs | `serve._pipeline_execute_locked`, `_PIPELINE_JOBS` |
| Transport ceiling | 3,600 seconds | `runtime_limits.transport` |
| Refinement cadence | Weekly, plus immediate kick on a large request | `sim.REFINEMENT_CADENCE_MS` |
| Social cadence | Weekly | `sim.SOCIAL_CADENCE_MS` |
| Roadmap and mining | Weekly, silent | `sim.ROADMAP_CADENCE_MS`, `RULE_MINE_CADENCE_MS` |
| Model tier refresh | Every 2 hours | `serve.MODEL_TIER_REFRESH_INTERVAL_S` |
| Tier price watch | Every 30 minutes | `serve.TIER_PRICE_WATCH_INTERVAL_S` |
| Idle dormancy poll | 30s when armed by `--max-idle-minutes` | `serve._idle_shutdown_loop` |
| Health snapshot | Continuous | `serve.HEALTH_CHECK_INTERVAL_S`; external checks every 12h on the operator file |
| Peer help-signal pass | Every 90s | `serve.PEER_REVIEW_INTERVAL_S` |
| Director escalation loop | Every 30s | `serve.DIRECTOR_APPROVAL_INTERVAL_S` |
| Log prune | Every 6h, retention 7 days, 50k rows per run | `serve.LOG_PRUNE_INTERVAL_S` |
| Database backup | Hourly, newest 1 kept | `serve.DB_BACKUP_INTERVAL_S`, `DB_BACKUP_KEEP` |
| Page request budget | 1,000 per month by default | `serve.PAGE_REQUEST_MONTHLY_BUDGET` |
| Spend cap | $50 by default, 0 disables | `serve.SPEND_CAP_USD` |
| High-tier monthly budget | $5 by default; 0 disables | `serve.HIGH_TIER_MONTHLY_BUDGET_USD` |
| Plan approval TTL | 24 hours by default, 5 minutes to 7 days | `plan_approvals.DEFAULT_TTL_S`, `MIN_TTL_S`, `MAX_TTL_S` |

## 2. Operating model

### 2.1 Actors

| Actor | What it is | Authority |
|---|---|---|
| Owner / player | The human who owns the installation | Full authority. Only the owner may change policy, grant or revoke Theo keys, and approve gated Theo actions. |
| Theo | The chief of staff agent | Director-level agent. Decomposes big tasks, answers the owner, stands at the top of the agent chain. Never the owner. |
| Supervisor | A non-director operator proxy with Mac terminal access | Watches active work, stops spirals, files blocker bugs, and fixes infrastructure. Does not author product code. |
| Senior-most director | A director with no director above them, excluding the chief of staff | Stands in for the owner on routine escalation approvals. |
| Director | Any agent with direct reports | Owns a team, a product area, or both. Can write team and agent state. Files stories, spikes, and bugs from sprint findings. Does not pick up code, bug, or QA work and cannot self-edit code. |
| Scrum master | A designated team facilitator | Runs refinement, breakdown, retrospective, and escalation ceremonies. Required at team size 4 or more. Directors and the scrum master may grant file and app entitlements. |
| Worker | A non-chief-of-staff, non-director agent | Does room work, reviews peers, files requests and reports. |
| Critic reviewer | The first reviewer on a peer gate | Instructed to prove the work wrong, not to rubber-stamp it. |
| Verifier | The player, or a director/chief of staff agent | Clears or blocks evidence claims and flips coverage. A worker or ordinary key holder cannot verify. Agent verifiers are capped at 12 flips per 6 hours; the player is not capped. |
| Winter team | A second team created by the adversarial village | Works the same goal as main, independently. |
| Operator | The human running the deployment | Same person as the owner in normal use. Configures policy JSON, budgets, and integrations. |

### 2.1a Supervision levels

Each director has a supervision level from 0 to 5, set per project or as a
default. The level controls the supervisor's blocker-bug and monitoring
intensity, not the safety gates:

| Level | Behavior |
|---|---|
| 0 | No supervision. Do not file blocker bugs or wake the area for monitoring. |
| 1 | Watch only failures with 5 or more dependent cards. |
| 2 | Watch failures with 3 or more dependent cards. |
| 3 | Default. Watch any failure that gates at least one dependent card. |
| 4 | Watch any recent failed or blocked card, even with no dependents. |
| 5 | Same as 4. The code has no separate patience parameter; 5 is the top of the scale. |

Directors set their own levels through `GET/PUT /api/supervision`; the player
and chief of staff may set any director's level. The stored map is
`state['directorSupervision'][directorId][projectKey]`, with `_default` for
projects without an override. The UI uses project id, then project label, then
team id as the project key.

### 2.2 Authority and reporting

Authority is derived from the `director` pointer on each roster entry. Walk the
chain from any agent and you reach the chief of staff. Consequences:

- Team membership is derived, never stored as a separate list.
- Promotion is automatic: an agent with a direct report becomes a director.
- Team records are materialized one per director, keyed by the director id.
- The senior-most non-chief-of-staff director is the routine stand-in for the owner.

Theo's role policy adds a second authority model for conversation:

| Requester | Role | May ask Theo to |
|---|---|---|
| Player session | owner | Everything, including policy changes and key grants |
| Chief of staff agent | director | Read and shape work, run it, report, message the team, manage schedules |
| Agent with reports | director | Same as chief of staff agent |
| Other agent | worker | Report status, read own artifacts, request sandboxed tool calls, message the team |
| Granted key holder | Role carried by the key | The key's own action set, rate limit, and budget |

Actions that spend money, reach outside, change the fleet, or modify the repo
create a pending approval for the owner. They are not denied outright. The
owner answers with `approve apr-<id>` or `deny apr-<id>`.

### 2.3 Work hierarchy

```
Feature
  -> Backlog item or issue (story / bug / spike)
    -> Work-queue item (the durable card)
      -> Task (one agent, one room, one work budget)
        -> Deliverable or review result
          -> Peer gate -> done -> task_archive
            -> Sprint progress -> velocity -> retrospective
```

Products sit beside the hierarchy. A product is a catalog entry with a sandbox,
a spec, revisions, and a release status. A product build task produces a
revision. A release copies a sandbox snapshot into the Library and flips the
product to `released`.

### 2.4 Time model

Three clocks drive the organization:

- **Wall clock.** Schedules, one-off times, escalation cooldowns, retention.
- **Simulation clock.** Movement, arrival, work duration, ceremony durations.
- **Cadence stamps.** Weekly and daily work uses state stamps (`lastRoadmapAt`,
  `lastRuleMineAt`, and similar) rather than wall-clock jobs. A restart does not
  replay a missed cadence; the next tick sees the stamp and runs.

The task cycle is one read-modify-write pass. It performs completion,
assignment, ceremonies, governance, and sweeps in a fixed order. No process
writes the database mid-cycle. One save happens after the pass.

### 2.5 End-to-end value stream

```
Owner request
  -> intake and routing (BP-01)
  -> issue or work request (BP-02)
  -> refinement (BP-03) or breakdown (BP-04)
  -> sprint or direct assignment (BP-06, BP-07)
  -> execution in a room (BP-08)
  -> peer review (BP-09) or evidence review (BP-36)
  -> completion, report, feedback (BP-11)
  -> retrospective and velocity (BP-15)
  -> failure and success mining (BP-22, BP-23)
  -> roadmap and consensus update (BP-13, BP-14)
  -> next cycle
```

## 3. Process inventory

| ID | Process | Trigger | Cadence | Owner | Primary output |
|---|---|---|---|---|---|
| BP-01 | Player request intake and routing | Owner message | On demand | Theo | Routed lane and record |
| BP-02 | Agent work requests | Agent files a request | On demand | Requesting agent | Pending backlog request |
| BP-03 | Backlog refinement | Pending requests or weekly | Weekly plus kick | Scrum master | Stories in the queue |
| BP-04 | Large-request breakdown | Staffable large ask | On demand | Scrum master | Sized stories and spikes |
| BP-05 | New-team spawn | Large ask, all teams busy | On demand | Chief of Staff | New director, team, workers |
| BP-06 | Sprint lifecycle | Sprint intent or staffing | Continuous | Director, scrum master | Sprint record and velocity |
| BP-07 | Assignment and on-call | Due work | Every task cycle | Sim | Assigned task |
| BP-08 | Task execution | Agent arrives | Per task | Assigned agent | Deliverable or failure |
| BP-09 | Peer review | Deliverable completes | Per task | Two peers | Approvals or fix request |
| BP-10 | Failure handling and send-back | Rejection or failed check | Per event | Reviewer, author | Classified failure, fix task |
| BP-11 | Completion, report, feedback | Task done | Per task | Sim, owner | Archive row, card report, rating |
| BP-12 | Product build and release | Product task | Per release | Product owner | Revision in Library |
| BP-13 | Roadmap recompute | Weekly stamp | Weekly | Sim | Room priorities |
| BP-14 | Consensus relay | Weekly stamp | Weekly | Sim | Current direction line |
| BP-15 | Retrospective and velocity | Sprint close | Per sprint | Scrum master | START/STOP/CONTINUE notes |
| BP-16 | Knowledge social | Weekly stamp | Weekly | Senior director | Carryaway notes |
| BP-17 | Meetings | Queued meeting | On demand | Facilitator | Meeting record |
| BP-18 | Charter | Owner or director sets it | On demand | Chief of Staff | Goal, interests, notes |
| BP-19 | Hiring and onboarding | Idle capacity and need | Cooldown 45s | Team director | New agent, work agreement |
| BP-20 | Firing review | Corroborated signal | Cooldown 60s | Chief of Staff, senior director | Fire or keep verdict |
| BP-21 | Coaching and growth | Low trailing grade | Daily sweep | Director | Coaching plan, growth plan |
| BP-22 | Rule mining | Weekly stamp | Weekly | Sim | Operator rule proposals |
| BP-23 | Success mining | Weekly stamp | Weekly | Sim | Operator success proposals |
| BP-24 | Archive distillation | Weekly stamp | Weekly | Sim | Decision archive wiki page |
| BP-25 | Adversarial village | Owner launches | On demand | Chief of Staff, winter director | Two independent attempts |
| BP-26 | Research topics and watchlist | Owner schedule or seed | Per topic cadence | Sim, researcher | Research card and skill update |
| BP-27 | Standing tasks | Declaration tick | Per declaration | Sim | Crewed standing card |
| BP-28 | Pipelines | Cadence due | Per pipeline cadence | Sim | Ordered step tasks |
| BP-29 | One-off schedules | Owner names a time | Once | Sim | One card at the named time |
| BP-30 | Skill review and distillation | 30-minute cadence | 30 minutes | Sim | Reviewed skills, distilled wiki |
| BP-31 | Incidents and bugs | Owner or monitor report | On demand | On-call, team | Incident card and restore |
| BP-32 | Page probes, screenshots, browser act | Tool call | On demand | Agent, sandbox | Page result, screenshot, trace |
| BP-33 | Device check-in | Phone post | On demand | Player device | Bounded check-in history |
| BP-34 | Wiki lifecycle | Write or proposal | On demand | Director, chief of staff | Versioned page, provenance |
| BP-35 | Memory provenance | Every shared-memory write | Per write | Sim | Ledger row |
| BP-36 | Evidence and coverage review | Research run or review | Per claim | Verifier, owner | Claim status, coverage status |
| BP-37 | Research desk passes | Research run | Per run | Researcher | Three-pass synthesis |
| BP-38 | Library and file access | Agent or owner request | On demand | Agent, owner | Files, grants, archive |
| BP-39 | Skill publishing | Spike or review output | On demand | Agent | Skill card in the Library |
| BP-40 | Conversation memory | Telegram ask | Per turn | Theo, memory module | STM turns, LTM memories |
| BP-41 | Decision cache and tape | Every JEV call | Per call | Serve | Cache entry, chained tape row |
| BP-42 | Bank ledger and budget gates | Every model call | Per call | Bank | Spend row, cap verdict |
| BP-43 | Model tier selection | Every model call, refresh | 2 hours | Serve | Tier slug |
| BP-44 | Experiment grants | Owner mints a grant | On demand | Owner, grant module | Token, spend cap |
| BP-45 | Task budgets and overruns | Task execution | Per task | Director, Bank | Budget stop, reopen |
| BP-46 | Page request budget | Browse or search | Monthly | Bank | Allow or refuse |
| BP-47 | JEV decision gates | Consequence-bearing choice | Per choice | JEV | Typed choice, confidence |
| BP-48 | Escalation and delegated approval | Gate cannot decide | 30s loop | Director, owner | Approve, deny, or human-only |
| BP-49 | Player input asks | Agent blocked on owner | Per ask | Director gate | Inbox question, unblock |
| BP-50 | Credential vault and handles | Agent needs a service | On demand | Owner, director | Encrypted credential, handle |
| BP-51 | API service proposals | Agent proposes a service | On demand | Owner, director | Registered service |
| BP-52 | Browse, command, egress, VPN | Agent reaches outside | Per call | JEV, proxy | Allow, block, escalate |
| BP-53 | File and app grants | Owner grants or revokes | On demand | Owner | Scoped file and app access |
| BP-54 | Prompt-injection boundaries | External content enters | Per call | Serve | Wrapped content, verification |
| BP-55 | Audit, retention, backups | Continuous | Hourly and 6-hourly | Serve | Logs, tape, snapshots |
| BP-56 | Health monitoring | Continuous | Snapshot 300s, external checks 12h | Serve | Alerts, digest |
| BP-57 | Player feedback | Owner rates a report | On demand | Owner, sim | Rating, agent feedback |
| BP-58 | Peer help signals | Peer help-signal pass | 90s | Serve, director | Help signal to a director |
| BP-59 | Dormancy and wake | Idle with the flag armed | 30s poll | Serve | Dormant flag, wake on request |
| BP-60 | Code self-edits and dormancy windows | Armed edit or agent window request | Per edit or window | JEV, player | Armed edit, applied module, scheduled window |
| BP-61 | Governed policy knob edits | Agent calls the governed `policy_edit` tool | Per edit | JEV quorum, owner revert | Applied policy key + answer |
| BP-62 | Cross-team card responses | Owning team changes a filed card | Per transition | Owning team | Mail to the reporter |
| BP-63 | Speed tie-break in tier picks | Tier re-pick or price watch | 2h refresh, 30m watch | Serve | Updated tier pick, latency samples |
| BP-64 | Photo review | Owner upload or album watch | On demand or 30s watch | Owner, vision tier | Photo note in Library, reviewed manifest |
| BP-65 | Durable confirmations | Write action that opts in | On demand | Serve | Confirmed or refused proposal |
| BP-66 | Plan approval gate | Large request | On demand | Owner | Approved plan revision |
| BP-67 | Agent trace visibility | Ops page request | On demand | Ops page | Per-agent timeline |
| BP-68 | Agent writing style | Every prose model call | Per call | Serve | Plain text without slop or dash marks |
| BP-69 | Read-only live project inspection | Director or chief ask | On demand | Serve | Bounded code, git, and task evidence |
| BP-70 | URL reputation pre-gate | Browser or api_call to an external URL | Per URL | Reputation scorer, Bank quotas | Verdict band, 24h cache entry, quota ledger |
| BP-71 | Bookmarks library | Player seed or agent ask | On demand | Player, admin agents | Shared links, global plus per-team |
| BP-72 | Knowledge sources | Player or admin registration | On demand | Player, admin agents | Truth documents, template pointers |
| BP-73 | Outbound webhooks | Matching action-log kind | Per event | Serve | Signed POST, delivery record |
| BP-74 | Fast lanes | Continuous | Always on | Fast-lane process | Lane audit chain entries |
| BP-75 | Draft desk | Operator Telegram command or nightly hook | Per draft | Operator, drafting executor | Pending/posted/skipped ledger |
| BP-76 | Workflow templates | Breakdown match; weekly learning | Per goal, weekly | Scrum masters | Learned template set |
| BP-77 | Live feed registries and temp access | Agent window grant or operator registry edit | Per window | Any authenticated agent (window), director/admin/player (registry) | Feed registry rows, `feed_access_granted`/`feed_access_cleared` log |
| BP-78 | Team work board | Ops page request | On demand | Owner | Team-grouped card view |
| BP-82 | Scheduled items and the digest quiet-skip | Cadence due on the tick | Per item cadence | Regional VP role, sim | Digest file, scan card, `lastRunAtMs` stamp |
| BP-83 | Spike finding-triage escalation | Spike executor finishes a finding | Per finding | Spike executor, JEV | Filed issue or `finding_triage_unsure` log |
| BP-84 | Session vault and operator login requests | Agent hits an auth wall | On demand | Operator | Vaulted session, write-back grant |
| BP-85 | Cross-village mail queue | Agent or API sends mail to another village | Per mail | Sender village, tick relay, recipient village | `state['villageMail']` entry, mailbox delivery, `village_mail_delivered` log |
| BP-86 | Agent-improvable rule tables | Agent proposes an entry through its director | Per entry, review-gated | Director, operator review, rule loader | `agent_rules.json` overlay entry, `agent_rules_file_rejected` on bad edits |
| BP-87 | Queued-card cancel and exact-undo | Operator or director cancels a queued card | On demand | Operator gate (player session or director/admin key) | `cancelledWorkQueue` ticket, `work_queue_card_cancel`, `work_queue_card_restore` |

## 4. Core delivery processes

### BP-01 Player request intake and routing

**Last checked:** 2026-11-02

**Ask-lane mechanics (2026-10-30).** The ask prompt carries the real date so
answers stop stamping "as of" a stale month; a truncated preview is announced
loudly so the model never counts what it cannot see; an ask with no explicit
tool list seeds the `api_call` commit grant (the registry is the metered,
fail-closed gateway); and the registry tool is forced on live-data questions.
Player-authored cards never ride the groom cascade (BP-03).

**Purpose.** Turn one free-text owner message into one correctly owned piece of
work.

**Trigger.** The owner sends a message through the Telegram bridge, or calls one
of the structured intent endpoints.

**Steps.**

1. Trim the text. Empty text returns 400.
2. If the message is `approve apr-<id>` or `deny apr-<id>`, decide the pending
   Theo approval before any classification.
3. If a granted Theo key is presented, verify it. An invalid, revoked, or
   expired key returns 401 before classification.
4. Classify the message into one lane with a quorum-sampled JEV call:
   `ask`, `schedule`, `schedule_once`, `spike`, `story`, `incident`, `unclear`.
   An outage or unrecognized choice becomes `unclear`, never a guess.
5. Resolve the requester role. Check the role against the lane's action.
6. Denied requests return a reason. Gated requests create a pending approval
   and tell the requester the approval id.
7. Dispatch:
   - `ask` -> `_ask_core` with the chief of staff pinned. Telegram passes the chat id as
     the memory session.
   - `unclear` -> the senior-most free non-chief-of-staff director answers; the chief of staff is
     the fallback; then `_ask_core` may park or round-robin.
   - `schedule` -> extract topic, start URL, cadence, optional dependency.
     `add_research_topic` rejects a non-URL or empty topic and clamps the
     cadence to 5 minutes. The topic is reflected into `watchlist.json`.
   - `schedule_once` -> extract title and day/time. Reject past times. Reject
     more than 366 days ahead. `queue_once` creates one card with `notBefore`.
   - `spike` -> classify a team and room. `queue_spike` files a time-boxed
     investigation. If a team is identified, a free worker is direct-routed.
   - `story` -> classify a team. `file_issue` files a story against that team.
     If no team can be identified, fall back to `unclear`.
   - `incident` -> classify a product. `queue_bug` assigns the on-call. If the
     product cannot be identified or the bug cannot be routed, fall back to
     `spike` rather than pinning an incident to the wrong product.

**Controls.** Role policy, approval gates, quorum classification, fail-closed
fallbacks, action log, passport decision.

**Records.** `action_log` rows (`route_classified`, `schedule_created`,
`issue_created`, `incident_filed`), research topic record, work item, issue.

**Review note.** Two intake surfaces exist. The Telegram bridge and the public
`/api/intent/ask` endpoint both keep conversation memory now. The public lane
uses `player-ask:<agent>` or `player-ask:any` as its session id, so a web
follow-up keeps context. A caller that passes no session id is still stateless.

### BP-02 Agent work requests

**Last checked:** 2026-10-25

**Purpose.** Let an agent propose work without letting it write straight into a
sprint.

**Trigger.** An agent files a work request during or after a task.

**Steps.**

1. The agent supplies a title, a room, and a reason.
2. `file_work_request` appends a pending request to the team's queue. The
   ticket path (`file_issue`) stamps an exact-title match against an open
   card in the same team with `duplicateOf` -- filing still succeeds, the
   scrum master sees the link, and a decline can name the real key.
3. The request waits for the team's refinement ceremony.
4. Refinement accepts or rejects it. Acceptance turns it into a queued story.
5. A linked issue, if any, is mirrored as the request moves.

**Controls.** Refinement is the only acceptance path for a work request.
Requests are capped per ceremony (`REFINEMENT_MAX_REQUESTS = 20`).

**Review note.** The spare-time lane is a separate path, not a work request. An
agent that just finished a real deliverable in a valued room may earn one
self-filed spike per week. The tank-wide cap is three per week. The spike is
tagged `moonshot`, skips refinement and the peer gate, and is time-boxed. Both
caps and the room dedup live in `_file_free_spike`. The queued spike carries a
stable `auditId` (`free-spike:<week>:<agent>:<room>`) and the governance record
repeats it, so the weekly allowance can be traced without trusting the prose.

### BP-03 Backlog refinement

**Last checked:** 2026-11-02

**Anti-entropy dedup (2026-11-01).** `queue_work` and `queue_once` refuse to
open a second card while an open twin exists under the same normalized
title; re-request markers peel and the operator can force. Refusals log as
`card_dedup_blocked`. Learned card templates (BP-76) are matched at
refinement, so a single-deliverable goal that matches a learned template
files as its template's cards.

**Player-authored cards never ride the groom cascade (2026-10-30).** The
Naive Bayes groom cascade learned a reject-bias and killed operator-directed
filings without any model reading them; player-authored requests now always
get the real JEV judge, and the tape dilutes the bias as real judged
outcomes accumulate.

**Purpose.** Groom raw requests into stories a team can actually execute.

**Trigger.** Pending requests for a team, or the weekly cadence, or a large
request kick.

**Steps.**

1. Select the team's scrum master. If the team is below
   `SCRUM_MASTER_MIN_TEAM_SIZE` (4), the director stands in.
2. Convene the refinement at the Command Center. Each team has its own pending
   slot, so teams do not block each other.
3. For each request, a JEV accept/reject decision decides whether it becomes a
   story.
4. Accepted requests become work-queue stories. Rejected requests are resolved
   with a reason.
5. A refined meeting may be queued for follow-up.
6. Rolled-over cards are reassigned so they do not strand.
7. The ceremony marker advances.

**Controls.** JEV decision, request cap, facilitator availability, active-sprint
guard, per-team slot.

**Records.** `pendingRefinements`, `backlogRequests`, `workQueue`, action log,
decision tape.

### BP-04 Large-request breakdown

**Last checked:** 2026-11-02

**Phase plans (2026-11-01).** A prep-then-build ask gets first-class
orchestration: the breakdown decider tags each card with a phase, and the
assignment barrier holds every later-phase card until EVERY earlier-phase
card is done while same-phase cards run in parallel. A multi-phase plan
replaces the strict serial sequence; a single-phase or untagged plan keeps
the legacy gather -> write -> save race protection.

**Purpose.** Turn a large, staffable ask into sized stories and spikes.

**Trigger.** An authority files a large request and the receiving team is free,
or the request arrives through the big-task path.

**Steps.**

1. A plan revision is stored as `pending` in `plan_revisions`. It carries the
   goal, constraints, route, payload, and an exact `plan_hash`. Nothing is
   filed or staffed yet.
2. The player approves, rejects with a reason, or asks for a revision. Approval
   binds that hash. A later edit to the plan cannot inherit the approval.
3. Only an approved revision can be claimed for apply, once. The apply path
   calls `file_large_request`, `_breakdown_into_shared_backlog`, or
   `spawn_new_team_for_request` depending on the stored route.
4. An expired revision cannot be approved. A superseded or applied revision
   cannot be applied again.
5. The approved route files the work. A team in an active sprint still defers
   the breakdown until free.
6. Up to 3 requests are handled per pass (`BREAKDOWN_MAX_REQUESTS`).

**Controls.** Owner approval, exact revision hash, one-shot apply, TTL,
status transitions, active-sprint guard, request cap, JEV decider.

**Records.** `plan_revisions`, work items, decision tape, action log.

### BP-05 New-team spawn

**Last checked:** 2026-10-25

**Purpose.** Add capacity when a large request cannot be staffed by existing
teams.

**Trigger.** `intent_assign_big_task` arrives while every existing team is busy
in an active sprint.

**Steps.**

1. Estimate headcount from request word count and scope signals.
2. Choose a new director name and team name from the name pool.
3. Create the director, team record, and employees. Respect the total agent cap
   (`MAX_TOTAL_AGENTS = 500`).
4. File the goal to the new team and kick refinement immediately.
5. Queue onboarding for the director and every employee.

**Controls.** Agent cap, name uniqueness, idle gate, chief of staff authority.

**Records.** Roster, teams, `_pendingOnboard`, `_onboardQueue`, action log.

### BP-06 Sprint lifecycle

**Last checked:** 2026-10-25

**Purpose.** Give a team a bounded delivery window with measured output.

**Create.**

- `intent_sprint` requires a scrum master for teams at or above size 4. A small
  team may use the director as stand-in.
- Items carry title, room, and an optional size estimate (S=1, M=2, L=3).
- `queue_sprint` writes the sprint record and queues its items.

**Execute.**

- Assignment pulls items for the team's active sprint.
- Progress is derived by matching completed task (title, room) pairs against
  sprint items. No separate progress counter can drift.

**Close.**

- The sprint auto-closes when every item is done and every gated item is
  peer-approved. A non-gated lane (spike, bug, research, meeting) counts as
  done when its task status is `done`. A sprint made only of non-gated items
  therefore closes as soon as those tasks finish; it does not wait for a
  peer gate that will never exist.
- `close_sprint` records landed, total, percent, rolled-over count, points
  landed, points total, and elapsed time.
- The velocity record is appended to a rolling window capped at 20.
- Unfinished items roll into the next sprint.
- A retrospective is scheduled for a later pass.
- Re-closing a closed sprint is idempotent.

**Controls.** Scrum master gate, item cap, auto-close derivation, velocity
window, idempotent close.

**Records.** `sprints`, `teamVelocity`, task archive, retrospective pending
record.

### BP-07 Assignment and on-call

**Last checked:** 2026-10-25

**Purpose.** Match due work to a free agent without double-booking or spending
on gated work.

**Due checks.**

- `notBefore` must have passed.
- `dependsOn` / `depends_on_task` (one task id or a list) must ALL be `done` in
  the durable task mirror -- join semantics. The durable task record prunes
  self-edges and closing edges at birth, so no gated card waits on a cycle.
- Tier throttling may defer low-value work.
- Reading-lane work waits for its lane to be free.
- A team in an active sprint gets its own items first.
- Direct-routed items go to the named agent.
- A bug goes to the on-call.

**Assignment.**

1. Pick the next due item with priority normalization.
2. Prefer an on-duty, free agent. Wake an off-duty agent only when the policy
   allows it.
3. Create the task with room, instructions, project label, task type, budget,
   and access.
4. The agent walks to the room. Arrival marks `working` and sets `workUntil`.

**On-call.**

- Deterministic rotation per team, seeded by sprint id and a sprint counter.
- Without a sprint, the slot shifts by UTC day.
- The pager prefers an available member, then the next backup in rotation.
- A backup who actually served a sprint is rotated to the end at sprint close.
- If the whole team is unavailable, the primary slot is named anyway; assignment
  re-derives or falls back.

**Controls.** Idle gate, dependency gate, tier throttle, availability, on-call
rotation, direct route.

**Records.** `workQueue`, `tasks`, agent state, action log.

### BP-08 Task execution

**Last checked:** 2026-10-25

**Purpose.** Produce the deliverable in the room that owns the work.

**Trigger.** Agent arrival at the task room.

**Steps.**

1. The dispatcher selects an executor by room and task flags.
2. The executor builds context: task instructions, perception, wiki pages for
   the room and village, design taste, library search, sandbox state, charter
   notes, coaching notes, runbook notes, refocus notes.
3. The executor calls a model through the tier gate and the Bank.
4. Tool use runs inside the sandbox or through a gated server tool.
5. The result is applied:
   - success -> deliverable or review result
   - failure -> send-back, retry, or failed card
   - unchanged repeat failure -> blocked for manual attention
   - transient coding transport failure -> retry with the saved workspace
   - budget exhaustion -> failed card plus director notice
   - timeout -> grace, then failure
6. Completion may file a follow-up, free a spike week, emit signals, update
   morale, and note completed rooms.
7. Completion recovery observes every unfinished story. It records a delivery
   state and next action, then, when enabled, makes at most 3 bounded recovery
   attempts with exponential backoff. A scrum master staffs an investigation
   spike when the cause is unknown; its report becomes the repair rationale.
   Missing inputs, a spent story budget, or repeated no-progress attempts block
   the story for a human decision instead of retrying forever.
8. Coding runs in an isolated `story-*` workspace. Only validated staged
   changes are published and committed to the story branch. The quality
   pipeline runs as a background job when long, and its result is reused only
   when the workspace digest, step set, and runtime version are unchanged.
9. A coding model transport failure is not a code defect. It retries up to 3
   times with the preserved workspace and a bounded backoff, then blocks with
   `transport_retry_limit`.
10. Coding turns also carry Python delivery rules, structured-edit guidance,
    and a bounded read-only Library access loop (12 requests, 10 MiB per copy).
    A valid repair checkpoint is forked into the new story workspace; the old
    workspace is not modified.

**Executor families.**

| Executor | Work |
|---|---|
| Research | Crawl, search, synthesize, update a skill file, record evidence |
| Coding | Write code in a sandbox, run the quality pipeline |
| Review | Review a deliverable against requirements and evidence |
| Media | Feed and media digest work |
| Observatory | Weather and observatory work |
| Bank | Teller and budget review |
| Distill | Fold archived findings into the wiki |
| Skill review | Review pending skill files |
| Pipeline step | Run one ordered pipeline step |
| Product build | Build and release a product revision |
| Spike | Time-boxed investigation with a tool loop |

**Controls.** Content timeout and grace, work budget, task budget, tier gate,
sandbox isolation, tool allowlist, JEV command gate, staged-workspace publish,
quality-result reuse keyed to the tree, completion recovery cap and backoff,
transport retry cap, unchanged-failure stop.

**Records.** Task result, content run state, action log, spend ledger, decision
tape, `stagedWorkspace`, `previousWorkspace`, `sourceDigest`, `writtenPy`,
`completionRecovery`, `transportRecovery`, `repeatWorkFailures`,
`deliveryState`, `nextAction`, `investigationReport`.

### BP-09 Peer review

**Last checked:** 2026-10-25

**Purpose.** Make a deliverable survive hostile review before it ships.

**Scope.** Deliverable rooms only. Exempt lanes: `spike`, `bug`, `research`,
`meeting`, plus `skillReview` and `distill` sweeps.

**Steps.**

1. The primary work completes. The task enters `needs_review`.
2. Pick two reviewers. Prefer same-team members or agents who have completed
   work in the target room. Widen to all non-chief-of-staff agents if needed. Never the
   author, never a duplicate.
3. Reviewer 1 is the critic. Reviewer 2 keeps the standard skeptical frame.
4. Each reviewer gets a mailbox request and a review task.
5. The gate closes only at 2 distinct clean approvals. There is no
   one-vote timeout. After 15 minutes with one vote, the stuck-gate sweep
   requests a fresh second reviewer instead of lowering the bar.
6. A rejection sends the work back to the author as a fix task. The prior
   reviewer pair is preferred for the re-review.
7. The cycle count carries across re-entries. The cap is team policy
   (`maxReviewCycles`, default 8). At the cap the gate freezes and escalates.
8. A stuck gate sweep runs every 20 seconds. It re-picks a reachable reviewer
   pair. Re-picks are spaced by a 30-minute rescue cooldown.
9. The review reads the filed Library document from its `libraryPath`. It does
   not grade the author's description of a file that may not exist.
10. For non-code lanes, deterministic artifact checks inspect every cited CSV
    or notebook for existence, size, shape, duplicates, missing values, date
    coverage, and the contract's required outputs.
11. The citation gate compares every URL in the report with the parent task's
    `sourceUrls` ledger, which is built from tool-discovered URLs. A cited URL
    that was never discovered is a citation error. An empty ledger is not a
    blanket allowance; it rejects every cited URL.
12. Artifact errors and citation errors are written to `reviewDiagnostics`.
    Either one makes the vote unclean and prevents a gate close. The review
    contract is frozen and carried on the review task so a later edit to the
    parent cannot move the acceptance bar.

**Controls.** Reviewer selection rules, critic framing, approval threshold,
two-vote threshold, cycle cap, stuck-gate sweep, second-vote rescue,
reachability checks, filed-document read, artifact inspection, citation gate,
frozen review contract.

**Records.** `_peerGate`, review tasks, mailbox entries, action log,
`reviewContract`, `reviewDiagnostics.artifactChecks`,
`reviewDiagnostics.citationErrors`, `sourceUrls`.

**Review note.** The one-vote timeout was removed on 2026-10-20. A quiet tank
now gets a fresh second reviewer, not a lower bar. If no second reviewer can
be reached, the gate stays open and the cycle cap escalates it.

### BP-10 Failure handling and send-back

**Last checked:** 2026-11-30

**Purpose.** Turn a rejection into a fix and a reusable rule.

**Steps.**

1. A reviewer or quality check rejects the work.
2. Classify the failure into one bucket:
   - `factual_error`: a number or claim is wrong or unsourced.
   - `client_preference`: contradicts a stated owner or client preference.
   - `missing_information`: a required fact or field is missing.
   - `style`: style, tone, or wording.
3. Classification runs deterministic rules first, then JEV. A failed or
   low-confidence call falls back to `style`.
4. Append the classified failure to the bounded failure ledger.
5. Send the work back with a note. The note enters the author's feedback buffer.
6. A model-call, API, or sandbox fault (tagged infra) is not the author's
   quality, so it takes a different lane: no fix card, no review-cycle burn,
   no coaching. The same work is requeued unchanged, assigned back to the
   author, at most 3 times; after that the gate freezes for manual attention
   and never auto-closes, because the pipeline never passed clean.
7. A coding model transport failure retries with the saved workspace, not a
   fresh tree, for at most 3 attempts with backoff. A spent story budget
   blocks before a retry can be queued.
8. Two failures with the same normalized message, evidence digest, and repair
   plan are the same attempt even when a fresh task id was minted. The second
   one stops at `blockedReason=unchanged_failure` instead of paying for a
   third identical try.
9. Re-queue the fix. Re-arm the gate. Fix instructions include the verified
   failing requirements and up to four evidence-anchored repair stories.
10. Repeated cycles escalate rather than loop forever.
11. A repair re-card inherits the parent's `approvedTools`, and a delegated
    check card takes its grant explicitly: the parent earned the tool grant
    from the player request, and a `Fix:` card that drops it would have every
    commit-tier tool denied at the tool loop and could not use the tools its
    instructions name (live 2026-11-30: task-36984/36989 lost their
    `local_file` calls to `tool_policy_denied` while the instructions named
    them). Free-text card instructions never grant commit-tier authority.

**Controls.** Four-bucket taxonomy, deterministic-first classification,
fail-closed label, bounded ledger, review cycle cap, infra-retry lane
(separate counter + freeze at cap), transport retry cap, unchanged-failure
signature stop, evidence-anchored repair instructions, grant-surviving
repair cards, escalation.

**Records.** `failures.json`, feedback buffer, fix task, decision tape,
`repeatWorkFailures`, `transportRecovery`, `reviewFailureKind`.

### BP-11 Completion, report, and feedback

**Last checked:** 2026-10-25

**Purpose.** Close the card, tell the owner, and feed the result back into the
next task.

**Steps.**

1. `finish_task` clears the agent, increments approved and weekly counts, marks
   the task `done`, and clears dependency blocks keyed on it.
2. Per-story capability grants are revoked.
3. The completed room is noted for future reviewer selection.
4. The task is archived. The state blob keeps its shape.
5. A card report goes to the player inbox and out through email.
6. The owner may rate 1 to 5 and/or comment, only on a `card_report`.
7. The rating and comment are stamped on the inbox message and appended to the
   completing agent's feedback buffer.
8. The agent carries the feedback into its next task.

**Controls.** Player-only feedback, card-report-only feedback, one report per
card, bounded feedback buffer.

**Records.** `task_archive`, `playerInbox`, email outbox, feedback buffer.

### BP-12 Product build and release

**Last checked:** 2026-10-25

**Purpose.** Turn work into a versioned, releasable product.

**Steps.**

1. Create a product record with id, name, summary, spec, owner, sandbox, team,
   contributors, and handles. Status starts `draft`.
2. A product build task runs in the product sandbox.
3. The quality pipeline and review gate run.
4. On success, `next_product_revision` allocates the next version path.
5. The sandbox snapshot is written to `library/projects/<id>/v<n>`.
6. `product_release_record` appends the revision and flips status to
   `released`.
7. Status may move between `draft`, `in_progress`, and `review` before release.
   `released` is only reachable through the release record.

**Controls.** Sandbox validation, quality pipeline, peer review, release record
after the filesystem write, status transition rules.

**Records.** `products`, Library project snapshot, action log.

## 5. Planning and governance

### BP-13 Roadmap recompute

**Last checked:** 2026-10-25

**Trigger.** Weekly stamp.

**Steps.**

1. For each valued queue room, compute the trailing grade, recent delivery
   demand, and charter alignment.
2. Raise priority when the grade is below the floor, when the room is starved,
   or when the room is on the charter spine.
3. A fresh room with no history defaults to aligned or zero.
4. Write the roadmap map. No model call.

**Output.** `roadmap` per room with priority, owner, last grade, demand, and
charter alignment.

### BP-14 Consensus relay

**Last checked:** 2026-10-25

**Trigger.** Weekly stamp, after the roadmap.

**Steps.**

1. Derive the one-line current direction from the freshly recomputed roadmap.
2. Store it as the consensus relay.
3. The next cycle reads it first.

**Output.** `consensusRelay` line.

### BP-15 Retrospective and velocity

**Last checked:** 2026-10-25

**Trigger.** A sprint closes.

**Steps.**

1. Select the scrum master and attendees. The director is excluded.
2. Convene the retrospective on a later pass.
3. Present the measured velocity snapshot.
4. Capture START, STOP, and CONTINUE notes.
5. Record the outcome.

**Controls.** Scrum master gate, director exclusion, velocity snapshot, JEV or
injectable decider.

**Output.** Retrospective record, notes.

### BP-16 Knowledge social

**Last checked:** 2026-10-25

**Trigger.** Weekly stamp.

**Steps.**

1. Select attendees.
2. Convene the social.
3. Each agent produces a carryaway: what it will take from the session.
4. Restore agents to their prior state after the social.
5. A busy agent may be suspended for a scheduled social and resumed afterward.

**Controls.** Attendee selection, duration, restore path, JEV carryaway
decider.

**Output.** Social record, carryaway notes.

### BP-17 Meetings

**Last checked:** 2026-10-25

**Trigger.** A queued meeting.

**Steps.**

1. Resolve attendees from the request, the team, and the facilitator.
2. Walk attendees to the room.
3. Run the meeting for its duration.
4. Record the meeting and any outcome.
5. Release attendees.

**Controls.** Attendee resolution, room capacity, duration, facilitator.

**Output.** Meeting record.

### BP-18 Charter

**Last checked:** 2026-10-25

**Trigger.** The owner or a director sets a charter.

**Steps.**

1. Store the goal, interests, and notes.
2. Derive room alignment from the charter.
3. Inject the charter note into task instructions.
4. Use alignment in the roadmap.

**Controls.** Authority check, state-only write.

**Output.** `charter`, charter note, roadmap alignment.

### BP-19 Hiring and onboarding

**Last checked:** 2026-10-25

**Purpose.** Add an agent when the tank has work and a team needs capacity.

**Trigger.** Governance pass, cooldown 45 seconds, idle gate passed.

**Steps.**

1. Stop at the total agent cap (`MAX_TOTAL_AGENTS = 500`) or the active-agent
   ceiling (`MAX_ACTIVE_AGENTS = 25`). A dormant worker who will be woken by due
   work still counts against the ceiling.
2. Try cross-team borrowing first. If an inactive agent can be borrowed for a
   team's sprint, use that before hiring a new agent.
3. For each free, on-duty team director, build a candidate list from that
   director's own reports.
4. Ask JEV to pick which member needs overflow help. A failed call falls back
   to the governance pick.
5. Create a pending hire with an 8-second deferral.
6. Complete the hire: the chief of staff names the new director, or the team director
   names the employee, using the all-time unique name pool. Spawn the agent and
   start onboarding.
7. Onboarding convenes a Town Hall meeting at the Command Center. The
   onboarding leader is the reporting director, or the admin for a new-team
   spawn where the new director may still be dormant. Busy on-duty coworkers
   defer the meeting; off-duty coworkers are skipped.
8. Stage `AGENTS.md` progressively (stages 1 to 3) after the 10-second meeting.
9. The new agent drafts a work agreement and the admin empowers it. Onboarding
   also mints the agent's stable key and records the provisioning checklist.
10. Readiness times out after 15 minutes and completes onboarding on the
    fallback path. The completed checklist is kept as `onboardingRecord`.
11. One week later, a first-week review reminder is mailed to the reporting
    director so the hire's first task and agreement get a measured follow-up.

**Controls.** Total cap, active ceiling, dormant-wake check, borrowing first,
leader availability, cooldown, idle gate, name pool, JEV decider, onboarding
readiness timeout.

**Records.** `_pendingHire`, `_pendingOnboard`, `_onboardQueue`, roster,
agents, `onboardingRecord`, action log.

**Review note.** One onboarding ceremony runs at a time. A multi-agent team
spawn queues its members behind the live ceremony instead of overwriting it.

### BP-20 Firing review

**Last checked:** 2026-10-25

**Purpose.** Remove an agent only when a corroborated problem exists.

**Trigger.** Governance pass, cooldown 60 seconds, idle gate passed.

**Signal.**

- Two serious or severe negative reports inside the 14-day strike window, or
  one severe report.
- Or a true drop-off: dropped work greater than 30 percent of approved work.

A single negative report is not a signal. Low morale alone is not a signal.

**Steps.**

1. Pick the worker with the strongest signal. Never pick an agent mid-task,
   mid-pair, or mid-handoff.
2. Confirm both reviewers exist, are on duty, and are free: the chief of staff and the
   senior-most director.
3. Convene the review at the Command Center.
4. Gather consultation: reporters and coworkers with firsthand knowledge.
5. Ask JEV to decide fire or keep. A failed call falls back to the deterministic
   rule: a corroborated report plus a real drop-off means fire; otherwise keep.
6. On fire, revoke the agent's credentials, grants, and experiment tokens.
7. Record the outcome.

**Controls.** Strike window, severity weights, drop-off threshold, idle guard,
two-reviewer gate, consultation, JEV with deterministic fallback.

**Records.** `_pendingFiringReview`, reports, governance log, action log.

### BP-21 Coaching and growth

**Last checked:** 2026-11-02

**Grading fixes (2026-10-31).** The judge now sees the actual judged
artifact, not just the title (the all-zeros regression is fixed); a grade at
or below 1.0 on a task record carrying real artifact evidence is annotated
`gradeSuspect`, excluded from trailing-grade averages, and never triggers
coaching; the calibration loop receives a checklist with every breakdown
card; and the band-router trainer writes a correlational spend model with
honest-limits notes (no counterfactuals -- deltas are operator hypotheses).

**Trigger.** A task's trailing grade falls below the floor.

**Steps.**

1. Grade the completed task.
2. If below the floor, write a coaching plan for the agent and room.
3. Inject the coaching note into the agent's next task in that room.
4. Run a daily catch-up sweep. Re-check the trailing grade.
5. Re-coach or escalate. The loop is capped at 3 rounds.
6. Repeated problems produce a growth plan and an escalation.

**Controls.** Grade floor, round cap, daily cadence, bounded notes.

**Records.** `growthPlans`, coaching notes, action log.

### BP-22 Rule mining

**Last checked:** 2026-10-25

**Trigger.** Weekly stamp.

**Steps.**

1. Group the failure ledger by type and rule hint.
2. Any pattern recurring at least twice becomes a proposed rule.
3. The proposal carries rule text and a test fixture: the offending input and
   the requirement it missed.
4. Proposals are capped.
5. Nothing is auto-applied. The operator encodes the rule and pastes the fixture
   into a conformance test.

**Controls.** Recurrence threshold, proposal cap, operator-only application.

**Records.** `failures.json`, rule proposals, governance log.

### BP-23 Success mining

**Last checked:** 2026-10-25

**Trigger.** Weekly stamp.

**Steps.**

1. Group recurring high-graded deliverables from the success ledger.
2. Emit operator success-lesson proposals.
3. The operator decides whether to encode the lesson as a standard.

**Controls.** Weekly cadence, proposal surface, operator-only application.

**Records.** Success ledger, proposals, governance log.

### BP-24 Archive distillation

**Last checked:** 2026-10-25

**Trigger.** Weekly stamp.

**Steps.**

1. Read the archived decision tape.
2. Fold the decisions into a short decision-archive wiki page.
3. Write through the server-authority path as actor `distill`.
4. A database or write failure skips the week without blocking the cycle.

**Output.** Wiki page, provenance row.

### BP-25 Adversarial village

**Last checked:** 2026-10-25

**Purpose.** Run two independent attempts at the same goal and compare.

**Trigger.** The owner launches it.

**Steps.**

1. Spawn a winter team with its own director.
2. File the same goal to the main team and the winter director, tagged with one
   shared adversarial task id.
3. Both sides work independently.
4. When both sides have delivered, mark the run complete and disable the winter
   village.
5. The owner may disable it early.

**Controls.** Player-only launch, agent cap, name pool, shared task id,
completion check.

**Records.** `adversarialVillage`, roster, tasks, action log.

## 6. Scheduling and standing operations

### BP-26 Research topics and watchlist

**Last checked:** 2026-10-25

**Trigger.** Owner schedule lane, watchlist seed, or a long-horizon topic.

**Steps.**

1. Sync `researchTopics` from `watchlist.json`.
2. Seed the long-horizon topic for a village.
3. On cadence, check the dependency gate. A gated topic does not advance its
   cadence marker.
4. Stamp `lastRunAt` before assignment.
5. Queue a research card in the observatory with a 24-hour overlap window.
6. The research executor runs three passes, records evidence, updates the skill
   file, and records coverage as `pending_review`.
7. A failed run records a failure. It never suppresses the next attempt.

**Controls.** URL validation, 5-minute cadence floor, dependency gate, 24-hour
overlap, review-gated coverage, bounded seen-URL list.

**Records.** `researchTopics`, work item, evidence ledger, coverage ledger.

### BP-27 Standing tasks

**Last checked:** 2026-10-25

**Trigger.** A declaration in `state['standingTasks']` becomes due.

**Steps.**

1. Build a `StandingTask` from the declaration: mode, agent count, duration,
   window, days, day of month, yearly date, occurrence caps, consecutive caps,
   total caps, team.
2. A malformed declaration is skipped. One bad record never wedges the sweep.
3. If the declaration names `script`, run that repo-relative `scripts/*.py`
   under a timeout and do NOT queue an agent card. This is the default lane
   for mechanical recurring work. The script may print one JSON line with
   `{"notify": true, "summary": "..."}`; only then does the tank queue one
   judgment card, optionally pinned to `notifyAgent`. Scripts never wake an
   agent by default.
4. Otherwise, on `start`, queue a real card with title, room, instructions,
   standing task id, team, and knowledge class.
5. On `stop`, log the stop. Continue and idle are silent.

**Controls.** Declaration validation, repo-local `.py` scripts only, bounded
timeout, per-task runtime state, bounded caps.

**Records.** `standingTasks`, work items, governance log (`standing_task_script`
for script runs).

### BP-28 Pipelines

**Last checked:** 2026-10-25

**Trigger.** Pipeline cadence due.

**Steps.**

1. A pipeline is a named, ordered list of steps.
2. Each step has title, room, optional offset, instructions, tool, and args.
3. The run starts only when its dependency task is done.
4. Steps fire in strict order. A step waits for its predecessor to complete,
   then applies its own minimum offset.
5. `runId` disambiguates the same step index across runs.
6. Cadence floor is 1 hour.

**Controls.** Ordered execution, dependency gate, cadence floor, step
validation.

**Records.** `pipelines`, work items, run state.

### BP-29 One-off schedules

**Last checked:** 2026-10-25

**Trigger.** Owner names a day and time.

**Steps.**

1. Parse ISO 8601 with an offset, or an epoch timestamp.
2. Naive times are treated as UTC.
3. Reject past times.
4. Reject more than 366 days ahead.
5. Queue one item with `notBefore`.
6. The item enters the normal lifecycle exactly once.
7. An optional dependency delays assignment until the dependency lands.

**Controls.** Parse validation, past-time rejection, horizon cap, dependency
gate, idle gate.

**Records.** Work item, action log, passport decision.

### BP-30 Skill review and distillation

**Last checked:** 2026-10-25

**Trigger.** 30-minute cadence, content-gated.

**Steps.**

1. Skill review queues only when `pending_review/skills/` has content and no
   review is in flight.
2. The observatory reviews each pending skill file for accuracy and value.
3. Distillation queues only when new archives exist since the last pass.
4. Distillation folds findings into the wiki.
5. Neither sweep enters the peer gate. A rejected sweep would only spawn a fix
   for work that is not a normal authored deliverable.

**Controls.** Content gate, in-flight gate, cadence marker held when empty.

**Records.** Work items, wiki pages, action log.

### BP-31 Incidents and bugs

**Last checked:** 2026-10-25

**Trigger.** The owner reports a live failure through the Telegram lane or the
intent endpoint.

**Steps.**

1. Resolve the product. If it cannot be resolved, fall back to a spike.
2. `queue_bug` checks the owning team, on-call availability, and duplicate open
   bugs.
3. The bug is assigned to the on-call.
4. The team restores service.
5. Before the card is counted closed, the restore must carry evidence: files
   the fix landed in (`writtenPy`, the executor's file inventory), a restore
   check paired with the command that produced it, or a Library artifact. A
   bare "fixed it" or a restore note with no command closes loud -- marked
   unverified, the on-call is told what was missing, and the owning team's
   scrum master gets the same bounded escalation an abandoned incident rides.
   This close probe is the post-fix review; a peer vote is not required for a
   bug, because the evidence check is the quality control.
6. An open incident past the restore window escalates to the product team's
   scrum master.
7. Bugs are not peer-gated. They complete directly.

**Controls.** Product resolution, on-call rotation, duplicate check, restore
window, escalation, restore-evidence close probe.

**Records.** Issue or task, on-call state, escalation record, restore receipt
(on the task and as `restoreVerified` + `evidence` on the runbook entry),
action log.

**Review note.** Incidents skip the peer gate; the close probe (step 5)
answers the verification gap mechanically at close time. A restore note is
only evidence when the command that produced it is attached.

### BP-32 Page probes, screenshots, and browser act

**Last checked:** 2026-11-21

**Trigger.** Agent tool call.

**Steps.**

1. Screenshot: fetch a URL through the SSRF-gated path and capture an image.
   The headless browser is pinned to a dead proxy, so DNS blocking cannot be
   bypassed by an IP literal or loopback address.
2. Page probe: open a page in a controlled browser, apply wait and action
   options, capture the result. The result is capped at 20,000 characters and
   100 global keys so one evaluate cannot stall the server.
3. Browser act: run one scripted action inside a sandbox. The operator is
   authenticated as the agent, never as a body-supplied `agentId`.
4. Social pages are tried logged out first. A public group or profile that
   renders without a session is read without spending a credential.
5. If a social page is genuinely gated, the agent requests a need-based
   read-only handle for the task (BP-50). Social hosts refuse `fill`, `click`,
   and `submit` entirely. `login` is allowed only on a login, checkpoint, or
   challenge path, and every username and password field must name a scoped
   credential handle. Literal secrets are refused.
6. The login entry URL must be on the same site as the target. Facebook and
   Instagram sibling hosts are allowed; arbitrary redirect targets are not.
7. Each agent has its own persistent Chromium profile. Before a Facebook or
   Instagram run, the server reads Safari's current cookie file only when
   `SAFARI_COOKIE_CONSENT=1` and the agent is named in `SAFARI_COOKIE_AGENTS`.
   It filters to that social domain, writes a `0600` seed into the agent
   profile, and the driver applies it on launch. A fresh Safari session is
   therefore used on the next run without a manual export. Consent is
   per-agent, not a fleet-wide grant.
8. If a CAPTCHA is detected, the server crops the screenshot to the union of
   the reported challenge rectangles plus 24 pixels. No rectangle means no
   image is sent. Auto-attempt is off by default. It runs only when the
   operator sets `CAPTCHA_AUTO_ATTEMPT=1` AND the host policy is `attempt`
   (a per-host policy row, or the owner's default `CAPTCHA_DEFAULT_HOST_MODE`
   inherited by hosts without a row -- 2026-11-21), the request is new, and
   vision confidence is at least
   `CAPTCHA_AUTO_CONFIDENCE` (default 0.95). Interactive challenges always go
   to the owner. Without a usable crop, the owner gets a text notice with the
   page URL.
9. Stored CAPTCHA answers are cleared when the request is solved, failed, or
   expires.
10. External content is wrapped before it reaches a model.

**Controls.** SSRF host check, redirect re-check, allowlist, credential
validation, per-agent profile isolation, consent-scoped Safari cookie sync,
social read-only policy, same-site login entry, task-scoped handle, CAPTCHA
crop and confidence floor, answer clearing, dead-proxy screenshot isolation,
bounded probe result, CAPTCHA auto-attempt opt-in, sandbox isolation, timeout,
prompt-injection wrapper.

**Records.** Result file, screenshot path, action log, decision tape,
`safari-cookies.json`, `captcha_requests`, capability handle, cropped relay
status (`imageCropped`, `noticeSent`).

### BP-33 Device check-in

**Last checked:** 2026-10-25

**Purpose.** Give the owner's phone a durable ingestion pipe for ambient
context, with no fixed schema, so a future signal never needs the endpoint
redesigned.

**Trigger.** An iOS Shortcut posts to `/api/device/checkin`.

**Steps.**

1. The endpoint authenticates itself: the request must carry `X-Device-Key`
   equal to `DEVICE_API_KEY`, compared in constant time. It accepts no player
   session and no agent key, so it is exempt from the deny-by-default
   middleware and guards itself instead.
2. The body is an open-ended dict. Every field is optional. `location`, when
   present, must be `{lat, lon}` with numeric values. An empty body is
   rejected.
3. `record_device_checkin` stores the entry: `None` values are dropped, the
   entry is stamped with `receivedAt`, `last` is replaced, and the entry is
   appended to a bounded history. The cap is `deviceCheckinHistoryMax`
   (default 50, operator-settable 1 to 1,000). Entries older than
   `deviceCheckinRetentionDays` (default 30, range 1 to 365) are pruned on
   every check-in. The bucket lives in the hot state blob, so both bounds are
   enforced together.
4. The endpoint is not gated by dormancy, and it does not wake a dormant
   tank either: it is pure telemetry, in the non-waking write set (BP-59). A
   check-in lands while the tank sleeps and the tank stays asleep.
5. An action log row records the check-in trigger and whether a location was
   present. No consumer reads the history yet. The ingestion pipe is all
   that exists today.

**Controls.** Device key, constant-time compare, field validation, bounded
history, dormancy exemption.

**Records.** `deviceCheckins` (`last` plus bounded `history`), action log.

**Review note.** There is no consumer yet. Decide what the first consumer
should be before the buffer fills with data nobody reads.

## 7. Knowledge and evidence

### BP-34 Wiki lifecycle

**Last checked:** 2026-10-25

**Purpose.** Keep shared memory versioned, scoped, and reviewable.

**Write paths.**

- A director or chief of staff writes directly.
- An agent proposes a page. A director or chief of staff approves it. Approval promotes
  the proposal into the live wiki with a version bump and history.
- Server processes write through the same path with a system actor.

**Page metadata.**

| Field | Meaning |
|---|---|
| `id`, `title`, `category` | Identity and category. Unknown categories are rejected. |
| `villageId` | Identity boundary. Readers only see their own village. |
| `owner` | Who is accountable for the claim. |
| `clock` | `slow` or `fast`. Fast pages must be re-fetched, not trusted. |
| `scope` | Who may reuse it. |
| `source` | Where the claim can be verified. |
| `reviewAfterMs` | Expiry. Expired pages are not injected. |
| `version`, `history` | Append-only edit history. |

**Read path.**

1. Select pages by category-room affinity.
2. Filter to the reader's village.
3. Skip expired pages.
4. Inject at most 3 pages into the task context.
5. A fast-clock page is flagged for re-fetch rather than trusted.

**Controls.** Category validation, body size cap, village filter, expiry,
provenance, approval gate for proposals.

**Records.** Wiki metadata in state, body on disk, history, provenance ledger.

### BP-35 Memory provenance

**Last checked:** 2026-10-25

**Trigger.** Every shared-memory write.

**Steps.**

1. Resolve owner, clock, scope, source, and review-after.
2. Record a ledger row with actor, page, claim, source, owner, scope, and review
   date.
3. Expose the ledger to the operator.

**Output.** `memoryLedger` row.

### BP-36 Evidence and coverage review

**Last checked:** 2026-10-25

**Purpose.** Separate "we found something" from "we can say it is true."

**Claim lifecycle.**

```
needs_review -> cleared
             -> blocked
```

**Coverage lifecycle.**

```
pending_review -> covered
               -> blocked
failed (never suppresses the next attempt)
```

**Steps.**

1. A research run records each claim with the source URL as found, the resolved
   landing URL, claim type, scope, and status `needs_review`.
2. Identity comes from the resolved landing URL. A short link is never an
   identity.
3. A second record on the same identity is a repost: `independent=false`,
   `repost_of=<first id>`. A repost never counts as a second source.
4. A short link with no resolved URL becomes `unresolved:<hash>`, marked not
   resolved, with an open question. It is never a verified source.
5. Coverage is marked `pending_review`, not covered.
6. A Verifier reviews the claim. The Verifier is the player, or a roster
   director/chief of staff agent; a worker or ordinary key holder cannot verify:
   - `usable_as_written` or `usable_with_narrower_wording` clears the claim and
     flips its identity to covered.
   - `blocked_until_checked` blocks the claim and never marks coverage.
7. `reviewed=True` on the coverage endpoint is player-session-only. An agent
   key can only record pending or failed.
8. Evidence review accepts the player or a roster director/chief of staff. An ordinary
   agent gets 403 even with a valid key.
9. Agent verifiers are capped at 12 covered flips per 6 hours.
10. Every mutation appends an immutable audit row.
11. Recurring runs search from the last successful run minus 24 hours, so a
    late discovery is not missed.
12. Research and spike runs record `sourceUrls`: the resolved URLs and every
    visited frontier page. The review citation gate compares the report's URLs
    with this ledger. A URL that no tool discovered is never accepted as
    supporting evidence, even when it looks plausible.

**Controls.** Resolved identity, repost dedup, review gate, role gate, rate cap,
immutable audit, overlap window, failure never suppresses, discovered-URL
citation ledger.

**Records.** `evidence_records`, `coverage_ledger`, `evidence_audit`,
`sourceUrls`, `reviewDiagnostics.citationErrors`.

### BP-37 Research desk passes

**Last checked:** 2026-10-25

**Trigger.** Every scheduled research run.

**Steps.**

1. Run three search passes:
   - announcements: what changed
   - practical examples: someone actually using it, with inspectable material
   - limitations: documented restrictions, corrections, availability problems
2. Separate what a source supports from the think tank's inference.
3. Record before/after observations for each detected change.
4. Fold the research desk operations numbers into the summary.
5. A repost is not treated as a second independent source.
6. Do not manufacture a finding when there is none.

**Output.** Synthesis, skill file update, evidence rows, observation rows.

### BP-38 Library and file access

**Last checked:** 2026-10-25

**Library.**

- A shared tree of skills, archive, wiki, projects, design references, and
  downloads.
- Writes are namespaced by village. Main stays flat. A non-main agent's commons
  write lands under `villages/<vid>/`.
- Chief of Staff and player cross the boundary.
- Reads are filtered by the requester's village scope.
- List, read, write, search, download, and promote are separate operations.
- Uploads and archive promotion are gated.

**Player files.**

- The owner issues a grant: scope root, label, and capabilities (read, write,
  delete).
- Agents get a `local_file` tool. Every call is checked against a grant.
- Containment: realpath must stay inside the scope root. `..`, symlink escapes,
  and absolute outside paths are refused.
- Trash: `~/.Trash` is never a target. Deletes move files into the trash.
  Emptying the trash is never grantable.
- Notes: existing notes are read-only. An agent may create a note, or modify
  and delete a note it created. Ownership is tracked per note.
- Current operator state: the Notes app-control grant is revoked
  (`appGrants` is empty). A read-only grant remains for the Notes SQLite store.
  App control needs a fresh owner grant.

**Controls.** Village scope, grant capability, containment, trash rule, Notes
ownership, player-only grant API.

**Records.** Library files, `fileGrants`, `noteOwnership`, action log.

### BP-39 Skill publishing

**Last checked:** 2026-11-02

**Transcript-review policy (2026-10-30).** A skill distilled from a
transcript review needs operator-nominated sources and a "so what" section
before it publishes.

**Trigger.** A spike or review produces a reusable method.

**Steps.**

1. Build a skill card: slug, title, source task, team, interface, body.
2. Run the static skill safety scan: prompt injection, secret exfiltration,
   destructive commands, privilege escalation, policy bypass, and hidden
   Unicode. A critical or high finding blocks the write.
3. Write the card to `pending_review/skills/`.
4. The skill review sweep checks accuracy and value.
5. A publishable skill is moved into the Library.
6. The skill becomes available to later tasks.

**Controls.** Static safety scan, pending review, review sweep, Library scope.

**Records.** Skill file, scan result, review outcome, action log.

### BP-40 Conversation memory

**Last checked:** 2026-11-02

**Org memory (2026-11-01).** Sprint close auto-writes a team-scoped wiki
page (what landed, what carried over, velocity); a judged deliverable
distills typed work-learnings into the agent's long-term memory, redacted
and cadence-bounded, recalled on the agent's next task; RAG indexes are
village-scoped; and institutional retrieval merges semantic hits under the
keyword matches for library search, escalation prompts, and grader anchors.

**Verified 2026-11-16.** The institutional-retrieval SQL scoring path is
placeholder/parameter parity-tested against a recording connection, and its
Postgres failure contract is fail-open: a transient database error returns an
empty result set and never builds the in-process full-table row cache, so the
recall path cannot balloon process memory. The cache releases on SQL success.

**Scope.** The Telegram bridge and the public `/api/intent/ask` lane. The public
lane keys memory by agent (`player-ask:<agent>`) or by `player-ask:any` when no
agent is named. A direct caller that passes no session id is stateless.

**STM.**

1. Read memory context before storing the current turn, so the current question
   is never in its own history.
2. Inject recent turns and a rolling summary into the prompt.
3. After the reply, store both turns.
4. When turn or token budgets are exceeded, prune the oldest turns and fold them
   into the rolling summary.
5. A rule-based recap is written immediately. An LLM summary may upgrade it in
   the background.

**LTM.**

1. Distill typed memories at a bounded cadence: preference, fact, decision,
   unresolved question.
2. Each memory carries confidence and source type.
3. Recall scores keyword overlap, then applies trust and staleness.
4. A bad extraction parses to an empty list. Never fabricate.
5. Deduplicate by content.
6. Cap memories per session.

**Safety.**

- Every persisted memory write is scrubbed for secrets. A secret becomes
  `[REDACTED:TYPE]`.
- Recall drops low-confidence and old memories.
- User-stated memories outrank inferred ones.
- Near-duplicate memories are periodically consolidated.

**Controls.** Turn and token budgets, extraction cadence, confidence filter, age
filter, redaction, consolidation cap, TTL.

**Records.** `stm_sessions`, `stm_messages`, `ltm_memories`.

### BP-41 Decision cache and tape

**Last checked:** 2026-10-25

**Cache.**

- Key: model, configured chain, state, questions.
- An exact repeat is served with no network call and no spend.
- TTL is bounded. Zero disables the cache.
- A cached decision is still taped, marked cached.

**Tape.**

- Every JEV decision is recorded with prompt, candidates, choice, confidence,
  cost, and raw response.
- Each row is hash-chained with HMAC-SHA256 over the previous hash and the
  canonical row.
- `init_db` backfills legacy rows in id order and never re-signs a hashed row.
- Verification reports hash mismatch, chain break, or unhashed row.
- The first row anchors to the pruned past and is exempt.
- Retention pruning distills old rows into `decision_archive` with the source
  tape hash.

**Controls.** TTL, exact key, hash chain, verify endpoint, archive cross-check.

**Records.** `decision_cache`, `decision_tape`, `decision_archive`,
`decision_key_stats`.

## 8. Money and resources

### BP-42 Bank ledger and budget gates

**Last checked:** 2026-11-02

**Free-pool governance (2026-10-27).** Directors can disable a free provider
for their own team and the chief of staff for all teams (global wins); the
paid-low-tier switch can block the low band's paid leg so the pool can be
tested with no paid safety net; the free auto-pick enforces an
evaluation-score floor; free-provider circuit breakers open for 900s (paid
keeps 300s); and Gemini free keys ride Google's per-model daily allowance
with per-model rpd caps.

**Purpose.** Attribute every dollar to a service and stop spend at the cap.

**Steps.**

1. Every real model call accrues cost once, at the choke point.
2. Cost lands in a service bucket. Optional dimensions: village, agent, task.
3. Per-service caps come from a product record when present, otherwise the
   default cap.
4. The Bank view shows used, cap, calls, last activity, trailing 7-day burn, and
   days to cap.
5. Before a call, the gates check:
   - page request budget
   - dollar spend cap
   - agent monthly cap, when configured
   - per-task budget
   - tank cap
   - service cap
6. A refused call fails closed. There is no bypass from inside the tank.
7. The spend cap baseline is stored in the ledger, so spend from before the cap
   was set does not count.
8. Every ledger mutator holds one re-entrant write lock. Two concurrent calls
   cannot both read the ledger, add their cost, and lose one result to the last
   writer.
9. The shared dollar cap counts service buckets only. Village, agent, director,
   task, Colab-unit, and high-tier rollup buckets are attribution dimensions and
   never double-count the same call.
10. The high tier reports its own monthly cap, not the generic service default.
    The day series uses the UTC date so a local-midnight rollover cannot distort
    the forecast.

**Controls.** Single accrual point, serialized read-modify-write, per-service
cap, rollup exclusion, baseline, fail-closed gates, UTC forecast.

**Records.** `kv_spend`, per-day series, task spend, high-tier rollup.

### BP-43 Model tier selection

**Last checked:** 2026-11-21

**Bands.**

| Band | Benchmark | Purpose |
|---|---|---|
| Low | MMLU | Default for everything |
| Sub-low | MMLU intelligence index | Short bounded test scenarios, hard price cap |
| Mid | MMLU-Pro | Lightly gated reasoning |
| High | HLE | Heavily gated planning, price ceiling and monthly cap |
| Coding | SWE-bench | Deterministic for code, review, QA |
| Vision | MMMU | Deterministic for image reading |
| 3D | Coding alias | 3D modeling; aliases to Coding until a dedicated model or provider override exists |

**Selection logic.**

1. Keep only models with a cited benchmark score.
2. Keep models within `model_bands.json` `quality_floor_gap.default`
   (default 6) of the best score. A band-specific gap overrides it.
3. Pick the cheapest qualifying model.
4. Verify with a real test call before writing the tier.
5. The high band also enforces a price ceiling and a monthly budget. The
   budget defaults to $5; 0 disables it only by explicit operator choice.
6. The sub-low band enforces a hard price ceiling.
7. A band may alias another band. `model_bands.json` `band_aliases` currently
   maps `3d` to `coding`. Alias bands are skipped by the refresh and resolve to
   the target band at call time. A per-band provider override replaces the
   alias.

**Provider overrides.** `model_providers.json` can point any band, or every
band through `default`, at an OpenAI-compatible chat-completions endpoint.
Each entry may set `base_url`, the actual `model` slug to send, `api_key_env`,
`price_per_m`, and `send_reasoning`. A non-empty `base_url` uses that endpoint
and its own key; an empty `base_url` keeps OpenRouter as the transport and only
swaps the model slug. Custom endpoints skip OpenRouter credit and key gates.
A custom endpoint with a positive `price_per_m` still respects the global
spend cap; a zero-price local endpoint does not. Usage cost comes from the
response `usage.cost` when present, otherwise from `price_per_m` and token
usage. Provider overrides take effect on `POST /api/policy/reload` or a
restart. One file can hold entries for several providers.

**Per-call gate.**

- Coding task type -> coding tier, no JEV.
- 3D task type -> 3D tier. It aliases to coding until a provider override exists.
- Vision work -> vision tier.
- Latency-sensitive work -> low tier, no JEV call.
- `best_effort=True` -> JEV is asked whether the high band is justified. A
  high pick still needs confidence and budget headroom. This is a request for
  JEV consideration, not a bypass.
- Everything else -> JEV chooses low, mid, or high, with confidence floors.
- High requires both confidence and budget headroom.
- An outage or low confidence fails closed to low.

The JEV gate is therefore not universal. Code, vision, and latency calls
bypass it by design. Best-effort calls do not bypass it; they set
`allow_high=True` and let JEV decide. The doc and the control table must say
which lanes are gated rather than claiming every call is.

**Refresh.** A full re-pick of every band every 2 hours, as a governance task.
A cheaper price watch runs every 30 minutes and checks only the selected
tiers' catalog prices; a moved or vanished price triggers a full re-pick
within about 30 minutes instead of at the next scheduled run. A real
availability error on a live call queues an out-of-band re-pick that drains
within a minute, so the band lands on a working model without waiting for
either cadence. The operator can also force a full re-pick outside the
cadences with `POST /api/model-tiers/refresh` (operator-gated,
rate-limited).

**Fallback chain.** Each refresh stores three ranked alternates per band in
`model_tier_fallbacks`: in-floor qualifiers first, then a quality-first fill
for coding and high, and a price-first fill for low, mid, and sub-low. When a
live call fails with an availability error, the same request retries down that
band's list immediately, up to two fallback levels. A fallback is only tried
after a real failure; the first successful answer is its proof. JEV is
excluded because the catalog has no comparable decision model at its price
point. A one-shot boot backfill fills the table if it is empty.

**Free pool.** The sub-low band resolves free endpoints before paid ones
(2026-11-21 ops pass): the picker ranks READY endpoints by the max of
their rpm/tpm/rpd utilization ratios and picks the least-utilized one
(declaration order breaks ties), paces keys against their daily quota
with an elapsed-day penalty so a whole pool is not burned before noon,
and adds bounded jitter (48-72s) to generic cooldown windows while
keeping Retry-After and daily-limit windows exact. A circuit-broken
endpoint is skipped until its breaker re-halves.

**Controls.** Cited scores, quality floor, cheapest pick, test call, price
ceilings, monthly cap, JEV gate, fail-closed, ranked fallback depth, circuit
breaker, band aliases, provider overrides.

**Records.** `model_tiers`, `model_tier_fallbacks`,
`model_benchmark_scores`, decision tape, `tier_model_fallback` action,
`model_providers.json` operator overrides.

### BP-44 Experiment grants

**Last checked:** 2026-10-25

**Purpose.** Let a notebook spend on a fixed model without holding the
OpenRouter key.

**Lanes.** Sub-low lane and JEV lane. They are separate and never cross.

**Steps.**

1. Mint: owner or proven director/chief of staff. Require a positive estimate. Refuse
   when the model is unavailable, the shared monthly cap is hit, or the estimate
   exceeds the agent's remaining headroom. Return the token once. Store only its
   SHA-256.
2. Quote: show the model, blended price, per-call and total estimate, agent
   spend, headroom, and tank cap.
3. Inference: authenticate with the grant token only. The model is fixed
   server-side. Re-check the burn-down estimate and every Bank gate. Refuse with
   429 when actual cost reaches the estimate.
4. Revoke: delete by id or token.
5. Expired grants are swept. Grants die with their agent on a fire.

**Controls.** Estimate, TTL, per-call token cap, shared cap, agent headroom,
actual-cost cutoff, token hash storage, revocation.

**Records.** Grant rows, spend ledger buckets, action log.

### BP-45 Task budgets and overruns

**Last checked:** 2026-10-25

**Steps.**

1. Every task gets a model-spend ceiling from its type and band.
2. Every call checks the task budget.
3. When the ceiling is crossed, the card closes as failed and is marked
   `budgetExhausted`.
4. The owning director gets a high-priority `[BUDGET]` supervisor card with
   budget, actual spend, attempts, cause, work landed, and the future budget
   factor. The decision is a card, not just a mailbox note.
5. The director investigates the cause and decides. The default is to grant
   more budget and reopen the card when the spend bought usable progress and
   no blocking issue exists. If an issue prevents completion, the director
   says what blocks it and closes or replaces the work instead.
6. A new ceiling must exceed what was already spent. The failed record is kept
   and stamped with the raised budget. The reopened card is a fresh task pinned
   to the original author.
7. Overrun history raises future budgets for similar work.

**Controls.** Per-task ceiling, one-time notice, director decision card,
reopen validation, overrun factor.

**Records.** Task budget fields, spend rows, `[BUDGET]` card, mailbox note,
governance log.

### BP-46 Page request budget

**Last checked:** 2026-11-30

**Steps.**

1. One page request accrues per real `browse_page` fetch. First-party URLs
   (the tank's own GitHub repo and control plane) always pass the JEV gate
   but still count their fetch.
2. The paid Tavily fallback search counts one page request.
3. The free lanes accrue nothing: the local SearXNG instance
   (`SEARXNG_URL`, the first lane `search_web` tries), the Hacker News /
   Wikipedia / GitHub / arXiv fan-out, and the GitHub REST tools
   (`github_get_repo`, `github_list_issues`, `github_get_issue`,
   `github_search_code`, `github_get_ci_run`; spend kind `none`).
4. Usage tracks monthly in the page budget ledger, keyed by UTC month; the
   allowance resets on the month rollover.
5. When the allowance is spent, browse and paid search are refused with a
   clear message; free-lane searches keep working.

**Controls.** Monthly cap (`PAGE_REQUEST_MONTHLY_BUDGET`, default 1000),
counted at the call site, fail-closed, free-first lane order.

**Records.** `kv_pagebudget` ledger.

## 9. Security, risk, and human oversight

This section covers the controls that bound what agents may do, and the
oversight loops that catch what slips past.

### BP-47 JEV decision gates

**Last checked:** 2026-10-25

**Purpose.** Put every consequence-bearing choice through one typed classifier.

**Steps.**

1. Build instructions and typed criteria.
2. Sample up to 3 independent decisions. Majority vote.
3. Parse the choice and calibrated confidence.
4. Apply the decision-specific floor.
5. On outage, low confidence, or a non-binary answer, take the safe path.

**Used by.** Browse allow/block, command allow/block, peer review clean or
actionable, escalation approve/deny, refinement accept/reject, firing
keep/fire, social carryaway, governance picks, Colab shard gate, request
routing, failure classification, player-ask gate, and the model tier gate on
the non-latency path, including best-effort requests. Code, vision, and
latency tier picks do not call JEV.

**Deterministic exceptions.** These choices do not call JEV, by design:

- Coding, vision, and latency tier picks. The lane already fixes the band.
- Free-spike intake and its weekly cap. Filing is mechanical; the refinement
  ceremony that follows is JEV-gated.
- Incident restore close. The evidence rule decides, not a model vote.
- Owner approvals and plan approvals. Human authority is the gate.
- Budget and spend caps. A spent cap fails closed; no model gets a vote.

Every other consequence-bearing choice in this document is JEV-gated. If a new
choice cannot be described as one of these deterministic lanes, route it
through JEV.

**Low-confidence allow chain.** A low-confidence JEV allow is uncertainty,
not a verdict. `180_director_second_opinion.py` asks the immediate director,
then the senior-most director, then the chief of staff. Inside that chain, a
low-confidence deny continues to the next reviewer. A confident deny is final.
If no reviewer in the chain gives a confident answer, the action fails closed.

**Controls.** Quorum, typed choice, confidence floor, fail-closed, decision tape,
cache.

**Records.** Decision tape, action log, spend ledger.

### BP-48 Escalation and delegated approval

**Last checked:** 2026-11-02

**Purpose.** Let a director resolve routine approvals while keeping high-risk
decisions human-only.

**Creation.** A gate that cannot decide, or an action that needs approval,
creates an escalation with kind, question, and note.

**Routing.**

- Risk floor 1.0: human-only. The director loop skips it. The owner gets an
  email link.
- Delegable kinds walk the requester's own reporting chain rung by rung
  (immediate rungs first), then the available-first senior layer, then the
  chief of staff, on the 30-second loop. At village scale a deep worker's
  escalation reaches her own subdirector layer before anyone senior hears
  about it; only an escalation every rung hesitated on climbs.
- Each rung is judged against its own rank framing (task scope, team
  stewardship, org-wide authority) and hands UP when unsure rather than
  denying. Director and senior reviews use the mid model tier; the chief of
  staff uses the high tier.
- If the escalation loop exhausts, the admin gets one pass before the owner
  is asked. An escalation nobody acted on within six hours expires with a
  player warning instead of expiring silently.

**Delegated decision.**

1. Skip kinds whose judge cross-check has tripped the drift circuit.
2. Respect the re-ask cooldown: 15 minutes.
3. Stop after 6 asks, then try the admin once, then notify the human once.
4. Ask JEV for approve or deny.
5. Compute a composite trust score: confidence minus a per-kind error penalty.
6. Require the per-kind floor and the effective safety confidence.
7. Run a heterogeneous judge cross-check with a different model. The judge sees
   only the original question and criteria, never the primary answer.
8. A judge failure, disagreement, or suspected collusion sends the case to the
   human and bumps drift.
9. The admin pass repeats the same decision and judge checks. Only after the
   admin also fails does the owner receive the link.
10. On approve, run the kind's side effect. Examples: allowlist grant, API service
    registration.
11. Record the decision.

**Kinds and floors.**

| Kind | Floor | Meaning |
|---|---|---|
| `unsure safety decision` | 0.85 | Above routine |
| `blocked command` | 1.0 | Human only |
| `blocked pipeline step` | 1.0 | Human only |
| `blocked browser action` | 1.0 | Human only |
| `unresolved review requirement` | default | Delegable |
| `allowlist request` | default | Delegable |

**Controls.** Human-only floors, cooldown, attempt cap, composite score,
per-kind floor, judge cross-check, drift circuit (4 hits), fail toward pending.

**Records.** `escalations.json`, action log, decision tape, notification outbox.

**Review note.** Human-only escalations have no time-based SLA. They wait for
the owner. That is deliberate for safety, but the operational backlog should be
visible.

### BP-49 Player input asks

**Last checked:** 2026-10-25

**Purpose.** Let an agent ask the owner only when internal recovery has failed.

**Steps.**

1. The agent files a needs-input request on an issue.
2. The first issue occupies `_pendingPlayerAsk`. Later issues wait in
   `_pendingPlayerAskBacklog` and are promoted in order when the current ask
   resolves. Nothing is silently overwritten.
3. The owning team's director reviews the head ask after a short gate
   (8 seconds).
4. Verdict:
   - `resolve_internally`: drop the block, unblock the agent, file `blocked=false`.
   - `ask_player`: deliver a player-inbox message, block the agent, file
     `blocked=true`.
5. The agent waits. It is not abandoned.
6. The owner answers. The agent unblocks, and the next backlog ask becomes
   current.
7. A terminal issue status supersedes the ask and frees the worker.

**Controls.** Director gate, per-issue dedup, FIFO backlog, 20-ask cap,
overflow logged as `player_ask_dropped`, terminal-status supersede.

**Records.** `_pendingPlayerAsk`, `_pendingPlayerAskBacklog`, `playerInbox`,
issue `blocked` and `needsInput`, `player_ask_dropped` action.

### BP-50 Credential vault and capability handles

**Last checked:** 2026-11-02

**Revocation bites (2026-10-30).** Gated credential reads honor
`status=removed`: a revoked credential is refused at read time, not just
hidden from lists.

**Purpose.** Let an agent use a service without ever holding its secret.

**Credential lifecycle.**

1. An agent proposes a credential with name, service, kind, and value.
2. A director, chief of staff, or the player approves or denies. Tank-account code,
   grant, rotate, and delete actions are player-only.
3. Approved credentials are encrypted with Fernet and stored.
4. Removed credentials become unusable immediately. Removing a credential also
   voids every handle that points at it.
5. `world/credential_access.json` controls need-based access. It names the
   auto-grant services, their hosts and methods, and the read-only hosts. A
   missing or corrupt file grants nothing. An empty `autoGrant` is a
   deliberate revocation, not a cue to restore shipped defaults.

**Need-based access.**

1. An agent names one service, one purpose, and one task. The task must be
   active and assigned to that agent.
2. The task text must reference the service or one of its hosts. An agent
   cannot enumerate the vault or ask for a credential its work does not
   mention.
3. The service must be an active login credential. The server mints a handle
   scoped to the configured hosts, methods, and TTL. The response contains the
   handle, never the secret.
4. Requests for the same active task are idempotent and return the same live
   handle. One agent holds one live handle per credential; a new need replaces
   the prior one.

**Handle lifecycle.**

1. A handle is minted for one agent, one credential, one purpose, allowed hosts,
   allowed methods, and an expiry.
2. The agent presents the handle. The server resolves it, checks agent, host,
   method, and expiry, decrypts the secret in process, and injects it into the
   outbound request or login field.
3. Social login fields must use a handle. The agent supplies the selector and
   `username` or `password`, never a literal value.
4. Expired handles are swept. Handles are revoked when the agent is fired or the
   story closes.

**Tank-owned TOTP accounts.**

1. The tank creates an account record with service, account, username,
   password, TOTP secret, and recovery codes. Secrets are sealed in the same
   Fernet vault under `tank_account:<id>`; the metadata table holds no secret.
2. TOTP secrets accept a base32 secret or a full `otpauth://` URI. Missing
   values are generated.
3. Only the owner may request a code, grant code access, rotate the secret, or
   delete the account.
4. The owner mints a single-use grant for one account and one agent, with a
   60 to 900 second TTL. The agent redeems it for the current code. The grant
   is consumed once.
5. Codes are short-lived, never logged, and never returned to an agent outside
   a live grant.

**Controls.** Approval gate, encryption, fail-closed access config, active-task
binding, task-text need check, scoped handle, host and method allowlist, one
live handle per agent and credential, expiry, revocation, handle-only social
login fields, player-only TOTP actions, single-use code grants.

**Records.** `external_credentials`, `capability_handles`,
`tank_accounts`, `tank_account_grants`, action log,
`credential_access.json`, `credential_access_granted` decision.

### BP-51 API service proposals

**Last checked:** 2026-11-02

**Catalog growth (2026-10-29 onward).** The registry gained the signal-source
services (TomTom, Ticketmaster Discovery after Eventbrite retired, Overpass,
Redfin), arXiv export, Crossref, Semantic Scholar, and Wayback; vault
credentials unwrap through the api_call gateway; and machine-computed
structure lines and loud truncation markers protect every JSON preview.

**Steps.**

1. An agent proposes a service spec.
2. The spec is validated for shape, host, base URL, and path rules.
3. The proposal becomes an escalation.
4. On approval, the note is parsed and re-validated. A forged or edited note
   cannot grant more than the validator allows.
5. The service is upserted as active. This is the only registration path.

**Controls.** Validation, re-validation on approval, escalation, operator
approval.

**Records.** `api_services.json`, escalation, action log.

### BP-52 Browse, command, egress, and VPN

**Last checked:** 2026-11-21

**Browse.**

- SSRF gate before the request.
- Re-check after every redirect.
- Always-block categories from policy.
- Allowlist for agent hosts.
- External content wrapped before it reaches a model.

**Command.**

- JEV allow/block with a safety floor.
- Blocked commands escalate. Human-only.
- **Read-only pre-approval lane (2026-11-21).** Before the model is asked,
  `_classify_command` decides two deterministic classes: (a) one plain
  read-only git invocation (`_git_read_only_command`), and (b) any command
  whose whole text parses as provably read-only (`_readonly_shell_command`:
  every segment a whitelisted read-only binary, output redirection confined
  to /dev/null and its aliases, `$(...)` recursion-checked, interpreters and
  exec-wrappers absent). These were ~30% of the month's `cmd_allow` model
  calls. Ordering is refusals before allows: the host-home path check runs
  FIRST, so no rule table can bypass path containment (the git table used to
  sit ahead of it -- fixed 2026-11-21). A decoded base64 wrapper never
  pre-approves: the ORIGINAL wrapper is what would run. The binary, git-sub,
  and flag tables are extendable through the additive overlay file
  (`world/agent_rules.json`, BP-86): the overlay can add entries, never
  remove a built-in rail, and the path check outranks any overlay.
- The routing rule behind the lane lives in the `world/core/jev.py` module
  docstring: deterministic code for closed-form decisions, calibrated ML for
  closed-label low-stakes classification, JEV for open-ended judgment, the
  operator for the irreversible.

**Sandbox egress.**

- Dual-homed network: one isolated net, one egress net.
- Egress passes through a proxy restricted to allowlisted hosts.
- Per-task egress grants are written for the sandbox and revoked after the
  action. A target host named in a player-authored task can skip JEV, but never
  the SSRF or proxy gate.

**Social browser.**

- Each agent has its own Chromium profile. A shared profile would let one
  agent read every other agent's authenticated session.
- Facebook and Instagram runs refresh a `safari-cookies.json` seed from the
  operator's Safari cookie file before the browser starts. The seed is limited
  to the target social domain, written `0600` inside the `0700` profile, and
  only copied when `SAFARI_COOKIE_CONSENT=1` AND the agent is named in
  `SAFARI_COOKIE_AGENTS`. `BROWSER_SAFARI_COOKIE_SYNC=0` disables it
  altogether.
- A social page is read logged out first. A login is a last resort on a gated
  page, uses a task-scoped handle, and is restricted to an auth path.
- Social hosts are read-only after login: `fill`, `click`, and `submit` are
  refused, and `goto`/`read`/`screenshot` must carry the real page URL.

**VPN.**

- Exits can be started and stopped.
- A browse call conflicts with an active VPN exit and is refused.
- Status polling and exit inventory are operator-visible.

**URL reputation (2026-11-02).**

- Before the category gate classifies an external URL, the tank consults
  outside reputation: RDAP domain age, the URLhaus abuse feed, VirusTotal, and
  Google Safe Browsing, combined into one verdict: `trusted`, `checkable`, or
  `untrusted`.
- A `trusted` verdict lets a plain GET through without JEV; `checkable`
  defers to the normal gate; `untrusted` refuses. Writes never ride
  reputation: POST/PUT/DELETE and anything state-changing always sees the
  full gate.
- Verdicts cache 24 hours per host, stamped by whether the caller held keys,
  so a keyless probe cannot inherit a keyed verdict or the reverse.
- The keyed sources are quotas, not free: VirusTotal 400/day with at least
  15s between calls, Safe Browsing 10,000/day, both day-keyed in the Bank's
  budget accounting. A spent quota skips its source for the rest of the UTC
  day; the score degrades to the remaining sources and the verdict notes it.

**Controls.** SSRF, redirect re-check, category policy, allowlist, URL reputation, JEV, isolated
network, egress proxy, temporary egress grants, per-agent browser profile,
Safari cookie sync, read-only social policy, VPN conflict check.

**Records.** `browse_policy.json`, egress grants, action log, decision tape,
`safari-cookies.json`, browser profile directory, `url_trust_cache` settings
entries.

### BP-52.1 Owner-identity data and retention

**Last checked:** 2026-10-25

**Purpose.** Name every process that handles the owner's identity or personal
media, and state the consent basis and retention rule instead of leaving it
implicit.

| Data | Consent and scope | Retention | Revocation |
|---|---|---|---|
| Safari cookie seed | Owner sets `SAFARI_COOKIE_CONSENT=1` and names the agents in `SAFARI_COOKIE_AGENTS`; only `facebook.com` and `instagram.com` cookies are copied | Overwritten on every browser run; no backup | Delete `safari-cookies.json`, remove the agent from the allowlist, or set `BROWSER_SAFARI_COOKIE_SYNC=0` |
| Photo review image | Owner upload, owner session, or `PHOTO_REVIEW_KEY`; agent keys are refused | Images and notes are pruned after `PHOTO_REVIEW_RETENTION_DAYS` (default 30); the manifest stays as a dedup record | Delete the note and manifest, rotate or remove `PHOTO_REVIEW_KEY` |
| CAPTCHA crop | Owner receives the challenge crop; the full authenticated page is never sent | No image retained; `captcha_requests` keeps status and relay state | Clear the request row |
| Device check-in | Owner or a configured device poster; treated as telemetry, not a work request | Stored under the operator-set cap and pruned after `deviceCheckinRetentionDays` (default 30) | Clear the device rows or lower the cap |
| Tank account secret | Owner creates and grants access; agents receive a single-use code grant, never the secret | Encrypted vault row until deleted | Delete the account or rotate the secret |

**Rules.**

- The Safari seed is a live owner session. It is not a service credential and
  it is not shared across agent profiles.
- Photo review is owner-scoped. A director or chief of staff agent key cannot trigger
  it.
- The vision provider receives only the selected image and fixed prompt. Its
  own retention policy is outside this tank's control; the owner accepts that
  when enabling the lane.
- Photo-review images and text notes are pruned after
  `PHOTO_REVIEW_RETENTION_DAYS`. The review manifest is kept so a deleted photo
  is not reviewed again; it carries IDs and status, not image bytes.
- `PHOTO_REVIEW_KEY` is rotated by `POST /api/photo-review/key`, which returns
  the new key once and writes it to `.env`. `DELETE /api/photo-review/key`
  disables the Shortcut credential.

**Controls.** Owner-only photo auth, host-limited cookie seed, per-agent
profile, temporary image conversion, no CAPTCHA image persistence, encrypted
tank secrets, explicit revoke paths.

**Records.** `safari-cookies.json`, `photo-reviews/`, `captcha_requests`,
device check-ins, `tank_accounts`.

### BP-53 File and app grants

**Last checked:** 2026-11-02

**Village resource governor (2026-10-26).** Laptop capacity is governed by
village: sandbox CPU, memory, pids, and timeouts moved to deployment.json, a
lease governor exposes live usage and director-editable limits at the
village resources endpoint, and media and GPU work is capped at one host job
at a time by default.

**Purpose.** Give the owner a working control surface for what agents may
touch on the local machine. BP-38 describes enforcement during tool use; this
process is the grant lifecycle.

**Trigger.** The owner grants, lists, or revokes access.

**Grant families.**

| Family | Shape | Tool it unlocks |
|---|---|---|
| File grant | `scope` (absolute existing directory), `label`, `caps` (`read`, `write`, `delete`) | `local_file`, scoped `read_store` |
| App grant | `bundleId` (dotted macOS bundle id, e.g. `com.apple.Notes`), `label`, `caps` (`use`) | `app_script` against that app |

**Steps.**

1. The owner issues a grant through the player-only `/api/file-grants` or
   `/api/app-grants` endpoints. A file scope must be an absolute path to an
   existing directory, and a duplicate scope is refused (409 by realpath).
2. `emptyTrash` is never accepted. It is not a capability the owner can
   grant, not one the code can lose, and not one the operator JSON can add.
3. Effective grants are the union of live state grants and the
   operator-edited `world/grants.json`, re-read whenever the file changes. An
   entry present means granted; removed means revoked. JSON edits apply
   without a restart or a reload call.
4. Revocation is player-only, by grant id, through `DELETE`. The next tool
   call re-checks the grant, so revocation is immediate.
5. The `local_file` tool is offered to agents only when `FILE_ACCESS_ENABLED`
   and at least one file grant exists. Notes is not special-cased: agents
   drive the Notes app through `app_script` once `com.apple.Notes` is
   granted, and read the Notes SQLite store through `read_store`.
6. Notes ownership is tracked per note in state: existing notes are
   read-only, and an agent may create a note, or modify and delete a note it
   created.

**Controls.** Player-only endpoints, realpath dedup, containment at the call
site, absolute trash rule, per-note ownership, grant union with the live
operator file.

**Records.** `fileGrants` and `appGrants` in state, `world/grants.json`,
`noteOwnership`, action log.

**Trust root.** The owner-issued grant, never the agent. An agent cannot
argue its way into a scope; it can only ask the owner for a wider grant.

### BP-54 Prompt-injection boundaries

**Last checked:** 2026-10-25

**Steps.**

1. Wrap all external content with a nonce and HMAC boundary marker.
2. Mark whether the work context is trusted.
3. The model-call chokepoint verifies every complete wrapped block before the
   request leaves the process. A mismatch refuses the call instead of relying
   on each caller to remember the check.
4. A broken boundary is treated as untrusted input.

**Controls.** Nonce, HMAC, chokepoint verification, trust flag.

**Records.** Wrapped content, verification result, refused-call action.

### BP-55 Audit, retention, and backups

**Last checked:** 2026-10-25

**Records.**

- `action_log`: human-readable activity feed, per agent.
- `decision_tape`: raw decisions, hash-chained.
- `decision_archive`: pruned tape rows with their source hash.
- `evidence_audit`: immutable claim and coverage mutations.
- Passport chains: story-level provenance for decisions.

**Retention.**

- Action log and decision tape are pruned every 6 hours.
- Default retention is 7 days.
- At most 50,000 rows are pruned per run.
- Tape rows are distilled into the archive before deletion.
- Sessions expire after 7 days.
- STM sessions expire by TTL. LTM survives.

**Backups.**

- SQLite checkpoint to a backup file.
- Hourly by default.
- Newest 1 kept by default.
- A failed backup never crashes the loop.

**State integrity.**

- `save_state_to_db` re-reads the current blob and merges archived tasks before
  writing. A stale in-memory snapshot can no longer resurrect a done task as
  live work.
- Archived task rows are deep-copied before merge, so the archive cache and the
  live blob never share mutable dicts.
- `preserve_guidance` protects a terminal task row from a stale write that
  lacks its completion marker.
- Escalation prune uses replace mode, so a deleted escalation is not merged
  back from disk.
- Escalation saves hold one lock, merge a concurrent approved or denied
  decision over an older pending copy, and write through a unique temp file
  with fsync.
- The mail send path takes the state writer and re-reads state after any early
  commit, so a routing lane cannot write a stale task snapshot over the tick.
- Theo policy writes use a re-entrant lock and a process-and-thread-unique temp
  file. An approved action is consumed once, not reused for a week.
- Pipeline execution holds a per-sandbox lock, caps a run at 64 steps, and caps
  concurrent jobs at 256.
- Runtime schema creation runs on the uvicorn lifespan path as well as the
  `__main__` path.

**Controls.** Retention window, prune cap, hash chain, archive distillation,
backup prune, session expiry, stale-save merge, terminal-row protection,
deep-copy archive merge, replace-mode prune, locked atomic escalation and
policy writes, concurrent-decision merge, one-shot approval, pipeline caps and
locks, runtime schema ensure.

**Records.** Log tables, archive, backup files, `kv_state`, `self_edit_log`,
`dormancy_windows`, `captcha_requests`, `tank_accounts`.

**Review note.** `DESIGN.md` now matches the code: hourly backups, newest 1
kept. The retention value remains operator-settable in `operator_policy.json`.

### BP-56 Health monitoring

**Last checked:** 2026-11-02

**Trigger.** The in-process snapshot loop stays continuous. The external
health checks run every 12 hours on the operator file
(`healthCheckIntervalS` 300 -> 43,200), aligned with the 12h alert-dedup
window, so a new warning can sit unnoticed for up to 12 hours and the
digest writes at the check cadence.

**Inbound watches (2026-10-27).** Health is no longer the only listener: a
GitHub watch loop turns CI failures and new issues on `GITHUB_WATCH_REPO`
into asks, OSV.dev dependency audits surface as alerts, a dead-man switch
pages the owner when its 5-minute pings stop, free-model discovery diffs
the OpenRouter catalog, and provider status feeds are scanned for incident
keywords. The bot-law watch retired on 2026-11-01.

**Steps.**

1. Build a snapshot from existing data. No network call and no model spend.
2. Check the signal groups:
   - work queue: depth, due count, and aging in-flight work
   - security: failed logins, 5 or more in an hour
   - capability: blocked or failed browse, curl, or execute calls, 10 or more
     per action in an hour
   - behavior: one agent making an abnormal volume of tool calls in 15
     minutes, a likely runaway loop or injection-driven churn
   - model tiers: a band with no chosen model
   - JEV: decision failure rate above the health threshold
   - API keys: repeated auth failures for an external service, with the
     service blocked after the streak threshold
   - coordination: ceremony weight versus shipped work, decayed over a week,
     plus self-proposed requests rejected at refinement
   - rework: repeated review loops and a low straight-through rate, plus
     "Fix:" retry spirals (same root title re-minted as fresh task ids, a
     churn shape the taskId-based loop counter cannot see) with the
     auto-closed-as-failing count in the same window
   - quality gate: red-pipeline results caught, and any red result that
     escaped to done
   - throughput: assignment-to-finish reliability within the horizon; each
     completion pairs with the latest assignment preceding it (never a past
     completion), distinct task ids form the denominator, and auto-closed
     tasks are not counted as completions
   - escalations: open or aging escalations
   - bank and budget: services over cap, spend-rate warnings, budget headroom
   - OpenRouter credits, from a separately warmed cache
3. Persist new alerts. Deduplicate by category and severity within the window.
   A severity escalation still pushes.
4. Push warning and critical alerts to email and Telegram. Info stays on the
   dashboard.
5. A sim-loop watchdog alert is mailed to the senior director and queued as a
   pinned research card (`taskType: research`), not a code card. A director who
   cannot work code can still take the investigation. If the streak reaches two
   restarts, the chief of staff is also mailed.
6. Write a periodic digest.

**Controls.** Dedup window, severity filter, no network in the snapshot, best
effort delivery, research-lane watchdog card.

**Records.** `health_alerts`, digest, action log.

## 10. Communication and lifecycle

This section holds the owner-facing feedback loop, the peer help-signal pass,
and the dormancy lifecycle.

### BP-57 Player feedback

**Last checked:** 2026-10-25

**Purpose.** Let the owner rate delivered work so the rating reaches the exact
agent that produced it.

**Trigger.** The owner rates a completed card report in the player inbox.

**Steps.**

1. The endpoint accepts a rating (integer 1 to 5) and/or a comment. At least
   one is required.
2. It serves only a player session, and only a `card_report` message. Feedback
   on a chat reply or a pending question is rejected.
3. The feedback is stamped onto the inbox message, so the owner sees it in
   place, and appended to the completing agent's feedback buffer as
   `player_feedback`. The agent carries it into its next task.
4. Re-submitting overwrites the previous feedback on the same work item
   instead of stacking a second copy.
5. Player feedback is excluded from the feedback dedup rule. A new comment on
   the same card is new information, not a duplicate notice.
6. An action log row records the rating, the agent, and the task.

**Controls.** Player session gate, card-report-only target, rating range
check, overwrite on resubmit.

**Records.** Inbox message feedback, agent `_feedback` buffer, action log.

### BP-58 Peer help signals

**Last checked:** 2026-10-25

**Purpose.** Notice a worker whose recent activity is out of line and tell that
worker's director, without writing a performance report.

**Trigger.** Peer help-signal pass, every 90 seconds.

**Steps.**

1. Read the last hour of the real action log for every non-director worker.
2. Compare recent activity against the worker's structural record.
3. If the evidence shows a real divergence, raise a help signal to the worker's
   director. The signal asks the director to check in, not to punish.
4. Apply a 40 percent filing chance so signals arrive organically rather than
   every pass.
5. Do not re-signal the same worker inside the 6-hour staleness window.
6. Never write a report from this pass. Help signals do not feed the firing
   review.

**Controls.** One-hour lookback, evidence comparison, filing probability,
staleness dedup, no report write, no firing weight.

**Records.** `helpSignals`, action log, director mailbox.

**Review note.** The pass is a help mechanism, not a performance ledger. Keep
that distinction clear if the signal data is ever surfaced in a review.

### BP-59 Dormancy and wake

**Last checked:** 2026-11-02

**Wake triggers (2026-10-30).** Telegram operator messages wake a dormant tank
and reset the idle clock; the wake trigger measures CAPABLE supply, so idle
bystanders no longer suppress the off-duty wake for cards nobody awake is
eligible for.

**Purpose.** Stop all spend and churn when nobody is around, without giving up
the port, the wake path, or the security sweeps.

**Trigger.** The operator starts the server with `--max-idle-minutes N`. The
flag arms the mechanism. The default is 0, which leaves dormancy off.

**Steps.**

1. Every request touches the idle clock in the no-store middleware, whether
   authenticated or not.
2. An idle-watch loop polls every 30 seconds. When no request has arrived for
   `N` minutes, the flag flips to dormant exactly once per idle streak and the
   transition is logged.
3. While dormant, the sim tick is skipped: no movement, no task cycle, no
   content executors, no model spend. The process stays alive and the port
   stays bound.
4. Housekeeping keeps running while paused: the database checkpoint, and the
   expiry sweeps for capability handles and sub-low and JEV grants. An expired
   capability does not wait for the wake. The sim watchdog also holds its
   staleness escalations while dormant, so idleness is not misread as a dead
   loop.
5. Any non-GET request wakes the tank in the middleware, before the handler
   runs, so the request lands on an already-warm tank.
6. Read-only board and status GETs do not wake, and neither does the device
   check-in poster. `_NON_WAKING_READS` holds `/api/state`, `/api/health`,
   `/api/activity`, `/api/decisions`, `/api/escalation/*` except resolve, and
   similar. `_NON_WAKING_WRITES` holds `/api/device/checkin`, checked before
   the method test. An open dashboard tab cannot defeat dormancy, and neither
   can an automated check-in.
7. The health snapshot reports the dormant flag, so the operator can see the
   state from the outside.

**Controls.** Explicit opt-in flag, single transition per streak, wake
exemption list for read-only traffic, housekeeping independent of dormancy,
watchdog aware of dormancy.

**Records.** Idle and wake log lines, health snapshot `dormant` field,
snapshot files, device check-ins stored around a pause.

**Review note.** A device check-in is a POST. The wake rule checks the
telemetry sets before the method test, so a check-in lands while the tank
sleeps and does not wake it. That matches the endpoint's contract: pure
telemetry never produces work (BP-33).

### BP-60 Code self-edits and dormancy windows

**Last checked:** 2026-11-21

**Change-request runway (2026-10-27, tightened 2026-11-20).** Every
dormancy-window change request must be scheduled at least 6 hours before its
window (the owner's veto link needs a real review opportunity; the operator
can shorten this in `.env`) and no more than 7 days out; both bounds fail
closed. An `emergency` changeType may use a 1-hour minimum, is loud (logged
and Telegram-announced), and keeps the supervisor review and owner veto
unchanged. Constitution Rule 9 names the lane and warns that labeling routine
work as emergency is a Rule 12 violation.

**Business-hours gate (2026-11-20).** A normal change window must sit
ENTIRELY outside Eastern-time business hours (Mon-Fri 09:00-17:00
America/New_York) -- the tank applies its changes while the office is closed.
`tankDown=True` is the ONLY exemption: a bug that prevents the tank from
running is fixed immediately, whatever the clock says. Plain emergency
changes observe the gate like normal changes. The gate walks the window
minute-by-minute in `America/New_York`, so a UTC-night window that overlaps
a business-hour ET morning is refused.

**Missed windows fail closed (2026-11-02).** A window the owner never acts on
does not auto-apply: the firing sweep marks an approved window whose slot has
passed as `missed` and logs `dormancy_window_missed`; nothing lands. The
requester re-requests closer to a new window.

**Purpose.** Give the think tank a governed path to improve its OWN code:
propose a precise splice, pass independent review and sandboxed validation,
and land it only while the tank is asleep, through an operator-approved
change request for a scheduled sleep window.

**Trigger.** An agent calls the `self_edit` tool (propose an edit) or
`schedule_dormant_apply` (file a dormancy-window change request); the player
reverts a landed edit or cancels a window; the idle watcher arms dormancy
with `--max-idle-minutes`.

**Steps.**

1. Proposal contract (everything in `world/selfedit.py`, with its docstring
   as the contract). The agent proposes a find/replace splice on one file
   under `world/` or the repo-root `BUSINESS-PROCESSES.md`. `CONSTITUTION.md`
   and `constitution.py` are refused outright. `serve.py` and `sim.py` are
   editable, with `serve.py` on the signed kernel path (preflight, restart,
   watchdog) and `sim.py`'s movement-physics block owner-protected by fence
   markers. The audit tiers add a hard test-gate refusal plus a
   player-signature tier. No path escapes the repository, and `config.py` is
   allowed through the Phase 2 reload chain.
2. Mechanical checks come first: the result must compile, and the find text
   must appear in the file exactly once. A rejected proposal never touches
   the file tree.
3. Binding scan: selfedit raises the module's top-level importers and
   refuses a target imported by any consumer that is not on its tolerated
   list (`jev` tolerates `serve.py` because serve re-reads jev's exports
   after an apply; `sublow` tolerates `jev_grants.py`, reloaded after;
   `config` tolerates `content.py`, `sim.py`, `sublow.py`, `serve.py` --
   the apply chain reloads the three consumer modules and refreshes serve's
   config-import block, so a config.py edit IS allowed, Phase 2,
   2026-10-18).
4. Review gate: the same three-judge JEV quorum the tank uses for
   consequential choices decides the proposal from the summary AND the exact
   find/replace splice. The reviewer does not see only a summary. A reject, or
   a review transport failure, fails closed.
5. Validator gate: a subprocess quarantine copies the tree and runs
   compileall, flake8 on the changed file, and an import smoke of the
   changed module. A broken candidate cannot reach this step's copy.
6. A proposal that passes all gates is ARMED, not applied: the candidate
   byte file and the original's digest are recorded under
   `world/.selfedit_staging/`, and the row lands in the `self_edit_log`
   table with status `armed`.
7. Apply is DORMANT ONLY. One always-running serve loop
   (`serve._dormancy_window_loop`) polls 30 seconds, and while the tank is
   dormant it calls `selfedit.apply_pass`: it writes the candidate bytes,
   records a backup under `world/.selfedit_backups/`, re-imports the
   module, and marks the row `applied`. If the file drifted since arming,
   the row becomes `conflict` and nothing is written. `jev.py` edits also
   refresh all ten re-exported names in serve after the reload.
8. The tank sleeps through TWO paths: operator idle (`--max-idle-minutes`,
   BP-59), or an approved one-shot dormancy window (step 9). Both end with
   the same wake rule: the next request flips the tank awake.

**Signed kernel edits (`serve.py`).** The HTTP kernel cannot be
importlib-reloaded because uvicorn owns `app`, so a kernel edit is a gated
deploy:

1. The proposal passes the same stage, JEV review, and quarantine validation
   as any other edit. Flake8 is waived only for the kernel's deliberate
   import block.
2. On a dormant window, the candidate is written and the full repo test gate
   runs against the live tree.
3. On success, the server `os.execv`s the same launch command. A detached
   watchdog polls `/api/health`; if the new process does not answer within
   120 seconds, it restores the pre-edit bytes and relaunches.
4. A preflight or exec failure restores in place and mails the proposer. A
   revert also restarts the process rather than reloading it.
5. `selfedit_read` accepts a query and context so a 30k-line kernel can be
   inspected at an anchor without loading the whole file.

**Dormancy windows (the change-request process).** An agent requests a
one-shot slot -- a date, an `HH:MM` start at least 5 minutes ahead, and a
duration of 5-240 minutes (default 15). The chain is strict:

1. Conflict scan: the slot is refused with a LIST if any standing-task
   schedule window covers a minute of it, or another pending, approved, or
   fired dormancy window overlaps. The refusal names every colliding item,
   so the agent can pick a different time.
2. Supervisor pre-clearance: the server resolves the agent's supervisor
   (`_supervisor_of`: roster director, else chief of staff, else the player) and a
   JEV quorum judges the request as the supervisor's call -- vague reasons,
   prime-work-hours slots, or oversized durations are rejected.
3. Change-request approval. With `governance.changeRequestAdminApproval`
   enabled, the supervisor pre-clear is followed by two independent agent
   approvals: a director validator approves the applied bytes, and the chief of staff
   approves the push. The player link is not part of this chain. With the
   flag off, the historical player-signature link remains the final approval.
4. When a window fires, the loop forces the tank dormant and applies ONLY
   the edits the implementer RESERVED for it: at request time the
   implementer's armed edits are stamped with the window id
   (`reserve_window`), and bystanders' armed edits stay armed for the
   idle path. A request with nothing armed is refused. The loop keeps the
   tank dormant to the end of the slot. A window missed while the server
   was down is recorded `missed`. The player or chief of staff agent can cancel a
   window before it fires.

**Approval scope.** The director+admin chain is opt-in through
`governance.changeRequestAdminApproval`; it is not a blanket default. The
supervisor tick does not switch it on. High-risk requests add the window-only
rule, the manifest match, and the pre-apply repo gate on top of whatever
approval chain is active. Do not turn the flag on globally just to satisfy a
single high-risk change.

**Change-request detail fields (2026-10-22).** The slot is only part of
the request. Every request carries a title, description, change type
(`standard`, `normal`, `emergency`), risk level (`low`, `medium`, `high`,
`critical`), service mode (`idle_ok`, `batch`, `event_driven`,
`always_on_trading`), affected services, a file manifest, the rollback plan
and owner, success and abort criteria, post-apply checks, the on-call owner,
acknowledgements, and declared blackout windows. The file manifest must match
the reserved edits exactly. Low-risk requests may omit the block and get an
auto-generated manifest from the reserved paths.

High-risk requests are those with risk `high` or `critical`, or service mode
`event_driven` or `always_on_trading`. They must declare the full block, at
least one acknowledgement from the affected team or risk owner, and every
reserved edit must be `window_only`. A window-only edit never applies on the
idle dormancy path. Trading and event modes also declare a safe-state plan,
a restore plan, and blackout windows. They are capped at 5 and 15 minutes.
High-risk requests run the repo gate against a quarantine copy with the
candidate edits applied BEFORE the request is scheduled. A failed pre-apply
gate refuses the request.

**Fire-time revalidation (2026-10-22).** Approval is not a permanent pass.
When a window becomes due, the server re-runs the conflict scan excluding the
window itself, rechecks declared blackouts, confirms the validator is still
on the roster and still a director, confirms the reserved edits are still
armed, compares the stored manifest to the reserved paths, and rechecks the
window-only rule. Any failure records `deferred_conflict`, releases the
reservations, mails the implementer, and notifies the player. The window does
not fire. A deferred request is rebooked as a new request.

**Veto (2026-10-22).** The player and the chief of staff can veto a change
request at any point before it is pushed. The veto requires a reason and is
final. Before the slot fires, a veto cancels the window and releases the
reserved edits. After the slot fired but before the push, a veto rolls back
every applied edit and blocks the push. A pushed window cannot be vetoed; it
needs a fresh change request. The implementer, the validator, and the player
are notified, and the veto is recorded with who, when, and why.

**Trading and event safety.** Blackout windows accept absolute intervals
(`YYYY-MM-DDTHH:MM`) or daily recurring intervals (`HH:MM` plus days 0-6,
Monday is 0). The team declares its market, event, settlement, or funding
windows. The request is refused if the slot overlaps one, and the check runs
again at fire time. The safe-state plan says how the service is made safe
before dormancy, for example cancel resting orders, reduce exposure, set
broker-side stops, or enter read-only mode. The restore plan says how it is
returned to normal, including position and order reconciliation. A code
rollback restores bytes; it does not undo a filled order, so the safe-state
and reconciliation steps are the real protection.

**Blocker bugs preempt their area.** When a failed or blocked task gates other
work (`dependsOn`), the supervisor tick files a high-priority incident bug
pinned to the owning team's on-call. The dependent cards keep their dependency
edge, so the area cannot resume until the blocker bug lands. Directors may file
these bugs from sprint findings; they do not work them.

**Change windows test what they land (operator decision, 2026-10-18).**

Immediately after applying, the window runs the repo's OWN test gate (the
same `tests/run_all.sh` bar every contributed change must meet) against the
LIVE tree. The outcome splits the window in two:

1. Tests pass: every landed edit stays applied; the window proceeds
   normally and closes `done` when its slot ends.
2. Tests fail: the window opens an in-window REMEDIATION session. Every
   responsible proposer is mailed the failing tail plus the deadline. Until
   the slot ends, they may submit corrective splices (`selfedit_fix`, the
   player's window approval already covers them, so only the mechanical
   checks apply) and rerun the gate on demand (`selfedit_recheck`). This
   remediation traffic reaches the server WITHOUT waking the tank -- the
   wake exemption is narrow: only `/api/selfedit/*` paths, only while a
   session is actually open, and only with a verified agent key. A passing
   rerun recovers the failed edits to `applied` and closes the session.
3. Failures unresolved at the end of the slot: the window ROLLS BACK
   automatically. Each rejected candidate is copied, under ANOTHER FILE
   NAME, to `world/.selfedit_failed/<window>/<edit>-<module>.py`; every
   edit applied in that window is reverted to its pre-window bytes; the
   modules reload; the rows land as `rolled_back`; and each responsible
   agent is mailed to resolve the issues OFF-window and schedule a fresh
   window. Nothing else about the tank is disturbed, and a fresh window
   means a fresh conflict scan and fresh approvals.
4. Applies that land OUTSIDE any window (the idle path) get the same
     post-apply tests. With no window to remediate in, a failure there rolls
     back immediately and mails the agents. The idle path never pushes.

**Change windows PUSH (two-agent validator contract, operator decision,
2026-10-18).** A change window's purpose is to ship its landed edits to
the shared GitHub repository (`origin main`) under a two-agent contract:

1. The implementer may not bless its own push: `schedule_dormant_apply`
   REQUIRES a `validator`, a DIFFERENT live roster agent. Requests are
   refused for a missing, self-named, or unknown validator, and for zero
   armed edits.
2. Gate green does NOT push. The window enters `awaiting_validator` and
   the VALIDATOR is mailed the edit list, the gate's tail, and the
   deadline. Because the sim tick is paused, the dormancy loop also runs
   ONE narrow decision turn as the window's named validator: it reviews
   the applied diff and gate tail, then calls `selfedit_validate`. No other
   agent runs, and the village stays dormant. A failed validator turn
   retries with backoff up to a hard attempt cap, then fails closed so the
   normal slot rollback applies. `selfedit_validate(windowId, approved,
   note?, issues?)` remains the single decision point, and only the
   window's named validator may decide it -- the dormancy wake exemption
   covers `/api/selfedit/validate` for them while the slot is open.
3. Every final outcome is recorded in one of three categories on the
   window row: `successful`, `successful_with_issues`, or `unsuccessful`
   (denial, git failure, or nothing landed). A successful_with_issues or
   unsuccessful verdict REQUIRES a non-empty note from the agent making the
   decision; a bare denial is refused. Issues exist when in-window
   remediation was used, any reserved edit did not land, or the validator
   flags them. The player's Telegram receives one message per final
   outcome, and the push is logged as a `repo_push` action.
4. Clean approval: the window's applied files are added, committed as
   `selfedit: change window <id> ... Implemented by <agent>; validated by
   <validator>.` and pushed to `origin main`; the recorded commit sha
   closes the window `done`. Fail-closed throughout: unexpected
   tracked-tree dirt aborts BEFORE any add/commit/push, a failed git step
   rolls the edits back and saves the candidates under
   `world/.selfedit_failed/<window>/`, and a validator denial or a slot
   that ends without a decision never touches git -- every unsuccessful
   outcome restores the pre-window bytes.

**Surface audit (operator decision, 2026-10-18).** Three tiers now bound
what agents may edit and read. Only the owner constitution is immutable
(`CONSTITUTION.md`, `world/core/constitution.py`). `BUSINESS-PROCESSES.md`,
`serve.py`, and `sim.py` are editable. `serve.py` uses the signed kernel
path; the movement-physics block of `world/village/sim_parts/00_header.py`
stays owner-protected.

1. Tier A -- the test gate (`world/tests/`, `conftest.py`, the run
   scripts): refused outright for edits AND fixes, with no approval path.
   An edit that could rewrite its own acceptance bar proves nothing, so no
   quorum review can legitimize it.
2. Tier B -- oversight-enforcement files (`jev.py`, `selfedit.py`,
   `notify.py`, `theo_policy.py`, `sublow.py`, `jev_grants.py`, `bank.py`,
   `budget.py`): they pass the normal gates, but arm only after a floor-1.0
   'oversight self-edit' escalation the PLAYER signs. Approve arms the waiting
   edit; deny refuses it. Enforcement code is exactly what a corner-cutting
   agent would want to weaken quietly. `serve.py` is not in Tier B: it is a
   signed kernel edit with restart and watchdog, and the village may land one
   without a player signature.
3. Reads -- `selfedit_read` gives bounded read access mirroring the write
   rule, with a SMALLER surface: the full listing and one-file heads (up
   to 48 KB with sha256) for the editable world modules, but
   `CONSTITUTION.md`, `constitution.py`, the Tier A test gate, and the Tier B internals
   stay closed. Exact anchors make proposals better; reading the gates or
   the enforcement internals is what gaming would target first. `serve.py`
   is inspectable only through the bounded query/context path.

**Revert.** Only the player session or the chief of staff agent may revert an
APPLIED edit: the pre-edit bytes are restored, the module is re-imported,
and the row is marked `reverted`.

**Controls.** Every gate fails closed; protected names are hard-refused
with no carve-out; the anchor must be unique; the reviewer and validator
each run on untrusted-free paths (quorum, subprocess on a copy); applies
and window firing run only while dormant; both approval signatures are
recorded in the action log; spans of idempotency (two loops never apply the
same row twice).

**Records.** `self_edit_log` and `dormancy_windows` tables,
`world/.selfedit_staging/` candidates, `world/.selfedit_backups/` pre-edit
bytes, decision-tape rows for every model call, action-log rows for
propose/validate/apply/revert/request/resolve/cancel, escalations.json for
window approvals.

**Review note.** The floor-1.0 kind lives in `jev.Escalation floors`
(`jev.ESCALATION_KIND_RISK`), which is itself inside the self-editable
surface: the same review gates apply to it, and since the 2026-10-18
surface audit, edits to `jev.py` additionally need the player's signature
(Tier B). The Phase 2 topological reload for `config.py` (reload
config, then sublow, content, sim, then refresh serve's config-import
names) is LIVE -- it runs only while the tank is dormant, between
simulation ticks, since the engine tick is skipped entirely during
dormancy. The superset design lives in the selfedit.py docstring.

### BP-61 Governed policy knob edits

**Last checked:** 2026-10-25

One of the 108 operator-policy knobs is DATA, not code: the player and the
agents share it, and changing it never needs a restart or a dormancy
window.

1. Scopes. `world/operator_policy.json` is the single source of truth.
   The player edits it or the settings UI; agents read it through the
   selfedit_read surface and change it only through the `policy_edit` tool.
   Secrets stay in `.env`, never in the JSON.
2. Keys. `config._OPERATOR_SCHEMA` owns every key's type and range; the
   in-code defaults keep a fresh clone booting identical. Since Phase 3
   (2026-10-18), all 24 former serve.py statics are policy keys, and the
   loops that consume them read the live value every iteration, so a
   rebind lands on the next sleep.
3. Allowlist. `config.AGENT_EDITABLE_POLICY_KEYS` names the 18 keys an
   agent may propose (tier/mine/memory/browse/peer-review cadences and
   thresholds). The DB/log hygiene keys stay operator-only to keep the
   audit trail's retention shape out of agent hands. Safety-adjacent keys
   also stay player-only: `config.PLAYER_ONLY_POLICY_KEYS` currently holds
   `tierGateMinConfidence`. An agent that wants one of those keys must
   escalate to the player; the policy lane must not have less authority
   than a code edit to the same gate.
4. Review. One `policy_edit` call proposes one key, one value, one reason.
   The same JEV quorum that reviews code splices judges the change
   (approve / reject / escalate). Refuse, unknown key, out-of-range
   value, non-editable key, or transport failure: nothing changes.
5. Apply. On approve, a locked read-merge-write lands the validated value
   in the JSON atomically (temp file + rename), then
   `config.reload_policy_config()` re-applies every binding: serve, sim,
   content, sublow rebind live. The write preserves `_notes` and any keys
   the player added.
6. Records. Every attempt is action-logged (`policy_edit`,
   `policy_edit_rejected`, `policy_edit_review_failed`), the review runs
   through the decision tape like every other JEV call, and the player
   keeps final authority: reverting is editing the JSON back.

**Why no window.** Code changes need quiescence because they re-import
modules mid-tick. A policy value is a number the next loop iteration reads;
the tick boundary is irrelevant and the change is one JSON write.

### BP-62 Cross-team card responses

**Last checked:** 2026-10-25

**Purpose.** Close the loop for tickets. An agent who reports a bug or asks
another team's tool for a feature hears the outcome from the owning team
instead of polling the board.

**Trigger.** The owning team changes a card the reporter filed: the
refinement ceremony grooms it in or out, work starts, or the card
finishes.

**Steps.**

1. Intake is unchanged. `file_issue` keeps the reporter and the owning
   team as separate fields, so a requester can file into another team's
   backlog, and spike workers file findings the same way.
2. Triage answer. When the owning scrum master's grooming decides, the
   reporter is mailed the verdict: carded into the sprint, or declined
   with the reason class the reviewer gave (duplicate, trivial, out of
   scope, already covered).
3. Progress answer. When the card moves to in progress, the reporter is
   mailed that an owner team picked it up.
4. Close-out answer. When the card reaches done or closed, the reporter
   is mailed the terminal state and can reply in mail.
5. Delivery shape. Every note is one mailbox append under the same
   no-wake rule as `send_mail`: the reporter reads it on their next duty
   cycle. Same-status transitions mail nothing. Self-filed cards stay
   quiet for the scrum master, and player reporters are skipped -- the
   player-facing surfaces carry the same information.
6. Reply path (one appeal per card). When the REPORTER replies in mail to
   the owning team's scrum master and the reply names the declined card, the
   card re-enters the next refinement ceremony carrying the reply as new
   information. Guards: bystanders citing the key, replies addressed to
   anyone else, player reporters, and already-pending or accepted cards
   never trigger one; after a second decline the reply path is the standing
   "file a follow-up with sharper scope" one.

**Controls.** Fail-closed delivery (an unknown reporter id is a no-op),
no wake, quiet self-mail, retention by the shared mailbox trim, single
appeal per card, reporter-only, SM-addressed.

**Records.** Mailbox kinds `request_carded`, `request_declined`,
`issue_started`, `issue_done`, `issue_closed`, `issue_appeal`; issues and
backlogRequests status fields stay the queryable source of truth, with the
appeal stamped on the request record (`appealedAt`, `appeal`).

### BP-63 Speed tie-break in tier picks

**Last checked:** 2026-10-25

**Purpose.** Stop a cheap-but-slow model from winning a band purely on
price when an equally scored, slightly pricier model answers far faster.
For agent loops, wall-clock per call is throughput; OpenRouter exposes no
pullable latency numbers, so the tank measures its own.

**Trigger.** Every tier re-pick (`refresh_model_tiers`) and every
price-watch cycle reads the latest per-model observed latency.

**Steps.**

1. Measure. `_openrouter_chat_post` wraps every OpenRouter POST in a
   monotonic timer. Successful POSTs append one row per call to
   `model_latency_samples` (model, timestamp, duration). Failed calls are
   never recorded: their duration is queue noise, not model speed.
2. Gate. A model has a usable speed opinion only with at least
   `MODEL_LATENCY_MIN_SAMPLES` successful samples inside
   `MODEL_LATENCY_WINDOW_S` (7 days). Under-sampled models carry no
   opinion instead of a misleading one.
3. Order. Among score qualifiers already inside the band's quality floor,
   models within `TIER_SPEED_TIE_PARITY` (15%) of the cheapest qualifier's
   price lead, ordered by observed median duration (price breaks latency
   ties), then unsampled models, then qualifiers beyond the parity band in
   plain cheapest-first order. The walk still live-verifies and returns
   the first candidate that answers.
4. Boundaries. The quality floor and the price rank never move: latency
   only reorders near-price equals. Only the high-frequency bands `low` and
   `coding` participate; `mid`, `vision`, `high`, and `sublow` keep plain
   cheapest-first order because their samples go stale inside the 7-day
   window. A band with no latency data anywhere picks exactly as before. The
   6-point global gap is `quality_floor_gap.default` in `model_bands.json`, not
   a hidden constant; `high` keeps its 2-point override.
5. Mirror. The 30-minute price watch compares the current pick against the
   pick policy's first candidate (the same reorder), so a within-parity
   speed pick is not misread as a perpetually available cheaper qualifier
   and does not re-probe and re-pick every cycle. A genuinely cheaper
   qualifier outside the parity band still fires the window.

**Controls.** Recording is fail-open (a stats write can never break the
call it observes); reads latch to the most recent samples capped per
query; rows older than the retention window are pruned at most hourly;
median over the freshest window resists both slow-agent outliers and
one-off stalls.

**Records.** `model_latency_samples` rows are the raw measurement; the
existing `tier_daily_log` stays the auditable record of what each band
picked and at what price. When a pick was latency-decided (strictly pricier
than the cheapest in-floor qualifier), the row also carries
`median_latency_ms` and `latency_samples`; `speed_picked` is 1 only for
those picks, so absence stays honest.

### BP-64 Photo review

**Last checked:** 2026-10-25

**Purpose.** Turn a photo the owner took into a grounded text note, either on
demand or only for new additions to one iPhone album.

**Trigger.** The owner uploads a photo through `/api/photo-review`, posts from
an iPhone Shortcut with `X-Photo-Key`, requests an album review, or the album
watch loop runs.

**On-demand steps.**

1. Accept a bounded JPEG/PNG upload or a Photos album name. Only the owner
   session or the purpose-scoped `PHOTO_REVIEW_KEY` may call it. Agent keys,
   including director keys, are refused.
2. For an album, read the macOS Photos SQLite library read-only. Resolve the
   album title exactly first, then case-insensitively. Read only non-hidden,
   non-trashed image assets, newest-added first.
3. Cloud-only assets are reported as not local and never guessed at. Convert
   downloaded originals to a bounded JPEG with `sips`.
4. Send the image to the vision tier with a fixed prompt: subject, visible
   details, exact legible text, and concrete uses. No speculation.
5. Write one note under `photo-reviews/<project>/`, append a manifest entry,
   and log the review. A failed vision call is retried a bounded number of
   times, then recorded as an error.

**Album watch.**

1. The owner enables one album. The first start marks every current asset as
   `baseline` (seen, not reviewed), so only later additions are processed.
2. A 30-second loop reads the album and reviews up to 3 pending assets per
   tick. A tick with nothing new costs one read-only SQLite query and no model
   call.
3. `baseline` and `done` entries are final. `waiting-local` is rechecked each
   tick without a model call. `error` retries up to 3 attempts.
4. `action=baseline` re-baselines the current album; `action=stop` disables the
   watcher. Watch status reports pending count, last check, last review, and
   last error.

**Controls.** Read-only Photos access, album title normalization, hidden and
trashed exclusion, cloud-only honesty, bounded image size, vision-only note,
manifest dedup, baseline semantics, 30-second watch, 3-photo batch, bounded
retries, owner or `X-Photo-Key` auth, one review lock, 30-day media retention,
one-shot key rotation.

**Records.** Library note and manifest under `photo-reviews/`, watch setting
`photo_album_watch`, action log, `PHOTO_REVIEW_RETENTION_DAYS` prune log.

### BP-65 Durable confirmations

**Last checked:** 2026-10-25

**Purpose.** Keep a model from turning "a user asked" into a real write without
a separate, owner-approved step that survives a restart.

**Trigger.** A write action that chooses to use the ledger, currently
`/api/execute` and `/api/pipeline` when
`REQUIRE_CONFIRMATION_FOR_EXECUTION=1`.

**Steps.**

1. The caller records a proposal with an action name, target, arguments,
   channel, and a TTL. The server stores a canonical payload hash, the actor,
   and an exact phrase. Nothing executes.
2. The proposal is `pending`. Only the player can confirm it. The phrase is
   `CONFIRM <id> <first 10 hex of the payload hash>`.
3. A confirmed proposal is still not a blank cheque. The executing endpoint
   calls `assert_ready` with the same action, target, and arguments. A changed
   target, changed command, different actor, or expired proposal is refused.
4. The action runs at most once. Success marks `executed`; a failed or blocked
   step marks `failed`. There is no automatic replay after a crash.
5. The player can cancel a pending or confirmed proposal. An actor can cancel
   its own proposal. Listing is scoped to the actor, except for the player.

**Controls.** Player-only confirmation, exact phrase, payload hash, actor
binding, expiry, status transitions, no automatic replay, action log.

**Records.** `confirmation_proposals` table, `schema_migrations` checksum row,
action log `confirmation_proposed` / `confirmation_confirmed` /
`confirmation_cancelled` / `confirmation_required`.

### BP-66 Plan approval gate

**Last checked:** 2026-10-25

**Purpose.** Make a large request cheap to revise and hard to apply by accident.

**Trigger.** A large request arrives through `/api/intent/plan-big-task` or the
plan endpoints. The request is planned before any work is filed or staffed.

**Steps.**

1. The planner stores an immutable revision in `plan_revisions` with goal,
   constraints, route, payload, creator, and an exact `plan_hash`. Status is
   `pending`.
2. The owner reviews the plan in the board UI. The owner can approve, reject
   with a reason, or submit a revised revision. A revision supersedes the prior
   pending revision.
3. Approval binds the exact hash. A changed goal, route, constraint, or payload
   needs a new revision and a new approval.
4. The approved revision is claimed for apply exactly once. Claim moves it to
   `applying`; success moves it to `applied`; failure moves it to `failed` with
   a reason. A second claim is refused. A failed apply is final until a new
   revision is approved.
5. Expiry is 24 hours by default. An expired plan cannot be approved. A
   rejected, superseded, or applied plan cannot be applied again.
6. The apply path runs the stored route: staffed plan, backlog plan, or new
   team. The plan gate itself does not execute work.

**Controls.** Owner decision, revision hash, immutable revisions, one-shot
apply, status machine, TTL, supersede on revision, audit actor and reason.

**Records.** `plan_revisions`, action log, board pending-plan panel,
`/api/plans` and `/api/plans/{id}` responses.

### BP-67 Agent trace visibility

**Last checked:** 2026-10-25

**Purpose.** Let an operator or director reconstruct what one agent actually
did, without reading the whole database.

**Trigger.** A request to `/api/ops/agents` or
`/api/ops/agents/{agent_id}/trace`.

**Steps.**

1. List live agents with role, task, and status. Operator auth is required.
2. For one agent, read a bounded timeline (`limit` 1 to 300, default 150) from
   action log entries, tool calls, model replies, JEV decisions, and task plan
   checkpoints.
3. Join the sources by agent id and timestamp. Keep the source label on every
   row so a reader knows whether a row is an action, a decision, or a plan
   step.
4. Return the timeline. The endpoint is read-only and does not change agent
   state.

**Controls.** Operator auth, bounded limit, read-only queries, source labels,
no secret fields.

**Records.** Existing action log, decision tape, task checkpoints. The endpoint
writes no new table.

### BP-68 Agent writing style

**Last checked:** 2026-10-25

**Purpose.** Keep agent prose plain and free of AI tells in thinking, peer
messages, player replies, and outside communication.

**Trigger.** Every prose-producing model call.

**Steps.**

1. The no-slop rules reject binary contrasts, throat-clearing openers,
   faux-insight setups, colon reveals, dramatic fragments, importance puffery,
   weasel attribution, negative listings, robotic rhythm, and banned filler
   words. `core/style.py` holds the final punctuation sanitizer.
2. `PLAIN_WRITING_DIRECTIVE` in `serve_parts/130_run_browser_act_sync.py` folds
   those rules and the operator-edited banned-word list from
   `world/plain_writing.json` into the first system message. It sits in the
   system prompt, so it applies to the model's reasoning and to the visible
   reply.
3. `_apply_plain_writing` is idempotent. A message that already carries the
   directive is left alone.
4. A final sanitizer replaces em dashes with a spaced hyphen and en dashes with
   a hyphen before the text leaves the tool loop. Player asks, supervisor
   checks, agent tool loops, mail sends, and stored task notes pass through the
   guard.
5. The guard does not rewrite facts, code, paths, numbers, or quoted text. It
   changes punctuation and blocks known filler, not technical substance.

**Controls.** Single directive source, operator-edited ban list, idempotent
insertion, final dash sanitizer, no change to facts or code.

**Records.** `world/plain_writing.json` and `core/style.py` are the policy and
code records. Style checks do not write a new table.

### BP-69 Read-only live project inspection

**Last checked:** 2026-10-25

**Purpose.** Give directors and the chief of staff bounded evidence from the
live repository without giving them write access or a shell.

**Trigger.** A director, chief of staff, or delegated supervisor asks to inspect
the live project.

**Steps.**

1. The ask lane and supervisor lane expose `live_read` to director and chief of
   staff roles. Workers do not get it.
2. Supported operations: `ls`, `read`, `grep`, `team_log`, `git_status`,
   `git_diff`, `git_log`, `task_trace`, and `find_artifact`.
3. Reads are bounded by a path allowlist, line caps, and byte caps. `.git`,
   secrets, `.env`, key files, and database files are refused.
4. Git operations are read-only. There is no checkout, commit, reset, or push.
5. `task_trace` returns the scoped task, review, and decision trail for a task
   id. `find_artifact` is chief of staff only and searches Library paths.
6. Every call is read-only. The endpoint writes an action-log row, not a file.

**Controls.** Role gate, path allowlist, size cap, read-only git, team scope,
chief-only artifact search, no secret access, audit row.

**Records.** Action log `live_read` entries. No new table.

### BP-70 URL reputation pre-gate

**Last checked:** 2026-11-02

**Purpose.** Let clean reads through the egress gate without burning JEV
calls, and refuse requests to URLs the outside world already flags, while
keeping every write fully gated.

**Trigger.** A browser action or `api_call` targets an external URL that is
not already allowlisted.

**Steps.**

1. The composite scorer (`world/url_trust.py`) consults, in order: RDAP
   registration age (old domains score toward trusted), the URLhaus abuse
   feed, VirusTotal, and Google Safe Browsing.
2. The result is banded `trusted`, `checkable`, or `untrusted`. `trusted`
   requires a real domain-age signal; a missing or unparseable age can only
   produce `checkable` or `untrusted`, never `trusted`.
3. A `trusted` band auto-allows a plain GET. `untrusted` refuses the request
   and logs it. `checkable` falls through to the JEV classify gate exactly as
   before this process existed.
4. Writes never ride reputation: any state-changing method sees the full JEV
   gate regardless of band.
5. The verdict caches for 24 hours per host in the settings table
   (`url_trust_cache`), stamped with whether the caller held keys, so a
   keyless probe cannot inherit a keyed verdict or the reverse.
6. Keyed sources are day-keyed Bank-accounted quotas (VirusTotal 400/day,
   at least 15s spacing; Safe Browsing 10,000/day). A spent quota skips its
   source until the next UTC day; the score uses what remains and the
   verdict says which sources were skipped.

**Controls.** Fail-closed bands, keyed-stamp cache separation, day-keyed
quotas, write-never-rides-reputation, existing SSRF and allowlist gates
unchanged and still applied first.

**Records.** `url_trust_cache` settings entries, quota ledger, action log,
decision tape for everything that still reaches JEV.

### BP-71 Bookmarks library

**Last checked:** 2026-11-02

**Purpose.** A shared link library the tank curates together, so trusted
starting points survive individual tasks and conversations.

**Trigger.** The player seeds or curates; agents read through the ask lane.

**Steps.**

1. The player (or an admin agent through the endpoint) adds, lists, and
   deletes bookmarks through `/api/bookmarks`. Storage is the state blob;
   the library stays in the dozens, not the thousands.
2. Each bookmark carries a scope: `global`, or a team id. Global bookmarks
   are visible to every team; team bookmarks to that team.
3. Agents reach the same store through the `bookmarks` ask-lane tool: they
   read global plus their own team's links and add or delete links for teams
   they belong to. Admin agents act as the player's delegate on globals.
4. URLs are validated as real http(s) links with a usable host at every
   write.
5. A link the player sends inside an ask-lane request is auto-allowlisted
   for that reply task, so a conversation never stalls on the egress gate.

**Controls.** Player-or-admin endpoint gate, tool-side team scoping, URL
shape validation, action-log rows.

**Records.** `bookmarks` state list, action log.

### BP-72 Knowledge sources

**Last checked:** 2026-11-02

**Purpose.** Give teams shared grounding material: documents the team treats
as sources of truth, and template repositories to build around, without
letting either decay into unattributed edits.

**Trigger.** The player or an admin agent registers a source; agents read
and append through the ask lane.

**Steps.**

1. Registration (`POST /api/knowledge`) takes a kind (`truth` or
   `template`), a scope (`global` or a team id), and an origin: a GitHub
   repo URL, a local folder that sits INSIDE a player-granted file scope, or
   inline seed text.
2. Truth documents are append-only. Agents add attributed entries with their
   agent id and a timestamp; nobody rewrites an existing entry.
3. Templates are read-only pointers: agents study the template's structure
   and build AROUND it in their own workspace; the template itself stays
   pristine.
4. Agents list, read, and append through the `knowledge` ask-lane tool.
   They see global sources plus their own team's.
5. GitHub origins must be exactly a repo URL; local origins are refused
   unless the real path sits inside a granted file scope.

**Controls.** Player-or-admin registration gate, scope validation,
grant-scoped local origins, append-only truths with attribution, read-only
templates.

**Records.** `knowledge_sources` state list (entries carry `appends`),
action log.

### BP-73 Outbound webhooks

**Last checked:** 2026-11-02

**Purpose.** Notify external systems when the tank does something they care
about, without a polling integration, while keeping the notify path unable
to harm the tank.

**Trigger.** An action-log kind matches a registered webhook's event
patterns.

**Steps.**

1. The player or an admin agent registers a webhook through
   `POST /api/webhooks`: a URL, an optional shared secret, and event
   patterns (case-insensitive substrings of action-log kinds; a bare `*`
   matches everything; an empty list matches nothing, which is the safe
   default for a new subscriber).
2. When an action lands whose kind matches, the tank POSTs
   `application/json` (`kind`, `at`, `agent`, `details`) with
   `X-Tank-Event: <kind>` and, when a secret is set,
   `X-Tank-Signature: sha256=<hex hmac-sha256(body, secret)>` over the exact
   posted bytes.
3. Delivery is one bounded POST: 5s timeout, 64KB body cap (oversized
   details are truncated and marked), at most 8 webhooks per event, and no
   retries. The registry is read through a short TTL cache so the common
   no-webhooks case stays cheap on the action-log hot path.
4. Every target must resolve to a public host. The SSRF check runs at
   registration and again at every delivery, because DNS is not stable.
5. Delivery results are logged as `webhook_delivery` /
   `webhook_delivery_failed`; the emit skips those kinds, so a receiver
   that echoes the tank's events cannot recurse the tank into itself.
6. `POST /api/webhooks/{id}/test` delivers a sample event so the operator
   can verify a receiver end to end; a 2xx means the receiver accepted the
   signed POST.

**Controls.** Player-or-admin gate, SSRF public-host check (double-checked
per delivery), HMAC signing, fan-out and size caps, no-retry policy,
self-kind recursion guard, secrets stored but never returned (`hasSecret`).

**Records.** Settings key `outbound_webhooks`, action log.
### BP-74 Fast lanes

**Last checked:** 2026-11-02

**Purpose.** Run latency-sensitive, always-on work OUTSIDE the simulation
loop in a separate process, so a slow model call can never stall the tank.

**Trigger.** Continuous. Lanes are declared in `fast_lanes.json` and
instantiated from a small safety-audited type registry at startup; unknown
types are rejected visibly at boot.

**Steps.**

1. The lane process binds 127.0.0.1 on its own port, reads its lane
   declarations from JSON, and writes its own audit chain keyed by its own
   secret (single-flusher-thread, so the tape-append race class is designed
   out).
2. Shipped types: `http_watch` (GET-only observation of declared targets,
   rate-limited, optional LLM analysis; bug-bounty recon is this type with a
   program and in-scope targets declared, and an empty scope idles loudly
   and never guesses targets) and `paper_markets` (simulated fills against
   public spot prices, with hard caps in code -- max trades/day, max
   notional -- and NO order-placement path to any exchange).
3. Bounty-lane work dispatches only declared commands to a declared VPS over
   pinned-host-key ssh (StrictHostKeyChecking, BatchMode, bounded
   timeouts); it never runs in a container and never from the home IP.
4. A kill-switch file pauses every lane instantly.
5. The lane model client is one pinned provider with hard deadlines: fail
   fast, no roulette.

**Controls.** JSON-declared scope, typed registry with visible rejection,
kill switch, hard caps in code, pinned ssh host keys, own-port localhost
binding, own audit chain, no exchange order path.

**Records.** `fast_lanes.json`, the lane audit chain, dispatch and result
receipts.

### BP-75 Draft desk

**Last checked:** 2026-11-02

**Purpose.** The tank PREPARES short social posts; the OPERATOR decides
every one. Nothing is ever posted by the tank: 'post' is a ledger entry
only, and the operator's personal account is untouchable.

**Trigger.** A Telegram command from the allowlisted operator, or the
nightly draft-generation hook.

**Steps.**

1. 'draft' generates 0-2 short grounded local-area posts (numbers over
   vibes, tool-grounded with an inline source, at most 280 characters).
   Nothing clearing the bar creates NOTHING: an empty desk is the default.
2. 'drafts' lists pending drafts. Each carries its grounding and source.
3. 'post <id>' marks the draft POSTED -- a ledger entry the operator acts
   on themselves. 'skip <id>' discards it.
4. Draft commands parse BEFORE lane classification, so a draft decision is
   never mistaken for a request.

**Controls.** Operator-only commands, hard no-post guarantee, ground-and-
source bar, empty-by-default desk, ledger-only posting.

**Records.** The draft-desk table (pending, posted, skipped), action log.

### BP-76 Workflow templates

**Last checked:** 2026-11-02

**Purpose.** Let scrum masters learn what a well-formed card set looks like
for a repeated kind of goal, and reuse it instead of re-deriving breakdowns.

**Trigger.** Goal matching at breakdown; learning runs weekly.

**Steps.**

1. When a goal's breakdown closes, the owning scrum master can learn a
   template from the resulting card set. Single-deliverable goals learn a
   single-card template; spike and report deliverables are unified in the
   template grammar.
2. A later goal that matches a learned template files its cards from the
   template, so the same kind of work decomposes the same way every time.
3. Learning runs weekly and is evaluated against the next cards; the
   workflow-template API lists and manages the learned set.
4. Templates are proposals, not law: a director's review still applies to
   every filed card.

**Controls.** Scrums-master authorship, weekly eval-gated learning,
director review unchanged, API-gated management.

**Records.** The workflow-templates table, action log.

### BP-77 Live feed registries and temp access

**Last checked:** 2026-11-16

**Purpose.** Keep external data streams available on demand without paying
for always-on collection: disabled feeds stay in the registry, and a team
that actually needs a stream can open a bounded window for itself.

**Trigger.** An agent decides it needs a feed for its current task; or the
operator edits the registry.

**Steps.**

1. The operator curates the websocket (`world/ws_feeds.json`) and RSS/Atom
   (`world/rss_feeds.json`) registries; they seed into `ws_feeds` /
   `rss_feeds` database rows at first boot. Removal is a status change.
2. Any authenticated agent (agent key), the player session, or the operator
   grants a temporary window (1-24 h) on a disabled feed through the
   `manage_feed_access` tool or `POST /api/feeds/access`. Zero hours clears
   the window early. The permanent registry flows (propose, approve, remove)
   stay director/admin/player-only.
3. The ws supervisor loop and the RSS poll loop reload the registries each
   cycle, so a window opens within one cycle and closes at its expiry
   without touching the feed's permanent status.
4. The owner sees every grant and clear as `feed_access_granted` /
   `feed_access_cleared` action-log records with the granting agent and the
   stated purpose.

**Controls.** Agent/player/operator gate on the access route, rate limit per
caller, hard 1-24 h window bounds, purpose required, owner-visible log.

**Failure path.** A refused grant changes nothing; a lapsed window simply
stops its collector. Operator removal of a ws feed happens at the registry,
not through `/api/ws/remove` (that endpoint overwrites the live spec with a
stub).

**Records.** `ws_feeds` / `rss_feeds` rows (`temp_until_s`,
`temp_granted_by`), action log.

### BP-78 Team work board

**Last checked:** 2026-11-16

**Purpose.** Give the owner one oversight view where work reads by team
first, since the village does its work in teams; project is a label, not the
axis.

**Trigger.** An Ops page (`/n`) request.

**Steps.**

1. The board fetches `/api/project-board` (status=all) and groups cards into
   team sections keyed on `teamId`; cards without a team land in an explicit
   Unassigned section, sorted last.
2. Each section shows open/done counts; sections sort by most recent
   activity, cards within a section newest first.
3. A `Group by: Team | Project` toggle switches to project grouping
   (empty labels become "(no project)"); a team filter and the project
   filter narrow the view in either mode.
4. Cards keep owner/project/budget/spent/report meta in both modes.

**Controls.** Player-session gate on the page and the endpoint; the
endpoint's filter contract is unchanged (team and project query params).

**Records.** The rendered view; underlying records are the task rows
themselves.

### BP-79 Epistemic ledger (asserted vs established)

**Last checked:** 2026-11-17

**Purpose.** Make the tank able to say, accurately, "I don't know this yet;
here is my evidence and where it came from; these sources conflict; this
information may be stale." Knowledge moves through an explicit lifecycle
(unknown -> hypothesized -> evidenced -> validated -> superseded, plus
disputed/contradicted/blocked/unresolved), so repeated talk never reads as
established fact and contradictory evidence stays visible until a written
resolution lands.

**Trigger.** An agent's `epistemics` ask tool call, a player write to
`POST /api/epistemics`, or an agent worker reading its task context (the
epistemic brief is folded in next to the wiki context).

**Steps.**

1. A proposition enters the ledger (`core/epistemics.py`) as an unknown, a
   hypothesis, or an unsupported assertion. Text-keyed, so a restatement
   is the same record with a second asker, never a second fact.
2. Evidence attaches only through the evidence ledger's claims
   (`evidence.record_source_claim`); independence is computed per resolved
   source identity, so two agents citing the same source count as ONE
   source.
3. Validations make unknowns actionable: what to learn, what evidence
   would resolve it, how to get it, whether it is blocked, expected cost,
   and whether resolution is worth the cost. Starting one consults the
   Bank (shared spend cap plus the `epistemic` lane cap); an exhausted
   budget parks the validation as blocked instead of running past the cap.
4. A validation result becomes evidence but does NOT validate its item: a
   DIFFERENT agent must approve the review gate first (reviewer
   independence, applied to knowledge).
5. Contradictions open on an item, flip it to disputed, and stay open
   until `resolve` lands written text; the winner must be one of the two
   recorded claims, never an invented third version. No winner means the
   item drops to unresolved.
6. Items carry a review window (30 days by default). An expired window
   computes as stale at read time: the record stays readable but loses
   trusted-current status until re-verified (`stale` refresh action).
7. Decisions are replayable artifacts citing the items/claims/validations/
   contradictions they rested on, with resulting actions and the
   conditions that would force reconsideration; replay shows each cited
   record's status NOW vs then.

**Controls.** HTTP is player-session gated (operator console view); agents
reach the same state through the ask tool as themselves, so reviewer
independence holds on both surfaces. The audit trail lands in
`evidence_audit` (append-only). Storage is the ledger's own row through
`_db()`, so it rides the deployment backend (Postgres or SQLite) like the
other ledgers.

**Records.** The `epistemic_ledger` row (items, validations,
contradictions, decisions), the shared `evidence_audit` trail, and the
snapshot/brief views (`GET /api/epistemics`, `GET /api/epistemics/brief`).
The synthetic benchmark (prompt-injection monitoring investigation) lives
in `core/epistemic_benchmark.py` and grades the SNAPSHOT against an answer
key across 13 categories -- calibrated knowledge, not prose.

### BP-80 Steal-list surfaces (query, replay, Seer, Engine)

**Last checked:** 2026-11-17

**Purpose.** The four competitor-derived capabilities the tank adopted
after the PostHog/Sentry/LangSmith research: dimension queries over the
epistemic ledger, agent-run replay timelines, automatic failure
investigations (Seer), and failure-cluster root-cause sweeps (Engine).
The common lesson: the data was all already recorded; what was missing
was the reified, queryable, replayable view of it.

**Trigger.** Operator console reads, an agent's `epistemics` ask tool
action (`query` / `replay` / `evaluate` / `investigate`), or a real
work failure (the Seer hook in `sim.record_agent_failure`).

**Steps.**

1. Edge scrub: every claim, proposition, validation, and decision text
   passes through `core/redact.py` BEFORE storage, so high-confidence
   secrets (API keys, bearers, JWTs, embedded URL credentials) never
   land in the ledger, the audit trail, or the backups. Emails and IPs
   are deliberately not scrubbed -- they are usually the substance of a
   research claim.
2. Dimension query: ledger writes mirror item facts into the
   `epistemic_index` SQL table; queries hit parameterized SQL (Postgres
   in production, SQLite in dev) with a consistency gate (index count
   must match the ledger blob) and fall back to a blob scan when they
   disagree. Same answers, slower path.
3. Agent replay: `core/agent_replay.py` turns action_log rows into a
   typed frame timeline (browse / model / lifecycle / evidence / mail)
   with a stats header and error-notable frames. Agents replay only
   themselves; operators replay anyone (`GET /api/replay/agent/<id>`).
4. Seer: on a real work failure, `core/seer.py` reads the agent's
   action_log tail, classifies the symptom, records the finding as a
   deduped question in the question registry, anchors the open root
   cause as an epistemic unknown with a proposed validation, and (past
   the two-failure threshold, with a known team) files one remediation
   card with acceptance criteria. Rate-limited to one investigation per
   agent per 300s; never raises into the reclaim path.
5. Engine: `core/issue_engine.py` clusters failure-class action_log rows
   by symptom signature, root-causes each cluster from the members'
   preceding notable actions, proposes one deduped spike card per
   cluster past the two-failure threshold, and anchors each cluster's
   root cause as an epistemic validation ("did the fix shrink the
   cluster?"). `fileCards=false` is the operator dry run.
6. Evaluator: `core.epistemics.evaluate_item` scores items structurally
   (independent sources, official-claim types, contradictions, staleness)
   and can promote unresolved/blocked/hypothesized items to evidenced --
   never validated. Established still requires the review gate.

**Controls.** All four endpoints are operator-gated (`_operator_gate`);
the ask tool actions are self-scoped for agents (replay/investigate
cover only the calling agent). Engine card filing is deduped per cluster
per 12h window. Storage rides the deployment backend via `_db()`.

**Records.** `epistemic_index` rows, the existing `action_log`,
question-registry entries, epistemic items/validations, and (past
threshold) Seer/Engine cards in the shared issue pipeline.

### BP-81 Harness optimizer (measure-first memory doctrine)

**Last checked:** 2026-11-17

**Purpose.** Let the tank revise its own memory doctrine the way the
Meta FAIR study revised agent memory prompts: propose from measured
failure clusters, adopt provisionally, measure, and keep only what
scores better. 37 of 44 generated revisions in the reference study
lost, so the discipline (not the generation) is the capability.

**Trigger.** An operator call to `POST /api/harness/optimize`, or
`POST /api/harness/measure` after a measurement window.

**Steps.**

1. The issue Engine's dry-run sweep diagnoses the window's failure
   clusters; the top recurring symptom (two or more failures) becomes
   one proposal, deduped by symptom key.
2. The proposal is recorded as an epistemic hypothesis citing the sweep
   evidence, never as a fact.
3. On apply, the operator's authority writes an indexed symptom-to-fix
   REGISTRY page into the `harness` wiki category through the standard
   wiki seam (versioned; the same symptom edits the same page instead
   of growing an append-only monologue, the study's diagnosed losing
   shape). The page expires on the normal 30-day review window like
   every wiki page.
4. `mark_applied` records the provisional adoption as an epistemic
   DECISION with the baseline cluster size and a measure validation.
5. Measure: a fresh sweep completes the validation with the delta.
   Improved recommendations keep (through the review gate); worse
   recommends supersede. Code never auto-supersedes and nothing here
   can set validated -- established stays behind review.

**Controls.** Both endpoints operator-gated. No ask-tool surface on
purpose: an agent rewriting its own harness without measurement is the
failure mode this guards against. The registry page is think-tank-wide
injected context, so a bad page is visible to every worker fast.

**Records.** The epistemic hypothesis/decision/validation chain, the
`harness` wiki page versions, and the sweep reports they cite.

### BP-82 Scheduled items and the digest quiet-skip

**Last checked:** 2026-11-21

**Purpose.** Let the tank keep its own runbook: recurring body work (a
cadence, an owner role, a deliverable path) that mints and runs on the tick
without a standing crew, and stop the runbook from minting noise when
nothing happened.

**Trigger.** The scheduled-items engine pass on the tick, per item cadence.

**Steps.**

1. Two items are seeded on a running tank via sticky markers: the
   `sch-rvp-telegram-digest` item (30-minute cadence, owner role RVP) and
   `sch-rvp-village-scan` (hourly). Seeding happens exactly once; a present
   (even empty) `scheduledItems` list never reseeds.
2. When an item's cadence is due, the engine mints its card and stamps
   `lastRunAtMs` with the PRE-period stamp kept for the window -- the digest
   always reads the window since its previous scan, never a collapsed one
   (the 2026-11-21 fix: the stamp used to be applied before the window was
   computed, so every window was zero seconds wide).
3. The digest writer reads alerts, internal signals, and integrity
   anomalies for the window and writes one Markdown file per scan into
   `library/analysis/` (path recorded on the item and logged). The
   internal-signals action list is extendable through the additive overlay
   (`world/agent_rules.json`, BP-86). A QUIET
   window -- no alerts, no internal signals, no integrity anomalies; routine
   trend plumbing does not count -- writes NOTHING, logs
   `telegram_digest_quiet`, and the engine marks `lastRunSkipped` with a
   `digest-quiet` reason and logs `scheduled_item_skipped`. The period still
   counts as scanned.
4. The village scan reads the digest surfaces; a non-empty surface files a
   scan card for the RVP role. An empty surface mints nothing.
5. Item mutation goes through the schedules API (`PATCH
   /api/schedules/item/<id>`); the engine never edits an item's identity.

**Controls.** Owner-role gating on minted cards, cadence stamps (not wall
clock jobs), quiet-window suppression, marker-guarded seeding, API-only
mutation.

**Records.** `state['scheduledItems']`, digest files in `library/analysis/`,
`telegram_digest_quiet` / `scheduled_item_skipped` action-log rows, scan
cards.

### BP-83 Spike finding-triage escalation

**Last checked:** 2026-11-21

**Purpose.** Stop low-confidence JEV file verdicts from minting backlog
cards: a spike finding whose file_bug/file_story verdict lands below the
operator's live confidence floor escalates instead of guessing.

**Trigger.** A spike executor finishing with a non-empty finding that
passes the deterministic problem-signal pre-filter.

**Steps.**

1. The deterministic pre-filter runs first (no problem signal in the
   finding text -> no JEV spend, no card). The signal vocabulary is
   extendable through the additive overlay (`world/agent_rules.json`,
   BP-86); the built-in list is the floor.
2. The JEV triage call returns a typed choice (file_bug / file_story /
   none / inconclusive) with a confidence.
3. A confident file verdict mints the issue wish exactly as before (the
   sim side resolves the owning team, dedups, and files).
4. A verdict below `_effective_safety_confidence()` does NOT mint: the
   executor logs `finding_triage_unsure` (headline, choice, confidence,
   floor, task id) and returns nothing. The action kind is in the digest's
   internal-signals list, so unsure findings surface to the RVP triage
   instead of becoming churn the groomer must reject.

**Controls.** Confidence floor (operator policy), deterministic pre-filter,
wish indirection (the executor never files directly), digest surfacing.

**Records.** Decision tape (`finding_triage`), `finding_triage_unsure`
action-log rows, the digest internal-signals section.

### BP-84 Session vault and operator login requests

**Last checked:** 2026-11-21

**Purpose.** Replace standing agent-profile cookies for operator web
accounts with need-based, operator-vaulted sign-ins: an agent that hits an
auth wall asks; the operator signs in once; the vault holds the session.

**Steps.**

1. An agent whose api_call or browser run hits an auth wall files an
   `operator_login_request`; the request pages the operator with the
   service and profile. The gate uses `_actor_is_authorized`, so a player
   session may act for any agent.
2. The operator signs in through the one-time login tool
   (`world/tools/agent_browser_login.py`), which mounts the lane's real
   profile tree under a dedicated browser session.
3. An in-run auth success writes back to the canonical service session in
   the vault, so the NEXT run needs no operator.
4. A flow op can carry a bounded federated-OAuth click sequence under a
   session grant; the grant cannot survive between acts, so every act
   re-presents it. Credential-access loaders preserve session and
   sessionProfile flags end to end.

**Controls.** Operator-only approval of login requests, one-time browser
session, vault write-back instead of cookie persistence, bounded OAuth
dance, auth-wall escalation paging.

**Records.** Login requests, session-vault entries, write-back action-log
rows.

### BP-85 Cross-village mail queue and the sharding seam

**Last checked:** 2026-11-21

**Purpose.** Let one village hand work to another WITHOUT touching the
other village's agents directly. This is the boundary a process-per-village
split needs: if inter-village interaction is a durable queue plus a relay,
the villages can later become separate processes without changing how agents
talk to each other.

**Steps.**

1. Send. An agent's tool or the operator API
   (`POST /api/villages/mail`) calls `_village_mail_enqueue`. The sender's
   village is derived from live state (`village_of_agent`); the target must
   exist or the enqueue fails closed (404, nothing written).
2. Queue. The mail is a `vmail-N` entry in the durable
   `state['villageMail']` list with status `queued`. The sender never
   writes into the recipient's state.
3. Relay. One pass of the global tick (`_village_mail_relay_pass`, run in
   the adversarial phase slot) claims queued mail for delivery, files the
   entry into the recipient agent's mailbox, and stamps `fromVillage` on
   it. Delivery counts surface as `village_mail_delivered` when nonzero.
4. Recovery. A claim that produces no completion within 5 minutes is
   considered stale and re-queued. Mail older than 24 hours expires.
   Trimming drops `done` entries first and never drops live ones (cap
   2000).
5. Reads. `GET /api/villages/mail` reports counts by status and recent
   entries, filterable by village; it is operator-gated.

**Controls.** Fail-closed enqueue to unknown villages, relay-only delivery
(no direct cross-village state writes), stale-claim recovery, TTL expiry,
done-first trim, operator-gated reads and writes.

**Records.** `state['villageMail']` entries, mailbox deliveries,
`village_mail_sent` and `village_mail_delivered` action-log rows.

### BP-86 Agent-improvable rule tables

**Last checked:** 2026-11-21

**Purpose.** The hot hard-coded rule lists that agents keep hitting the
edges of become an additive overlay file, so agents can grow them over
time WITHOUT touching rails and WITHOUT a restart. The improvement loop is
the same as any other change: an agent proposes an entry through its
director, the proposal is reviewed like a code change (BP-60 runway), and
the reviewed entry lands in the file.

**Steps.**

1. `world/agent_rules.json` holds five namespaced tables:
   `readonlyBinaries` (extra read-only binaries the command gate may
   pre-approve), `readonlyGitSubs` (extra read-only git subcommands),
   `forbiddenFlags` (extra write-capable flags a tool must refuse),
   `spikeProblemSignals` (extra spike pre-filter phrases), and
   `internalSignalActions` (extra action kinds surfaced in the digest).
2. The loader (`server/serve_parts/059_agent_rules.py`) validates every
   entry against a per-namespace token pattern, enforces hard caps
   (120 binaries, 40 git subs, 120 flags total, 300 signals, 100
   actions), and merges the overlay ON TOP of the code's built-in base.
3. Additive-only: no overlay entry can remove a built-in rail, and the
   rail checks that outrank tables (host-path containment in the command
   gate) run first regardless of the file.
4. Reload is stat-guarded (at most once per second), so an edit lands
   within a second of saving. No restart.
5. A corrupt or half-written file keeps the LAST GOOD overlay and logs
   `agent_rules_file_rejected` once; a first-load failure is an empty
   overlay. Invalid entries are dropped individually, never poisoning the
   namespace.
6. Consumers read the merged table: the readonly shell gate (BP-52), the
   spike pre-filter (BP-83), and the digest internal-signals section
   (BP-82).

**Controls.** Additive-only merge, per-namespace caps and token patterns,
stat-guarded reload, fail-closed on corrupt edits, rail checks before
table checks, review-gated entry proposals.

**Records.** `agent_rules.json`, `agent_rules_file_rejected` action-log
row, the reviewing director's decision-tape record.

### BP-87 Queued-card cancel and exact-undo

**Last checked:** 2026-11-30

**Purpose.** Remove a card still sitting in the work queue without editing
state by hand, and undo the removal exactly.

**Steps.**

1. `POST /api/work-queue/{index}/cancel` is gated like the other registry
   endpoints: a player session or a director/admin agent key.
2. An optional `expect` object must match the card's live fields at that
   index; a mismatch returns 409 and nothing is mutated
   (prove-before-mutate for a board that can shift between read and click).
3. On success the card is popped from `workQueue`, parked byte-for-byte in
   a `cancelledWorkQueue` ticket (cap 100, oldest dropped when over), and
   the cancel status fields are stamped on the ticketed copy. A
   `work_queue_card_cancel` action row records ticket, index, actor, and
   reason.
4. `POST /api/work-queue/restore` takes the ticket, strips the stamped
   fields from the parked card, and appends it back to the tail of the
   queue with an audit event and a `work_queue_card_restore` action row.

**Controls.** Operator gate, index-range and terminal-status checks, expect
map, bounded undo ticket, action-log record for both directions.

**Records.** `cancelledWorkQueue`, `work_queue_card_cancel`,
`work_queue_card_restore`.

## 11. Player and operator processes

| Process | Surface | What the owner does |
|---|---|---|
| Login and session | Web UI, `auth.py` | Create the first admin account, log in, hold a session |
| Ask Theo | Telegram, web chat | Ask questions, give direction |
| Approve Theo actions | Telegram | `approve apr-<id>` or `deny apr-<id>` |
| Review escalations | Email link | Approve or deny human-only escalations |
| Answer agent asks | Player inbox | Answer a blocked agent's question |
| Rate delivered work | Player inbox | 1 to 5 stars and a comment on a card report |
| Set policy | `world/*.json` | Edit plain writing, browse policy, research desk passes, watchlist |
| Set operator policy | `world/operator_policy.json`, settings | Tune the 108 policy knobs, including every former serve.py static (cadences, thresholds, caps) |
| Reload policy | `POST /api/policy/reload` | Reload operator policy without a restart |
| Cancel a queued card | `POST /api/work-queue/{index}/cancel`, `/api/work-queue/restore` | Cancel one queued card (prove-before-mutate), undo by ticket |
| Set budgets | `.env`, settings | Spend cap, high-tier cap, page budget, agent cap |
| Switch models | Settings | JEV model and judge model |
| Manage villages | Villages UI | Create a village, assign agents |
| Issue file grants | File grants UI | Grant scoped read, write, delete |
| Review evidence | Evidence UI | Clear or block claims, review coverage |
| Review rule and success proposals | Proposals UI | Accept a proposal by encoding it |
| Launch adversarial village | Adversarial UI | Start or stop a two-team run |
| Inspect health | Health UI, digest | Read alerts and the periodic digest |
| Inspect decisions | Decision verify endpoint | Verify the tape chain |
| Probe pages | Page probe | Inspect a live page before trusting it |
| Refresh social session | Safari, Ada browser profile | Log into Facebook or Instagram in Safari; the next browser run syncs the cookies |
| Approve social credential use | `world/credential_access.json`, task text | Keep auto-grant services explicit; the agent must name the service in its active task |
| Manage experiments | Grant endpoints | Mint, quote, revoke sub-low or JEV grants |
| Back up and restore | Backup files | Use the newest snapshot |

## 12. Control framework

| Control | What it protects | Failure behavior | Evidence |
|---|---|---|---|
| Idle gate | Model spend | No work -> no spend | Task cycle early return |
| JEV quorum | Consequence decisions | Outage or low confidence -> safe path | Decision tape |
| Approval gates | Owner authority | Gated action -> pending approval | Theo approval record |
| Plan approval gate | Large-request scope and cost | No approved revision -> no apply | `plan_revisions`, plan hash |
| Free-spike cap | Spare-time spend | Per-agent or tank cap hit -> no spike | `freeSpikeUsed`, `freeSpikeGlobal` |
| Spend cap | Total budget | Cap hit -> calls fail closed | Spend ledger |
| Page budget | External fetch cost | Budget spent -> browse and search refused | Page ledger |
| Per-task budget | Runaway task | Ceiling hit -> failed card and director note | Task record |
| Per-service cap | Service overspend | Cap hit -> service gate refuses | Bank view |
| Tier gate | Expensive model use | Low confidence -> low tier | Decision tape |
| Tier fallback | A delisted model stops work | Availability error -> next ranked model | `model_tier_fallbacks` |
| Tier bypass lanes | Expensive model use outside JEV | Only coding, vision, and latency lanes skip JEV; every other band choice, including best-effort, is JEV-gated | Decision tape |
| High-tier monthly cap | Expensive model use | Cap hit -> mid tier | Spend ledger |
| Peer gate | Deliverable quality | Reject -> fix task and re-review | Peer gate record |
| Review cycle cap | Infinite review loops | Team policy, default 8 cycles -> freeze and escalate | Gate record |
| Artifact inspection | Cited files that do not exist or do not meet shape | Error -> unclean vote | `reviewDiagnostics.artifactChecks` |
| Citation gate | Invented report URLs | URL not in discovered ledger -> unclean vote | `reviewDiagnostics.citationErrors` |
| Frozen review contract | Moving the acceptance bar after work starts | Contract travels with the review | `reviewContract` |
| Evidence review | False claims | Unreviewed -> not covered | Evidence and coverage ledgers |
| Verifier cap | Compromised reviewer | Cap hit -> player must review | Audit table |
| Claim audit | History tampering | Insert-only rows | Evidence audit |
| Decision tape chain | Decision tampering | Mismatch or break detected | Verify endpoint |
| Prompt boundary | Prompt injection | Broken boundary -> untrusted; model call refused | Wrapper result, action log |
| SSRF and redirect gate | Network abuse | Unsafe host -> blocked | Action log |
| Command gate | Host damage | Unsafe command -> block and escalate | Decision tape |
| Egress proxy | Sandbox escape | Host not allowlisted -> blocked | Egress grants |
| File containment | Local file abuse | Escape -> refused | Action log |
| Live-read boundary | Repo and secret exposure | Non-director, secret path, or oversized read -> refused | Role gate, path allowlist, action log |
| Trash rule | Data loss | Delete -> move to trash, never unlink | Action log |
| Notes ownership | Data loss | Other owner's note -> refused | Note registry |
| Credential vault | Secret leakage | Agent never sees the secret | Handle record |
| Capability scope | Confused deputy | Wrong host or method -> refused | Handle record |
| Credential access config | Silent default grants | Missing or corrupt file -> no grants | `credential_access.json` |
| Social read-only | Accidental posting or form submission | Fill, click, submit -> refused | Action log |
| Browser profile isolation | Cross-agent session reading | Profile per agent | Profile directory |
| Safari cookie sync | Stale social session | Fresh Safari cookies before each run | `safari-cookies.json` |
| CAPTCHA crop | Over-sharing authenticated page content | No challenge rect -> no image | `imageCropped`, `noticeSent` |
| Photo watch baseline | Re-reviewing an existing album | First start marks current assets seen | `photo_album_watch` baseline |
| Bounded photo review | Runaway vision spend | 3 per tick, 3 retries, cloud-only skipped | Photo manifest |
| Stale-save merge | Resurrecting completed work | Archived and terminal rows win | `kv_state` merge |
| One-shot approval | Replaying an old approval | Approved -> used | Theo approval record |
| Pipeline cap and lock | Resource exhaustion and workspace races | More than 64 steps or 256 jobs -> refused | Pipeline response |
| Spend ledger lock | Lost concurrent spend | Mutators serialize; rollups excluded | `kv_spend` |
| Kernel edit watchdog | A broken `serve.py` deploy | No health reply in 120s -> restore and relaunch | Kernel watchdog, `self_edit_log` |
| Backup | Data loss | Backup failure -> logged, loop continues | Backup files |
| Retention prune | Unbounded growth | Old rows pruned, tape archived first | Log tables |
| Health alerts | Silent failure | New alert -> push | Health alerts |

## 13. State and record model

### 13.1 Primary tables

| Table | Purpose | Lifetime |
|---|---|---|
| `kv_state` | Authoritative state blob: agents, teams, queue, tasks, sprints, research, rooms | Forever |
| `kv_spend` | Spend ledger and cap baseline | Forever |
| `task_archive` | One row per done task | Forever |
| `model_tiers` | Active band to model mapping | Active bands |
| `model_benchmark_scores` | Cited benchmark scores | Forever |
| `action_log` | Human-readable activity feed | 7 days |
| `decision_tape` | Hash-chained decisions | 7 days |
| `decision_archive` | Distilled pruned decisions | Forever |
| `decision_cache` | Exact-repeat decision cache | TTL |
| `decision_key_stats` | Repeat-rate measurement | Rolling |
| `agent_keys` | Agent attribution secrets | Forever |
| `sessions` | Player login sessions | 7 days |
| `evidence_records` | Claim-level evidence | Forever |
| `coverage_ledger` | Source coverage | Forever |
| `evidence_audit` | Immutable claim and coverage mutations | Forever |
| `external_credentials` | Encrypted service credentials | Until removed |
| `capability_handles` | Scoped handles for credentials | Until expiry or revoke |
| `captcha_requests` | Challenge, page URL, status, cropped relay state | Until solved, failed, or expired |
| `tank_accounts` | TOTP account metadata | Until deleted |
| `tank_account_grants` | Single-use owner grants for one account and agent | Until used or expired |
| `model_tier_fallbacks` | Ranked alternate models per band | Until next refresh |
| `self_edit_log` | Self-edit proposals, applies, reverts | Forever |
| `dormancy_windows` | Requested and applied change windows | Forever |
| `model_latency_samples` | Observed model call latency | Rolling window |
| `sms_messages` | Inbound SMS inbox | Until consumed |
| `health_alerts` | Persisted health alerts | Dedup window |
| `stm_sessions`, `stm_messages` | Conversation short-term memory | TTL |
| `ltm_memories` | Long-term memories | Forever |
| `plan_revisions` | Immutable plan revisions and approval state | Forever |

### 13.2 Task states

```
queued (work item)
  -> walking
    -> working
      -> needs_review -> done
      -> done (non-gated lane)
      -> failed
      -> cancelled
```

A task in `needs_review` may return to `working` through a fix task, or freeze
after the cycle cap.

### 13.3 Issue states

```
open -> in_progress -> done
                    -> closed
```

`blocked` is a separate boolean committed by the scrum master. It is not a
status.

### 13.4 Sprint and product states

| Record | States |
|---|---|
| Sprint | `active` -> `closed` |
| Plan revision | `pending` -> `approved` -> `applying` -> `applied`; `rejected`, `superseded`, `expired`, or `failed` are terminal |
| Product | `draft` -> `in_progress` -> `review` -> `released` |
| Backlog request | `pending` -> `accepted` -> `resolved` |
| Player inbox ask | `awaiting_input` -> answered or `superseded` |
| Escalation | `pending` -> `approved` or `denied` |
| Theo approval | `pending` -> `approved` or `denied` |
| Claim | `needs_review` -> `cleared` or `blocked` |
| Coverage | `pending_review` -> `covered` or `blocked`; `failed` is separate |

### 13.5 Review gate state

| Field | Meaning |
|---|---|
| `approvals` | Clean votes so far |
| `approvers` | Who voted clean |
| `reviewerIds` | Locked reviewer pair |
| `enteredMs` | When the gate opened |
| `cycleCount` | Total review and fix cycles across re-entries |
| `escalated` | Frozen after the cap |
| `reviewContract` | Frozen instructions and acceptance criteria |
| `sourceUrls` | Tool-discovered URL ledger used by the citation gate |
| `reviewDiagnostics` | Artifact checks and citation errors |

Task records also carry `completionRecovery`, `transportRecovery`,
`repeatWorkFailures`, `deliveryState`, `nextAction`, `stagedWorkspace`,
`previousWorkspace`, and `sourceDigest` when those lanes run.

## 14. Cadence and SLA table

| Activity | Cadence | Clock | Notes |
|---|---|---|---|
| Movement | 1s | Simulation | Walk and arrive |
| Task cycle | 6s | Simulation | One read-modify-write pass |
| Telegram alert digest | 30min (per scheduled item) | Wall | Quiet windows write nothing; `telegram_digest_quiet` logged |
| Village scan | 60min (per scheduled item) | Wall | Mints a scan card only when a digest surface is non-empty |
| Completion recovery | 6s | Simulation | Observe, then bounded repair with backoff |
| Safari cookie sync | Per browser run | Wall | Facebook and Instagram only; fresh Safari seed |
| Photo album watch | 30s | Wall | One album, 3 pending assets per tick |
| Peer help signals | 90s | Wall | Signal to the worker's director; no report |
| Director approvals | 30s | Wall | Delegable escalations |
| Health snapshot | 300s | Wall | Alerts and digest |
| OpenRouter credits probe | 300s | Wall | Warms the cache |
| Telegram poll | 25s timeout | Wall | Long poll |
| Backup | 1h | Wall | Keep newest 1 |
| Log prune | 6h | Wall | 7-day retention, 50k rows per run |
| Model tier refresh | 2h | Wall | Governance task |
| Tier price watch | 30m | Wall | Mirrors the pick order (BP-63) |
| Refinement | Weekly plus kick | Cadence stamp | Per-team slot |
| Social | Weekly | Cadence stamp | Knowledge sharing |
| Roadmap | Weekly | Cadence stamp | Silent |
| Consensus relay | Weekly | Cadence stamp | After roadmap |
| Rule mining | Weekly | Cadence stamp | Silent |
| Success mining | Weekly | Cadence stamp | Silent |
| Archive distill | Weekly | Cadence stamp | Silent |
| Skill review | 30 min | Cadence stamp | Content-gated |
| Distill | 30 min | Cadence stamp | Content-gated |
| Research topic | Per topic, floor 5 min | Cadence stamp | 24h overlap |
| Pipeline | Per pipeline, floor 1h | Cadence stamp | Strict order |
| Standing task | Per declaration | Scheduler tick | Window, weekly, monthly, yearly |
| One-off schedule | Named time | Wall | 366-day horizon |
| Hiring | 45s cooldown | Wall | Single pending hire |
| Firing review | 60s cooldown | Wall | Single pending review |
| Stale work sweep | 20s | Wall | Requeue, then scrum master replan |
| Stuck gate sweep | 20s | Wall | Re-pick reachable reviewers |
| Coaching catch-up | Daily | Wall | 3-round cap |
| Peer review timeout | 15 min after 1 vote | Simulation | Fresh second reviewer requested |
| Escalation re-ask | 15 min cooldown, 6 asks | Wall | Then human |
| Verifier coverage cap | 12 flips per 6h | Wall | Agent verifiers |

## 15. Roles and permissions matrix

| Capability | Owner | Theo / director | Worker | Key holder |
|---|---|---|---|---|
| Converse | Yes | Yes | Yes | Per key |
| Create story | Yes | Yes | No | Per key |
| Assign work | Yes | Yes | No | Per key |
| Start run | Yes | Yes | No | Per key |
| Report status | Yes | Yes | Yes | Per key |
| Read artifact | Yes | Yes | Own only | Per key |
| Request tool call | Yes | Yes | Sandboxed | Per key |
| Execute or shut down container | Yes | Yes | No | Per key |
| Process image or video | Yes | Yes | No | Per key |
| Report spend or review budget | Yes | Yes | No | Per key |
| Send or read message | Yes | Yes | Yes | Per key |
| Create or cancel schedule | Yes | Yes | No | Per key |
| Change policy | Yes | No | No | No |
| Grant or revoke Theo key | Yes | No | No | No |
| Spend, external comm, repo change, add agent, provision container | Yes | Approval required | Approval required | Per key |
| Self-edit code | Yes | No | No | No |
| Approve a change request | Yes | Director validator plus chief of staff | No | Per key |
| Write wiki | Yes | Yes | Proposal only | Per key |
| Review evidence | Yes | Director/chief of staff | No | No |
| Mark coverage reviewed | Yes | No | No | No |
| Request need-based credential | Yes | Yes | Assigned task only | Per key |
| Read social page | Yes | Yes | Read-only via handle | Per key |
| Manage tank accounts | Yes | No | No | No |
| Review photos | Yes | No | No | Photo key only |

## 16. Improvement candidates

These are observations from reading the implementation. They are not defects.
Process-section "Review note" items are consolidated here by number. A note in
a BP section is a pointer, not a second decision record. Each item is a question
for the process review.

### Start here

If the review reads only three items, read these. They decide whether the
quality gates mean what this document says they mean:

1. Item 4: bugs and spikes close with no review.
2. Item 3: single-slot hiring and firing.
3. Item 6: human-only escalation aging.

The remaining items are real but lower stakes, or are operator preferences
rather than gate-integrity questions.

1. **`DESIGN.md` numbers (closed 2026-10-20).** `DESIGN.md` now says backups
   are hourly and keep 1, the model refresh runs every 2 hours, the high-tier
   monthly budget defaults to $5, and the spend cap defaults to $50. No action
   remains.
2. **Player-ask backlog (closed 2026-10-20).** The single slot is now a FIFO
   backlog capped at 20. A second issue waits instead of replacing the first.
   Overflow is logged as `player_ask_dropped`.
3. **Single-slot hiring and firing.** Only one pending hire, one onboarding, and
   one firing review exist at a time. This paces governance, but it also means a
   burst of need waits. Decide whether throughput or pacing is the goal.
4. **Peer gate exclusions.** Research, skill review, distill, spike, bug, and
   meeting lanes skip the peer gate. Research has the evidence review instead.
   Bugs and spikes have no review. Confirm whether incident fixes should close
   without a post-fix check.
5. **One-vote timeout (closed 2026-10-20).** The code now requires two
   approvals. After 15 minutes with one vote, the stuck-gate sweep requests a
   fresh second reviewer. The gate stays open if none is reachable.
6. **Human-only escalation backlog.** Floor-1.0 kinds wait for the owner with no
   time-based SLA. The queue is visible in the escalation file, but not in a
   dedicated aging report. Add an aging view if these can sit.
7. **Telegram-only memory (closed 2026-10-25).** The public ask lane now keeps
   STM and LTM under `player-ask:<agent>` or `player-ask:any`. A web follow-up
   keeps context. The session-less internal callers remain stateless by choice.
8. **Verifier cap.** Agent verifiers can flip 12 claims per 6 hours. A large,
   legitimate review batch needs the owner. That is a deliberate abuse control,
   but it can become an operational bottleneck.
9. **Firing reviewer availability.** A firing review needs both the chief of staff and
   the senior director free. On a small or busy roster, the review can starve.
   Consider a fallback reviewer or a queue.
10. **Task budget stop.** A budget-exhausted card closes as failed and waits for
    a director to reopen it. There is no automatic top-up. Confirm that manual
    intervention is intended for every overrun.
11. **Cross-record traceability.** Tasks, issues, escalations, approvals, and
    claims use different ids. There is no single process-instance id that ties
    one owner request to its issue, tasks, reviews, and final report. A shared
    correlation id would make end-to-end review and audit easier.
12. **Backup window.** Keeping one hourly snapshot gives a one-hour recovery
    point objective and no history. If that is too thin, raise the keep count
    and document the storage cost.
13. **Model refresh cadence.** Re-picking models every 2 hours can change cost
    and behavior mid-day. If stability matters more than price, lengthen the
    interval or pin bands during a sprint.
14. **Policy surface.** Six operator-edited JSON files sit beside the code
    (`plain_writing`, `browse_policy`, `research_desk`, `operator_policy`,
    `grants`, `watchlist`). Only the watchlist writes back. `grants.json`
    applies live on file change; the rest apply on policy reload. A small
    operator UI would reduce edit mistakes, but it also adds a write path to
    policy. Decide which risk matters more.

15. **Quality-floor knob.** The value rule keeps only candidates within 6
    benchmark points of the best scored model in a band (2 points for the
    high band), then picks the cheapest. The gap is a hard-coded constant
    (`BENCHMARK_QUALITY_FLOOR_GAP`), and it silently sets the cost-versus-
    quality trade for every band: under current catalog prices it leaves the
    mid tier about 3 points and the coding tier about 5 points of benchmark
    score on the table in exchange for a 2x to 20x price cut. That trade is
    the owner's call per band, not a global constant. Expose the gap as an
    operator-settable knob, the same way the price ceilings already are.
16. **Safari cookie sync is macOS-only.** The sync reads a macOS Safari binary
    cookie file. A Linux or Windows operator has no equivalent seed path, and a
    Safari session that expires still needs a manual refresh. Decide whether a
    second browser-session import path is needed.
17. **Cookie seed is a live session.** The sync writes a `0600` JSON file into a
    `0700` browser profile. That is the same sensitivity as the browser's own
    session store. If profiles are ever backed up or copied between hosts,
    treat the seed as a credential.
18. **Doc drift gate.** No check fails when a BP section points at a file or
    symbol that no longer exists. The panel recommends a per-section "verified
    against code on" date and a review check that walks Appendix C. Until that
    lands, this document is a snapshot, not a live contract.
19. **Citation ledger completeness.** The citation gate trusts `sourceUrls`.
    If a legitimately allowed URL never entered the ledger because a tool
    returned it indirectly, the report is rejected. The safe failure is a
    rejection, but the review should check that the tool ledger captures every
    URL the report is allowed to cite.
20. **Supervision levels 4 and 5 are identical.** The code has no separate
    patience parameter above level 4; level 5 adds nothing and the document
    says so. Either collapse the scale to 0-4 or give level 5 distinct
    behavior. (Panel finding, NORA-173 review, 2026-11-02.)
21. **"Per key" in the roles matrix.** The change-request row's key-holder
    column reads "Per key", which could be read as granting a key holder
    change-request approval authority. The code says otherwise: the
    two-person rule is always the implementer's director plus the chief of
    staff, and a key grant never satisfies it. State that plainly in the
    matrix row. (Panel finding, NORA-173 review, 2026-11-02.)

## 17. Appendix A: glossary

| Term | Meaning |
|---|---|
| Action log | Human-readable activity feed |
| Adversarial village | Two independent teams working one goal |
| Backlog request | An agent's proposal for work, waiting for refinement |
| Bank | Spend ledger and budget gates |
| Breakdown | Ceremony that turns a large ask into sized work |
| Card | A work-queue item or task, in UI language |
| Charter | Owner-set goal and interests that steer room priority |
| Artifact check | Deterministic inspection of a cited Library file |
| Citation gate | Rejection of report URLs absent from the discovered-URL ledger |
| Claim | One evidence record with a source and status |
| Completion recovery | Bounded observation and repair of unfinished stories |
| Coverage | Whether a source has been reviewed and counted as covered |
| Critic | First peer reviewer, instructed to find the flaw |
| Decision tape | Hash-chained record of JEV decisions |
| Dormancy | Sleep-not-die: sim paused, port bound, wake on any request |
| Deliverable room | A room whose work is peer-gated |
| Escalation | A decision the normal gate could not make |
| Idle gate | No due work and no active agent means no spend |
| JEV | Typed-choice classifier used for consequence decisions |
| LTM | Long-term conversation memory |
| Passport | Story-level provenance chain |
| Peer gate | Two-reviewer approval gate for deliverables |
| Player inbox | Owner-facing messages, including card reports and asks |
| Read-only social | Facebook/Instagram access that permits login and reading but refuses fill, click, and submit |
| Safari cookie seed | Fresh Facebook or Instagram cookies copied from Safari into an agent browser profile |
| Transport retry | Bounded retry of a transient model connection, preserving the workspace |
| Photo review | Vision note for one owner photo or one Photos album |
| Kernel edit | A signed `serve.py` change that deploys through restart and watchdog |
| Refinement | Grooming requests into stories |
| Sprint | Bounded delivery window with measured velocity |
| Standing task | Declared recurring work with schedule rules |
| STM | Short-term conversation memory |
| Task cycle | The 6-second read-modify-write pass |
| Tier | Model band: low, sub-low, mid, high, coding, vision, 3d |
| Verifier | Actor who clears or blocks evidence claims |
| Village | Identity and memory boundary for agents and pages |

## 18. Appendix B: configuration and policy files

| Setting | Where | Default or note |
|---|---|---|
| `OPENROUTER_API_KEY` | `.env` | Required for OpenRouter transport |
| `model_providers.json` | `world/model_providers.json` | Per-band or default custom endpoint/model overrides |
| `SPEND_CAP_USD` | `.env` | 50 |
| `AGENT_SPEND_CAP_USD` | `.env` | 0, disabled |
| `HIGH_TIER_MONTHLY_BUDGET_USD` | `.env` | 5; 0 explicitly disables the cap |
| `HIGH_TIER_MAX_PRICE_USD` | `.env` | Price ceiling |
| `SUBLOW_TIER_MAX_PRICE_USD` | `.env` | Hard cap |
| `PAGE_REQUEST_MONTHLY_BUDGET` | `.env` | 1000 |
| `SEARXNG_URL` | `.env` | Local SearXNG search lane, default `http://127.0.0.1:8888` when unset or blank; a dead instance skips the lane |
| `LOG_RETENTION_DAYS` | `.env` | 7 |
| `DB_BACKUP_INTERVAL_S` | `world/operator_policy.json` (`dbBackupIntervalS`) | 3600 |
| `DB_BACKUP_KEEP` | `world/operator_policy.json` (`dbBackupKeep`) | 1 |
| `MODEL_TIER_REFRESH_INTERVAL_S` | `world/operator_policy.json` (`modelTierRefreshIntervalS`) | 7200 |
| `TIER_PRICE_WATCH_INTERVAL_S` | `world/operator_policy.json` (`tierPriceWatchIntervalS`) | 1800 |
| `TIER_RECHECK_DRAIN_INTERVAL_S` | `world/serve.py` | 60 |
| `SCRUM_MASTER_MIN_TEAM_SIZE` | `world/operator_policy.json` | 4 |
| `MAX_TOTAL_AGENTS` | `world/sim.py` | 500 |
| `MAX_REVIEW_CYCLES` | `world/operator_policy.json` | 8 |
| `PEER_REVIEW_TIMEOUT_MS` | `world/sim.py` | 15 minutes; triggers a second reviewer, never a one-vote close |
| `REPORT_STRIKE_WINDOW_MS` | `world/operator_policy.json` | 14 days |
| `HIRE_COOLDOWN_MS` | `world/operator_policy.json` | 45 seconds |
| `FIRING_COOLDOWN_MS` | `world/operator_policy.json` | 60 seconds |
| `REFINEMENT_CADENCE_MS` | `world/operator_policy.json` | 7 days |
| `SOCIAL_CADENCE_MS` | `world/operator_policy.json` | 7 days |
| `ROADMAP_CADENCE_MS` | `world/operator_policy.json` | 7 days |
| `RULE_MINE_CADENCE_MS` | `world/operator_policy.json` | 7 days |
| `MIN_RESEARCH_CADENCE_MS` | `world/operator_policy.json` | 5 minutes |
| `MIN_PIPELINE_CADENCE_MS` | `world/sim.py` | 1 hour |
| `VERIFIER_COVERED_MAX` | `world/core/evidence.py` | 12 |
| `VERIFIER_COVERED_WINDOW_S` | `world/core/evidence.py` | 6 hours |
| `DIRECTOR_ESCALATION_REASK_COOLDOWN_S` | `world/operator_policy.json` | 15 minutes |
| `DIRECTOR_ESCALATION_MAX_ASKS` | `world/operator_policy.json` | 6 |
| `MEMORY_ENABLED` | `.env` | Conversation memory |
| `STM_MAX_TURNS`, `STM_MAX_TOKENS` | `.env` | Memory budgets |
| `LTM_MAX_RECALL`, `LTM_MAX_PER_SESSION` | `.env` | Memory caps |
| `FILE_ACCESS_ENABLED` | `.env` | Local file tool |
| `BROWSER_PROFILE_DIR` | `.env` | Per-agent Chromium profiles; default `world/.browser-profiles/social` |
| `BROWSER_SAFARI_COOKIE_SYNC` | `.env` | `1`; `0` disables Facebook and Instagram cookie sync |
| `SAFARI_COOKIE_CONSENT` | `.env` | Must be `1`; no default consent |
| `SAFARI_COOKIE_AGENTS` | `.env` | Comma-separated agent ids; empty means no agent |
| `SAFARI_COOKIES_PATH` | `.env` | Override for `~/Library/Cookies/Cookies.binarycookies` |
| Credential access switchboard | `world/credential_access.json` | Need-based read-only service access; fail-closed on missing or corrupt file |
| `APPLE_PHOTOS_LIBRARY` | `.env` | Override for `~/Pictures/Photos Library.photoslibrary` |
| `CAPTCHA_AUTO_ATTEMPT` | `.env` | `0` by default; `1` opts into vision auto-attempt |
| `CAPTCHA_AUTO_CONFIDENCE` | `.env` | 0.95 floor when auto-attempt is enabled |
| `PHOTO_REVIEW_KEY` | `.env` | Purpose-scoped key for an iPhone Shortcut; rotate with `POST /api/photo-review/key` |
| `PHOTO_REVIEW_RETENTION_DAYS` | `.env` | 30 days for photo-review images and notes |
| `PHOTO_WATCH_INTERVAL_S` | `world/serve.py` | 30 seconds |
| `PHOTO_WATCH_BATCH` | `world/serve.py` | 3 assets per tick |
| `PHOTO_REVIEW_MAX_ATTEMPTS` | `world/serve.py` | 3 vision attempts |
| `BROWSE_BLOCK_CATEGORIES` | `world/browse_policy.json` | Always-block policy |
| `PLAIN_WRITING_BAN_LIST` | `world/plain_writing.json` | Anti-slop words; the directive also bans em and en dashes |
| Plan approval TTL | `world/core/plan_approvals.py` | `DEFAULT_TTL_S` 24 hours; `MIN_TTL_S` 5 minutes; `MAX_TTL_S` 7 days |
| Ops trace limit | `/api/ops/agents/{id}/trace` | `limit` 1 to 300, default 150 |
| `RESEARCH_DESK_PASSES` | `world/research_desk.json` | Three-pass questions |
| `RESEARCH_WATCHLIST` | `world/watchlist.json` | Standing topics |
| Operator policy knobs | `world/operator_policy.json` | 108 knobs: cadences, cooldowns, team rules, memory and device knobs, and every former serve.py static (Phase 3, 2026-10-18) |
| Agent policy edits | `policy_edit` tool | Agents tune the 18 agent-editable keys through a JEV-reviewed key/value change; safety-adjacent keys are player-only; effective immediately, no restart; the player reverts by editing the JSON |
| `GRANTS_CONFIG` | `world/grants.json` | App and file grants; applies live on file change |
| `DEVICE_API_KEY` | `.env` | Device check-in bearer; auto-generated on first boot if unset, retrievable and rotatable at `/api/device/key` |
| `REQUIRE_CONFIRMATION_FOR_EXECUTION` | `.env` | `0` by default; `1` makes `/api/execute` and `/api/pipeline` require a confirmed proposal |
| `deviceCheckinHistoryMax` | `world/operator_policy.json` | 50, range 1 to 1,000 |
| `deviceCheckinRetentionDays` | `world/operator_policy.json` | 30 days, range 1 to 365 |
| `--max-idle-minutes` | launch flag | Dormancy arm; 0 or unset disables |
| Pipeline step cap | `world/serve.py` | 64 steps per run |
| Pipeline job cap | `world/serve.py` | 256 concurrent jobs |
| Transport ceiling | `world/core/runtime_limits.py` | 3,600 seconds |
| `VIRUSTOTAL_API_KEY`, `SAFEBROWSING_API_KEY` | `.env` | URL-reputation keyed sources; blank leaves RDAP age and URLhaus |
| `VIRUSTOTAL_DAILY_BUDGET`, `SAFEBROWSING_DAILY_BUDGET` | `.env` | 400 and 10,000 per UTC day; day-keyed quota ledger, VirusTotal spacing at least 15s |
| `mcp_servers.json` | repo root | Shipped MCP registry (REA, GitHub official remote MCP); `mcp_servers.local.json` sits beside it, overrides by id, and is gitignored |
| Outbound webhooks | settings key `outbound_webhooks` | Subscribed URL, optional secret, event patterns; secrets stored, never returned |
| `.env` quoting | `.env` | Values may be quoted; the loader strips one matching quote pair |
| `THINK_TANK_DB_URL` | `.env` | Postgres DSN; absent means SQLite. `THINK_TANK_FORCE_SQLITE` pins SQLite for tools and tests |
| `COMPLETION_PROVENANCE_GATE` | `.env` | Plain research cards must anchor the report to fetched sources; evidence actions: `browse`, `browser_act`, `search_web`, `api-call`, `x_search`, plus the free lanes `searxng_search`/`free_source_search` (result URLs logged in the action row) |
| `scaleTierWorkers`, `maxActiveAgents` | `world/operator_policy.json` | Worker cheap-band pin (default off); active-agent cap 81, JSON bound 1,000 |
| `maxTeamsPerVillage` | `world/operator_policy.json` | 12 top-level teams per village; subdirector sub-teams excluded |
| `AUDIT_RETENTION_DAYS`, `DEPLOYMENT_ID` | `.env` | Enterprise audit export retention (365) and deployment identity |
| `fast_lanes.json` | repo root | Declares the fast-lane process's lanes; kill switch `data/fast-kill` |
| `GITHUB_WATCH_REPO`, `DEADMAN_PING_URL` | `.env` | GitHub watch loop and dead-man switch for the external watches |
## 19. Appendix C: process to code map

| Process | Primary code |
|---|---|
| BP-01 | `serve._route_player_request`, `serve._route_lane_*`, `theo_policy` |
| BP-02 | `sim.file_work_request` |
| BP-03 | `sim._refinement_step`, `_resolve_refinement` |
| BP-04 | `sim._breakdown_step`, `_resolve_breakdown`, `core/work_types.py`, `core/work_contract.py` |
| BP-05 | `sim.spawn_new_team_for_request` |
| BP-06 | `sim.queue_sprint`, `sprint_progress`, `close_sprint` |
| BP-07 | `sim.pick_next_due_index`, `_assign_due_item`, `on_call_agent`, `sim._normalize_dep_ids`, `sim._work_item_dependency_met`, `sim._prune_task_dep_cycles` |
| BP-08 | `sim._task_cycle`, `content._server_content_dispatcher`, `code_workspaces`, `staged_work`, `work_reuse`, `completion_watchdog`, `transport_recovery`, `repeat_work` |
| BP-09 | `sim._enter_peer_review`, `_peer_gate_should_close`, `_sweep_stuck_gates`, `review_quality.artifact_checks`, `url_evidence.citation_errors` |
| BP-10 | `serve._classify_failure`, `_record_failure`, `sim._send_back_after_failure`, `sim._repair_approved_tools`, `repeat_work`, `transport_recovery`, `review_quality.clean_vote_errors` |
| BP-11 | `sim.finish_task`, `_deliver_card_report`, `serve` feedback endpoint |
| BP-12 | `sim.create_product`, `product_release_record`, `content._run_product_build_content` |
| BP-13 | `sim._roadmap_step` |
| BP-14 | `sim._consensus_relay_step` |
| BP-15 | `sim._retro_step`, `close_sprint`, `_record_sprint_velocity` |
| BP-16 | `sim._social_step`, `_resolve_social` |
| BP-17 | `sim.queue_meeting` |
| BP-18 | `sim.set_charter`, `get_charter`, `_charter_alignment` |
| BP-19 | `sim._start_auto_hire`, `_complete_auto_hire`, `_resolve_onboard_meeting` |
| BP-20 | `sim._start_auto_firing_review`, `_resolve_firing_review`, `_fire_decision` |
| BP-21 | `sim._grade_completed_task`, `_coach_low_grade`, `_coaching_loop_step` |
| BP-22 | `sim._rule_mine_step`, `serve._mine_rule_proposals` |
| BP-23 | `sim._success_mine_step` |
| BP-24 | `sim._archive_distill_step` |
| BP-25 | `serve._launch_adversarial_village`, `_adversarial_village_tick` |
| BP-26 | `sim.add_research_topic`, `_check_schedules` |
| BP-27 | `sim._standing_task_sweep`, `schedule.StandingTask` |
| BP-28 | `sim.add_pipeline`, `_check_pipelines` |
| BP-29 | `sim.queue_once`, `serve.intent_schedule_once` |
| BP-30 | `sim._check_schedules`, `content._run_skill_review_content`, `_run_distill_content` |
| BP-31 | `sim.queue_bug`, `on_call_agent`, `_escalation_step` |
| BP-32 | `serve.page_probe`, `_screenshot_url_sync`, `_run_browser_act_sync`, `_sync_safari_cookies`, `captcha._captcha_crop_b64`, `sandbox/browser_driver.py` |
| BP-33 | `serve` device check-in endpoint, `sim.record_device_checkin` |
| BP-34 | `sim.wiki_write_page`, `wiki_read_pages`, `serve.propose_wiki_page`, `approve_wiki_proposal` |
| BP-35 | `sim.record_memory_provenance` |
| BP-36 | `evidence.py`, `url_evidence.py`, `serve` evidence endpoints, `content._run_research_content` |
| BP-37 | `content._run_research_content`, `config.research_desk_passes` |
| BP-38 | `serve` library endpoints, `fs.py` |
| BP-39 | `content._make_skill_publisher`, `_build_skill_card` |
| BP-40 | `memory.py`, `serve._ask_core` |
| BP-41 | `serve._decision_cache_*`, `_append_decision_tape`, `_verify_decision_tape` |
| BP-42 | `bank.py`, `serve._accrue_spend`, `_spend_ledger_*` |
| BP-43 | `serve.refresh_model_tiers`, `_resolve_model_tier`, `_jev_quorum_choice_sync` |
| BP-44 | `sublow.py`, `jev_grants.py` |
| BP-45 | `bank._task_budget_*`, `sim._notify_task_budget_exhausted`, `_director_grant_budget_reopen` |
| BP-46 | `serve._page_request_*` |
| BP-47 | `jev.py`, `serve._jev_quorum_choice_sync`, `_jev_choice` |
| BP-48 | `serve._resolve_pending_escalations_sync`, `_escalation_floor` |
| BP-49 | `sim.request_player_input`, `request_player_input_verdict`, `resolve_player_ask` |
| BP-50 | `serve` credential endpoints, `mint_capability_handle`, `resolve_capability_handle`, `config._load_credential_access`, `tank_accounts.py`, `totp.py` |
| BP-51 | `serve._validate_api_service_spec`, `_approve_api_service_proposal` |
| BP-52 | `serve` browse, curl, execute, egress, VPN code, `_browser_profile_dir`, `_sync_safari_cookies`, `serve._url_trust_verdict` |
| BP-53 | `serve` grant endpoints, `config.get_grants_config`, `world/grants.json` |
| BP-54 | `serve.wrap_external_content`, `verify_boundary_intact` |
| BP-55 | `serve._prune_logs`, `_backup_loop`, `_verify_decision_tape`, `save_state_to_db`, `state_updates.preserve_guidance`, `theo_policy.TheoPolicy` |
| BP-56 | `serve.compute_health_snapshot`, `_health_check_loop` |
| BP-57 | `serve` player feedback endpoint, `sim._append_feedback` |
| BP-58 | `serve._peer_review_pass`, `_peer_review_tick` |
| BP-59 | `serve._idle_shutdown_loop`, `no_store` wake, `_NON_WAKING_READS`, `_NON_WAKING_WRITES` |
| BP-60 | `world/selfedit.py` (propose, apply_pass, request_window), `serve._dormancy_window_loop`, selfedit endpoints |
| BP-61 | `config` operator policy loaders (`bind_policy`, `AGENT_EDITABLE_POLICY_KEYS`), `serve` policy_edit tool case in the tool loop |
| BP-62 | `sim._mail_card_update`, `sim.set_issue_status`, groom-loop mail hooks |
| BP-63 | `serve._record_model_latency`, `serve._model_median_latency_ms`, `serve._speed_tie_order`, `serve._best_value_pick` |
| BP-64 | `apple_photos.py`, `serve._photo_review_from_image`, `_review_album_batch_sync`, `_photo_album_watch_loop`, photo review endpoints |
| BP-65 | `serve` confirmation endpoints, `confirmation_proposals`, `REQUIRE_CONFIRMATION_FOR_EXECUTION` |
| BP-66 | `plan_approvals.py`, `serve_parts/215_big_task_plans.py`, `serve._apply_staffed_plan`, `_apply_backlog_plan` |
| BP-67 | `serve_parts/425_ops_traces.py`, `serve_parts/430_jev_model_get.py` pulse route, `agents/pulse_ui.py` |
| BP-68 | `serve_parts/130_run_browser_act_sync.py`, `core/style.py`, `plain_writing.json` |
| BP-69 | `serve.supervisor_live_read`, `content._make_supervisor_live_read_executor`, `serve._ask_core` |
| BP-70 | `serve._url_trust_verdict`, `world/url_trust.py`, `bank._accrue_quota_call` |
| BP-71 | `serve._normalize_bookmark_url`, bookmarks ask tool, the bookmarks endpoints |
| BP-72 | `serve._normalize_knowledge_origin`, knowledge ask tool, the knowledge endpoints |
| BP-73 | `serve._outbound_webhook_emit`, `serve._deliver_webhook`, the webhook endpoints |
| BP-74 | `world/server/fast_path.py`, `fast_lanes.json` |
| BP-75 | `serve._draft_desk_create`, the draft-desk endpoints |
| BP-76 | `world/village/sim_parts/135_workflow_templates.py`, `world/server/serve_parts/428_workflow_templates_api.py` |
| BP-77 | `world/server/ws.py`, `world/integrations/rss.py`, `world/server/serve_parts/350_api_channel_execute.py`, `world/server/serve_parts/240_make_web_tools_executor.py` |
| BP-78 | `world/agents/pulse_ui.py`, `world/agents/content_parts/90_body_10.py`, `world/server/serve_parts/430_jev_model_get.py` |
| BP-79 | `core/epistemics.py`, `evidence.py`, `evidence_policy.py` |
| BP-80 | `server/serve_parts/446_steal_list_api.py`, `agent_replay.py`, `seer.py`, `issue_engine.py`, `server/serve_parts/447_investigations_api.py` |
| BP-81 | `core/harness_optimizer.py` |
| BP-82 | `village/sim_parts/165__scheduled_items.py`, `server/serve_parts/425_scheduled_items.py` |
| BP-83 | `agents/content_parts/70_body_08.py` |
| BP-84 | `server/serve_parts/395_operator_login_request.py`, `tools/agent_browser_login.py`, `tools/login_browser_session.py` |
| BP-85 | `village/sim_parts/118_village_shards.py`, `village/sim_parts/010__reclaim_orphaned_walking_tasks.py`, `server/serve_parts/477_village_mail_api.py` |
| BP-86 | `server/serve_parts/059_agent_rules.py`, `agent_rules.json`, `server/serve_parts/182_readonly_shell.py`, `agents/content_parts/70_body_08.py`, `server/serve_parts/425_scheduled_items.py` |
| BP-52 | `server/serve_parts/182_readonly_shell.py`, `server/serve_parts/360_curl.py`, `server/serve_parts/168_url_trust.py` |
| BP-87 | `server/serve_parts/398_work_queue_cancel.py` |

## 20. Appendix D: review checklist

Use this list when reviewing the document and the process.

- [ ] Every process has a named owner.
- [ ] Every process has a trigger and an end state.
- [ ] Every consequence-bearing decision has a gate.
- [ ] Every gate has a defined failure path.
- [ ] Every process leaves a record that can be audited.
- [ ] Every cadence is documented with its actual code value.
- [ ] Every owner-facing approval has a visible queue.
- [ ] Every changed BP section states the date it was verified against code.
- [ ] Every code change that changes a process updates its BP section in the same change request.
- [ ] Every consequence-bearing choice outside a named deterministic lane goes through JEV.
- [ ] Every Appendix C path still exists and still contains the named symbol.
- [ ] Every single-slot queue is intentional.
- [ ] Every lane without peer review has another quality control.
- [ ] Every budget stop has a recovery path.
- [ ] Every report citation is checked against the discovered-URL ledger.
- [ ] Every cited artifact is inspected, not trusted from prose.
- [ ] Every state save protects archived and terminal task rows from stale data.
- [ ] Every social browser run is read-only and uses a per-agent profile.
- [ ] Every CAPTCHA relay image is cropped to the challenge rectangle.
- [ ] Every credential access config failure grants nothing.
- [ ] Every bounded retry has a stop and a manual-attention path.
- [ ] Every kernel edit has a preflight, a post-restart health check, and a rollback.
- [ ] Every photo watch has a baseline, a batch cap, and a retry cap.
- [ ] Every doc statement matches the code or is marked as intent.
- [ ] Every process has a measurable outcome.
