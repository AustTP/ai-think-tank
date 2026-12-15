# Operator Runbook

Status: review draft
Date: 2026-12-15
Freshness: per section. Each section carries a "Last checked" date; re-verify a
claim against the cited code before relying on it, and update the date when you
do. New facts learned the hard way get appended in the same session that paid
for them.
Owner: operator (the player's operator agent)
Scope: configuration facts of the think tank as implemented in this repository:
identities, API surfaces, data model, dispatch flow, ingest layout, and CI gate
rules. Process design lives in BUSINESS-PROCESSES.md; immutable rules in
CONSTITUTION.md; deployment history in VPS-MIGRATION.md. No secrets in this
file, ever (no cookie values, no keys, no host addresses).

Framing borrowed from NVIDIA/auto-ontology (Apache-2.0): an ontology answers
six questions about a system -- what does it mean (concept), where is it
(mapping), what is connected (relationship), how is it calculated (metric),
where does it come from (lineage), should I trust it (certification). This
runbook is the hand-authored version of that layer for the tank's operational
surface. The certification element is the Last checked discipline above.

## Contents

- 1. Identities and auth
- 2. Card (issue) lifecycle and API
- 3. Teams, roster, dispatch flow
- 4. Database cheat-sheet (tank-pg)
- 5. Ingest layout (world/tools)
- 6. CI gate semantics
- 7. Coverage notes (what this runbook does not answer)
- 8. Change log

## 1. Identities and auth

Last checked: 2026-12-15.

- Player sessions: cookie name `ai_think_tank_session` (world/core/auth.py:30).
  Sessions persist in a `sessions` table with `expires_at`; a server restart
  does not invalidate them. The current session id is kept operator-side
  outside this repo.
- Agent auth: `X-Agent-Key` header against the `agent_keys` table.
- Agent-tier issue filing (ELI-40, world/server/serve_parts/220_create_issue.py):
  when `_operator_gate` fails, a valid agent key files the issue AS its owner --
  reporterId is forced to the agent, teamId is restricted to teams the agent
  belongs to, and the action is audited (`log_action` +
  `_append_passport_decision`) under the agent id. The player surface is
  unchanged.
- Operator-gated endpoints return `{'error': 'Unauthorized'}` with 401; a
  400 from an authed caller means the body failed a handler check, not auth.

## 2. Card (issue) lifecycle and API

Last checked: 2026-12-15.

- Store: `mc_issues` (id, title, status, created_ms, updated_ms, blob TEXT
  holding JSON). Keys are sequential `ELI-<n>` minted by the endpoint.
- Create: `POST /api/intent/issues`. Required fields are `teamId`, `type`
  (story|spike|bug|task|meeting), `summary`, `feature`
  (world/server/serve_parts/210_breakdown_into_shared_backlog.py:941).
  `deliverable` is additionally required for `type: task`
  (220_create_issue.py:73).
- Structured detail (userStory, acceptanceCriteria, never) rides INSIDE the
  `description` dict, not as top-level fields:
  `"description": {"userStory": ..., "acceptanceCriteria": [...], "never": [...]}`
  (220_create_issue.py:16). Top-level `acceptanceCriteria`/`never` are silently
  dropped -- observed 2026-12-15 (ELI-45 came back null, ELI-46 with the dict
  came back populated).
- Read: `GET /api/intent/issues` (optional `?teamId=`), newest first;
  `GET /api/intent/issues/{key}`.
- Transition: `POST /api/intent/issues/{key}/status` with
  `{"status": "open|in_progress|done|closed"}` (220_create_issue.py:119-137).
- Also: `POST /api/intent/issues/{key}/claim-met` (220:162) and
  `POST /api/intent/issues/{key}/block-dependency` (220:191).
- There is NO edit endpoint (checked 2026-12-15 by endpoint survey). A card
  filed with the wrong shape is closed and refiled; note the supersession in
  the new card's summary.
- Convention: NEVER mint `ELI-29.x`-style sub-keys for follow-ups; they are
  title text. The agent-tier path mints sequential keys for real follow-up
  cards (ELI-40's purpose).

## 3. Teams, roster, dispatch flow

Last checked: 2026-12-15.

- Teams live in sim state (JSON), not in a dedicated table. `mc_agents.team_id`
  is empty across all 151 rows -- do not query it for membership.
- Roster rows: `mc_agents` (id, name, role, status, blob); `status` is
  currently empty in practice; liveness is tracked elsewhere (`fired_agent`,
  `live_agent` tables).
- The eli program roster: Eli (Supervisor), Elin (Review Analyst), Felix
  (Review Analyst). Teams seen by issue volume: dev, nora, ben, june, ada,
  cora, harold, maya, eli, iris, cairo, quinn.
- Dispatch flow: a filed card lands in the owning team's backlog; the team's
  scrum master grooms it into sprints
  (world/server/serve_parts/210_breakdown_into_shared_backlog.py:935-941);
  workers pick work through the sim's work-request lanes
  (world/village/sim_parts/100__pending_work_requests.py,
  040_queue_sprint.py). Model-call budget gates actual execution: cards can
  sit in backlog while the provider balance is critical.

## 4. Database cheat-sheet (tank-pg)

Last checked: 2026-12-15.

Access: `docker exec tank-pg psql -U avnadmin -d avnadmin`.

- `usage_receipts.created_at` is an epoch DOUBLE: compare against
  `extract(epoch from now() - interval '2 days')`, not a timestamp literal.
  `cost_usd` is TEXT: cast `::numeric` before summing.
- `mc_issues` has NO teamId column; it is inside `blob`:
  `blob::json->>'teamId'`.
- Model pricing lives in `model_provider_catalog` (provider, model_id,
  prompt_price, completion_price, price_per_m, last_seen) and `model_catalog`.
  There is no `price_catalog` table.
- `health_alerts` (category, severity, message, ts) dedupes on exact message
  text.
- Table inventory worth knowing: catalog_price_daily, model_tiers,
  model_tier_fallbacks, model_latency_samples, model_benchmark_scores,
  service_price_observations, mc_agents, mc_issues, agent_keys,
  agent_failure_memory, agent_ltm, fired_agent, live_agent, roster_agent,
  sessions.

## 5. Ingest layout (world/tools)

Last checked: 2026-12-15.

- Rule: tools are generic; caller-specific facts live in JSON configs
  (world/tools/ingest_*.json). Commit 60d73489.
- `ingest_reddit.py` + `ingest_reddit.json` (backfill) / `ingest_reddit.daily.json`
  (last-24h). Reddit 403s datacenter IPs on all direct endpoints; sources are
  the PullPush and Arctic-Shift mirrors, split at PullPush's measured index
  lag (`pullpush_until` in the config; re-measure before reuse).
- `ingest_arxiv.py` + `ingest_arxiv.json` / `ingest_arxiv.daily.json`. arXiv
  API facts encoded in the tool: single-category queries + 14-day windows,
  ascending sort, shallow offsets (deep start values 500 in storms), resume by
  id dedup, append-mode.
- Data lands under `library/ingested/sources/<source>/...`; daily runs write
  date-named dirs (e.g. `2026-12-15/`). Host crontab: reddit 06:00 UTC,
  arXiv 06:10 UTC, logs in /tmp/opencode (operator-side, not in repo).
- Review-program data contracts: reddit rows carry id, created_utc, title,
  selftext, score, num_comments, author, permalink, over_18, link_flair_text;
  arXiv rows carry id, title, summary (abstract), authors, primary_category,
  categories, published, updated, pdf.

## 6. CI gate semantics

Last checked: 2026-12-15.

- The gate job (.github/workflows/ci.yml:319-322) runs
  `bash world/tests/run_cov_all_py.sh` then `node world/tests/js_coverage.mjs`.
- Python side: union coverage over `world,scripts,health` + the sandbox
  checkout helper, omitting tests, scripts/soak_tank.py, and the operator CLI
  tools listed in the omit line (ingest tools, browser-automation CLIs).
  Floor: `--fail-under=90`.
- The floor compares the INTEGER-ROUNDED percentage: exact 89.5%+ reports as
  90 and passes. Do not let exact coverage drift near 89.5; the margin was
  bought with test_generate_schematic_village.py + the omit list (commit
  698af63f) after the 2026-12-15 red (run 49564903604).
- The script shards pytest per test directory because a single-process
  coverage run collides on sqlite write contention (script header, three
  incidents). Keep that structure when adding test dirs.
- Test failures inside the gate's shards can masquerade: pytest failure lists
  in the log may be warnings-summary attributions, not failures. Check for
  actual `FAILED` lines before chasing ghosts.
- JS side is node world/tests/js_coverage.mjs, currently 98%.

## 7. Coverage notes (what this runbook does not answer)

Mirrors auto-ontology's `check_answerable`: know the boundary of the map.

- Runtime addresses/hosts, session ids, keys: operator-local notes only.
- Process design, roles beyond dispatch mechanics: BUSINESS-PROCESSES.md.
- Anything not yet exercised by the operator: endpoint behaviors beyond the
  surveyed set in section 2 were not read line-by-line; anchors let you.

## 8. Change log

- 2026-12-15: created. Sections 1-7 checked against the code on this date.
  Source incidents: ELI-45 field-shape loss, 401 from wrong cookie name,
  60d73489 coverage-gate red, mc_agents.team_id empty, price_catalog miss.
