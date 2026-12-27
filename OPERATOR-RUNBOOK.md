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

Usage contract: read the relevant section BEFORE acting inside the tank,
verify any claim whose Last checked predates the current commit, and append
what you learn the hard way in the same session you learned it.

## Contents

- 1. Identities and auth
- 2. Card (issue) lifecycle and API
- 3. Teams, roster, dispatch flow
- 4. Database cheat-sheet (tank-pg)
- 5. Ingest layout (world/tools)
- 6. CI gate semantics
- 7. Runtime fleet (systemd + containers)
- 8. Host crontab
- 9. Env file, grants, live-state knobs
- 10. The world/*.json config fleet (config-not-code)
- 11. Coverage notes (what this runbook does not answer)
- 12. Change log

## 1. Identities and auth

Last checked: 2026-12-15.

- Player sessions: cookie name `ai_think_tank_session` (world/core/auth.py:30).
  Sessions persist in a `sessions` table with `expires_at`; a server restart
  does not invalidate them. Lifetime is 7 days (`SESSION_LIFETIME_S`,
  world/core/auth.py:31) -- a 401 right after a restart is the session hitting
  its 7-day expiry (or a stale cookie value), not restart invalidation;
  re-mint with `POST /login`. A 401 on a state read must be checked BEFORE the
  response is parsed: an empty-JSON fallback turns a dead session into a false
  "everything is empty" readout (observed 2026-12-22). The current session id
  is kept operator-side outside this repo. `POST /login` mints one
  (world/server/serve_parts/430_jev_model_get.py:279).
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
- Operator-cancel outcomes mint "[OPERATOR OUTCOME] ... -- write the rule"
  cards (world/village/sim_parts/160__stale_work_step.py:406-510): same
  title-root family cancelled 2+ times in 7 days -> ONE card for the owning
  team; its done-note (<=400 chars) harvests into `teamLessons[(team,
  taskType)]` at the 30-min sweep and rides future same-family instructions
  (_team_lesson_note_for, 140__supervisor_brief.py:1729); 3-day family
  cooldown arms at mint. LESSON: write these cards' rules as TESTABLE
  behavior with the evidence attached (commit, test file, mechanism, author
  field, disposition of the cited cards) -- reviewers correctly rejected 8
  prose-only drafts of the DEV-259 rule because the mechanism evidence
  (commit 55f7ff8c, tests/world/tests/village/test_dev259_operator_orders.py,
  the `filedBy=='player'` field minted server-side in _resolve_refinement)
  was not reachable from the sandbox; the auto-close guard then fired
  correctly. When the fix is code, the rule's "location" is the code path +
  its tests -- say so in the done-note.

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

Last checked: 2026-12-15 (guard list), 2026-12-15 (coverage detail).

Full guard inventory (.github/workflows/ci.yml, in order): gitleaks secret
scan (:57); environment template guard (:62, tests/core/test_env_template.py
-- every env var used by code must appear in .env.template); growth guard
(:66, scripts/check_file_growth.py); module boundaries (:69,
scripts/check_module_boundaries.py); business process map (:72,
scripts/check_business_processes.py); eval cases dry-run (:75,
evals/run_evals.py); model configuration (:78, scripts/check_models.py);
flake8 over world/ (:81); mypy on serve.py sim.py content.py selfedit.py
(:85); bandit same four files (:89); route auth reachability release gate
(:102 -- every HTTP route must reach an explicit authorization decision:
deny-by-default middleware, in-handler gate, or the reviewed allowlist in
world/tools/route_auth_audit.py); then the test shards and the coverage
gate (:319).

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
- Guard internals: growth guard = line budgets for the two monolith files in
  scripts/file_budgets.json; raising a budget is a same-commit edit with the
  reason in the commit message. Module boundaries = a RATCHET on the
  package-import graph (core/server/village/agents/integrations/tools): the
  exact legacy cross-package edges are allowlisted in the script; a new
  cross-package internal import fails CI. Model configuration check =
  validates world/model_bands.json against the tiers actually selected in
  think_tank.db. Business process map = every BP section needs a
  `**Last checked:**` date and Appendix C code paths must resolve in the
  repo.
- Test failures inside the gate's shards can masquerade: pytest failure lists
  in the log may be warnings-summary attributions, not failures. Check for
  actual `FAILED` lines before chasing ghosts.
- JS side is node world/tests/js_coverage.mjs, currently 98%.
- Finding the endpoint that owns a route: world/serve.py exec's every file in
  `world/server/serve_parts/` in sorted-filename order (serve.py:26-32); the
  numeric filename prefixes are load order. grep for the route string across
  serve_parts to find the owner.
- Incident tooling: `kill -USR1 <tank pid>` dumps all python thread stacks to
  stderr (registered via faulthandler, serve.py:22-23) -- standing tool for
  diagnosing RSS spins and wedges.

## 7. Runtime fleet (systemd + containers)

Last checked: 2026-12-15.

Unit sources of truth: `library/projects/systemd/` (installed copies under
/etc/systemd/system/).

- `think-tank.service`: the tank itself -- container image
  `ai-think-tank-server:latest` running `python3 serve.py 8936
  --host=$TANK_HOST`; drop-in override sets `TimeoutStopSec=8min`
  (a sim tick needs the grace). Operator restart:
  `sudo systemctl restart think-tank.service`.
- `think-tank-daily-restart.timer`: restarts the tank daily 09:15 UTC.
- `think-tank-restart.timer`: weekly restart Sun 04:15 America/New_York.
- `think-tank-db-backup.timer`: Sun 03:00 America/New_York,
  `scripts/pg_backup_weekly.sh` -- pg_dump custom format into
  `think-tank-db-backups/`; the VM runs pg_dump 18 via Docker
  (`PG_DUMP_BIN="$HOME/bin/pg_dump18"`).
- `think-tank-watchdog.timer` (2-minute cadence): 
  `/usr/local/bin/think-tank-watchdog.sh` -- external HTTP probe of the tank
  URL, restarts the service on wedge, escalates to Telegram (reads
  TELEGRAM_* from the .env), crash-loop guard: after 3 restarts within an
  hour it alerts instead of restarting.
- `think-tank-sim-watchdog.timer`: `scripts/sim_liveness.py --restart` --
  reads the atomic sim heartbeat written each tick phase and restarts from
  OUTSIDE the process; the in-process watchdog cannot recycle a writer wedged
  on the DB link.
- Container fleet (docker ps): ai-think-tank-server, ai-think-tank-egress-proxy,
  ai-think-tank-work-sandbox, tank-pg (postgres:18 on 127.0.0.1:5433),
  tank-searxng (127.0.0.1:8888), bgutil-provider (yt-dlp POT provider,
  127.0.0.1:4416), idea-auth.

## 8. Host crontab

Last checked: 2026-12-15.

- `20 5,11,17,23 * * *`: /home/ubuntu/bin/oci_cost_monitor.py (venv
  /home/ubuntu/.venvs/ocimon) -- OCI spend reads + rogue-instance sweep;
  alerts to health_alerts + Telegram; state in
  /home/ubuntu/.cache/oci_cost_monitor.json; prints "ok: ..." on quiet days.
- `10 6 * * *`: /home/ubuntu/bin/disk_hygiene.sh.
- `0 6 * * *` / `10 6 * * *`: the think-tank daily ingest crons (section 5).
- Logs: operator-side files (oci_cost_monitor.log, disk_hygiene.log,
  /tmp/opencode/*_daily.log); cron entries live only in `crontab -l`, not in
  the repo.

## 9. Env file, grants, live-state knobs

Last checked: 2026-12-15.

- `world/.env` (gitignored) is the runtime secret surface: TANK_HOST,
  TELEGRAM_BOT_TOKEN, TELEGRAM_ALLOWED_CHAT_IDS (comma-separated numeric
  allowlist), provider keys. `.env.template` is the checked-in shape and is
  enforced by the CI "Environment template guard" step: new env vars must be
  added to the template. A stale `.env.bak-pwrotate` exists operator-side.
- `world/grants.json` is the operator-edited JSON switchboard for agent
  access (file grants + app grants); edits apply WITHOUT a server restart.
  The same grants can be changed live via player-only `POST /api/file-grants`
  / app-grants endpoints (world/server/serve_parts/220_create_issue.py:369-...);
  `GET /api/file-grants` lists the merged view. Knowledge sources of type
  'local' must sit inside a granted folder (169_knowledge_sources.py:79-84);
  the repo root is NOT granted, only paths like library/ -- use a github
  origin for repo docs.
- Live sim-state knobs live in the `settings` table (key/value): jev_model,
  tier_provider, triage_cascade_enabled, credits_pause_state,
  allowlist_grants, url_trust_cache, panel_review_policy, and friends. Read,
  do not hand-edit; the sim owns writes.

## 10. The world/*.json config fleet (config-not-code)

Last checked: 2026-12-15. This is the operator's main tuning surface; each
file's header documents its own rules. Grouped by behavior:

- Live gates (edit + `POST /api/policy/reload` or save; no restart):
  tool_descriptions.json (overrides tool DESCRIPTIONS only; schemas/handlers
  stay in code), escalation_kinds.json (per-kind auto-resolve trust floors;
  a corrupt edit falls back to shipped defaults, never weaker), 
  browse_policy.json (always-block categories + standing read-only hosts),
  redaction.json (regex shapes scrubbed from logs/wiki/reports -- a MISSING
  shape means a leaked key lands verbatim, so add shapes before new key
  formats), plain_writing.json (banned phrases injected into every prose
  call), actions.json (action-name taxonomies; an action in code but not
  here is silently dropped from accounting; the passport hash-chain list
  deliberately stays in serve.py).
- Model routing: model_providers.json (per-band endpoint overrides,
  base_url/model/api_key_env/price_per_m, free_pool layering, pool_key rate
  pools, gemini "auto" model rotation) and model_bands.json (price bands,
  benchmark fallback chains, quality floors). api_services.json registers
  external services for the generic api_call tool (base_url, credential
  source, allowed paths, spend rule); service_costs.json prices metered
  endpoints -- add a price BEFORE first call or nothing accrues.
- OpenRouter spend floor (operator directive 2026-12-15): when the OpenRouter
  balance is at/below the $5 pivot floor (OPENROUTER_PIVOT_FLOOR_USD,
  world/server/serve_parts/130_run_browser_act_sync.py:818), ONLY the sublow
  band and the JEV lane may accrue on the account. Enforced by shipped
  machinery, no dialing needed: the 60s balance watch re-picks every other
  band's tier onto a funded provider (tier_provider pin or registry order,
  190_ingest_hf_open_llm_fallback.py:504-540), the call-time pivot redirects
  any straggler paid OpenRouter dial to straitly (130:~1560), free routes
  accrue $0 and stay, and JEV dials OpenRouter's decisions endpoint directly
  with its own chain and lane cap (160_local_file_tool.py:739), never
  pivoting. The 402 burst at a crossing is the migration moment (in-flight
  picks), not a policy violation.
- Paper-vs-real budget rule (operator directive 2026-12-15, "I currently only
  have funds in Straitly"): the ledger rollups are ESTIMATES
  (tokens x catalog price_per_m); only Straitly and OpenRouter expose live
  credit endpoints, every other dialing marketplace is fail-open with
  estimate-only spend (_provider_balance_exhausted,
  130_run_browser_act_sync.py:870-883). On 2026-12-15 the shared pool gate
  tripped at $100.04 of paper December spend (martllm $43.79 + straitly
  $38.57 + nous $16.74 + cheaperinference $0.50 + deeprelay $0.43) while
  straitly's own API reported $0.00 used of $6.96 -- the paper ledger
  blocked paid calls the real budget could afford. Fix shipped in .env:
  MODEL_ROUTER_POOL_USD=0 (gate off; cap 0 = disabled,
  world/integrations/bank_parts/00_header.py:755-761) and
  SPEND_CAP_USD=0 (global paper cap off; it sat at $97.71/$100 and would
  have re-created the outage within ~$2). The binding budget is now each
  provider's LIVE prepaid balance, checked at dial time
  (_straitly_has_budget, 130_run_browser_act_sync.py:886-892: stops when
  straitly credits hit 0), plus per-provider disaster brakes. Funded set =
  straitly only: NOUS/MARTLLM/DEEPRELAY/EXPLABS_SPEND_CAP_USD=0.01 (trips
  instantly, tier picker skips), CHEAPERINFERENCE already tripped at
  $0.50/$0.50, STRAITLY stays 100 as brake. Fairness across lanes is the
  shipped machinery: groomer-stamped per-task budgetUsd
  (world/integrations/bank_parts/00_header.py:381-392) + free-first pool.
  Straitly quirks: /api/v1/credits AND /v1/chat/completions BOTH work
  (verified 2026-12-15); the credits response's total_usage stays 0.00
  forever -- watch total_credits DRAIN, not usage. Caps and the pool gate
  are bound at import (100_teams_missing_scrum_master.py:419-451): .env
  edits need a server restart; SPEND_CAP_USD alone is live-reloadable via
  POST /api/env/reload (world/core/env_reload.py:36).
- Boot-seeded registries (runtime edits live in the DB table, file is the
  seed): rss_feeds.json, ws_feeds.json, watchlist.json (research topics;
  agent-added topics are appended BACK into the file).
- Village geometry/maps: collision_grid*.json, door_triggers*.json,
  scenes.json; meeting_presets.json.
- Structure/policy: grants.json (section 9), agent_rules.json, 
  credential_access.json (need-based short-lived credential handles,
  readOnlyHosts browser policy), endpoint_policy.json (endpoints silent
  while dormant, ADDED to the kernel safe set), operator_policy.json (team
  size/agent-count caps), doctrine_templates.json (standing-work templates a
  team adopts then owns), rooms.json + seed_profiles.json (overrides merged
  over kernel definitions), deployment.json, local_models.json,
  research_desk.json (multi-pass search structure), runbooks.json,
  webhook_channels.json (inbound channel -> ask mapping).

## 11. Coverage notes (what this runbook does not answer)

Mirrors auto-ontology's `check_answerable`: know the boundary of the map.

- Runtime addresses/hosts, session ids, keys: operator-local notes only.
- Process design, roles beyond dispatch mechanics: BUSINESS-PROCESSES.md.
- Architecture, JEV policy model, tier system, budget controls, security
  design, data model: DESIGN.md. Run-it instructions, repo layout, operator
  knobs: README.md. This runbook holds the sharp edges those two omit.
- Anything not yet exercised by the operator: endpoint behaviors beyond the
  surveyed set in section 2 were not read line-by-line; anchors let you.

## 12. Change log

- 2026-12-15: created. Sections 1-7 checked against the code on this date.
  Source incidents: ELI-45 field-shape loss, 401 from wrong cookie name,
  60d73489 coverage-gate red, mc_agents.team_id empty, price_catalog miss.
- 2026-12-15 (audit pass): added sections 7-9 after surveying the host --
  systemd unit family (daily/weekly restarts, weekly pg_dump backup, two
  watchdogs), container fleet, full crontab (oci monitor 4x daily,
  disk_hygiene 06:10), .env/.env.template guard, world/grants.json
  switchboard + live grant endpoints, settings-table knobs, and the
  knowledge-source local-origin rule (repo root ungranted; ks-2 lesson).
- 2026-12-15 (second audit, repo side): full CI guard inventory added to
  section 6; serve_parts exec-order convention + route-ownership grep tip;
  kill -USR1 stack-dump tooling; /login endpoint; cross-references to
  README.md and DESIGN.md in coverage notes. Honest note: the first pass
  surveyed the host thoroughly but the repo only partially.
- 2026-12-15 (full-file pass, player granted the whole repo): guard-script
  internals verified and written into section 6 (growth budgets in
  scripts/file_budgets.json, module-boundary ratchet, model_bands-vs-db
  check, BP date/path check); new section 10 indexes the entire world/*.json
  config fleet from each file's own header (live gates + reload path,
  model routing, boot-seeded registries, geometry, structure/policy);
  sandbox_egress_grants.json verified empty; idea-auth container identified
  as a spare work-sandbox (sleep infinity), name is a leftover label.
- 2026-12-16 (funding-outage + provider-scope pass): five commits landed.
  31a7f77c -- a credits-paused run is NOT a failure: it requeues with a
  fixed 30-min backoff (12-park valve) and never enters repair/pattern
  inputs; transport recovery exempts it. 03585aef -- the credits pause is
  PROVIDER-scoped (settings.credits_pause_state.byProvider): OpenRouter
  dryness never degrades funded Straitly calls; straitly pauses via its
  live /v1/credits endpoint before any 402. f1285432 -- a spike whose
  contract names a library/ path is sanctioned to write it
  (task_tool_policy._names_library_deliverable). 507205ab --
  write_library_file strips a single leading 'library/' prefix for NEW
  files too (the isfile-gated strip made triple-nested library/library/
  trees). 7e34e3a1 -- the scheduled-item failure breaker now sees its own
  item's failures: 'feature' (scheduled:<id>) survives every mint leg
  (queue_work, work_contract work_card projection, _assign_due_item,
  re-issues, orphan reclaim, repair mints) and a feature-tagged
  task_completed resets the streak. Live loop this fixed: the daily digest
  scan ran 110 times in five days (77 completions, 33 refusals) with the
  breaker's streak at zero. Operator notes: close issues ONLY through the
  API (POST /api/intent/issues/{key}/status) -- direct SQL on mc_issues is
  overwritten by the next projection pass; the login cookie name is
  ai_think_tank_session, not session_id.

## Client-engagement clearances (rental model) — 2026-12-16

Agents can be rented to external clients. Model (commits d2e15ced, da2724f5):

- Levels: internal (everything outside `clients/`, unchanged), `client:<name>`
  (confidential: `library/clients/<name>/`), restricted (`clients/<name>/restricted/`,
  named allowlist). Player/admin cross all boundaries.
- Clearances are roster fields (`clientClearances`, `clientRestricted`) granted
  ONLY via operator-gated `POST /api/clients/clearance`
  {"agentId", "client", "level": client|restricted|none}.
- Enforcement: read guard + `library_read_denied` log (in-process tool + GET
  endpoint 404s), search match filter, write guard on the FINAL
  post-village-namespacing path (POST /api/library/file 403), contamination
  gate (`_research_client_citation_leak`: a client deliverable citing another
  client's namespace is refused).
- `_task_client_scope(task)` derives a task's engagement from its own
  `clients/<n>/` references; two different clients = ambiguous = None.
- Classification inheritance: hybrid memory lands at
  `hybrid/<agent>/clients/<scope>/<task>.md`; scoped minutes land at
  `clients/<scope>/minutes/<task>.json`; scoped memory is never rag-embedded.
- Meetings: scoped meetings are staffed only by cleared attendees (uncleared
  facilitator loses the pin; no cleared staff = no convening, governance
  `meeting_scope_unstaffed`).
- Digest rule on both scan items: never read/quote `library/clients/`.

Known limitations (guidance, not enforcement): card-level visibility
(project_board/pulse show task titles/notes unscoped — keep client card
TITLES neutral, e.g. "[ENGAGEMENT] delivery check"); shared-room chat
discipline (the agenda's NEVER line); action_log rows keep real client paths
in the operator's DB record — agent-facing log redaction is a later slice.
File field-level sharing: classify at DOCUMENT level; mixed-classification
content = public summary + client-confidential appendix.

Slice 3 (commit cbe1ad23) -- card-level confidentiality, mechanically
enforced: project_board hides scoped tasks + counts from uncleared viewers;
team_status neutralizes scoped titles ("[engagement work -- title not
visible at your clearance]") and hides scoped queue items; a scoped task's
note never enters the shared findings buffer; the /api/chat hybrid bridge
serves relocated engagement memory only to cleared callers; scoped meetings
route to their own clients-<scope> room. Remaining known gap (discipline,
not enforcement): an agent manually typing client material into a
conversation -- conversation text is not stored tank-wide, so the exposure
surface is the note/card surfaces, which are now guarded. Before the first
real engagement, run the 10-minute denial drill: fake client file,
non-cleared agent tries read/search/write/cite/board/pulse, confirm the
denial logs.

## 2026-12-17

- Denial drill executed against the LIVE server (all PASS): uncleared
  read -> 404 (no existence leak), uncleared write -> 403 + no file,
  grant via POST /api/clients/clearance -> read 200 + write 200, revoke
  -> 404 again. Lesson learned: grant/revoke MUST go through the
  operator endpoint, never a raw state write from a second process --
  the server's own tick overwrites external state edits. Drill file
  removed; audit rows remain in action_log as the drill's trail.
- Digest value-add recap (operator directive) live: the
  sch-rvp-telegram-digest item now carries the VALUE-ADD RECAP block
  (one value-add line per ingested paper/post, honest no-value lines
  welcome) + the client-isolation rule; seed updated to match
  (bd6a60c8). Budgets at drill time: Straitly $34.26, OpenRouter ~$4.71
  (latch active), last-hour spend $0.17.

### Operator tier lock (commit fd0f0c33)

`MODEL_TIER_OVERRIDE` pins EVERY paid model band (low, mid, high, coding,
bounty, vision, aliased bands) to ONE model slug so a quality experiment
shows in the work itself, not in the routing. Value forms:
`model-id` (tier tables / default transport) or `model-id@provider`
(dials that provider directly; `_PROVIDER_DIALING` entry required).
`MODEL_TIER_OVERRIDE_UNTIL` bounds it in time (epoch seconds; empty =
indefinite). Availability guard is the existing model circuit breaker:
3 consecutive failures open the pinned model's circuit and the normal
tier ladder resumes until cooldown clears or restart. Untouched by
design: sublow (never spends), `@provider:<band>` operator pins (they
outrank the lock), and every `@freepool:` route.

LIVE 2026-12-17: `MODEL_TIER_OVERRIDE=z-ai/glm-5.3-flash@straitly`
(quality-drop experiment, no time limit). Verified: `tier_override_active`
edge logged exactly once; freepool lanes still rotate groq relays
(untouched); direct dial through the pin answered via Straitly's
transport (provider counter lastAt incremented, cost 2.28e-05). Revert:
empty `MODEL_TIER_OVERRIDE` in .env, restart.

### task-40134 disposition (verified 2026-12-17)

Card terminal in both task_live (cancelled) and task_archive (failed);
the delivered report is real and grounded
(`library/archive/1797197038760-report-task-40134.md`, verdict ADOPT +
conditions, 2026-12-13). Its alert classes were already tracked
(DEV-260/265/267/268); the false "no fetch evidence" refusal that killed
the card was the pre-ELI-74 false-refusal class, since fixed. Nothing to
re-open: the recommendation shipped as the scheduled digest item, and
the recap directive was added 2026-12-17. Recorded, not re-minted
(no follow-up cards until operator taste is recorded).

### Browser reliability: freefall patterns (commit ffac49d1, 2026-12-17)

From walidboulanouar/freefall (MIT), four patterns adopted for browser_act
(one op = one browser run; per-agent session Chromium unchanged):

1. Numbered element table + stale-target refusal. Every state read carries
   an `elements` table (n, role, name, value, enabled, rect, structural
   XPath; 80 entries max, names whitespace/format-char cleaned). Agents
   address `element: N` on click/fill/submit (or per-field in fill_many/
   login) instead of a CSS selector; the endpoint resolves N against the
   table stored from that agent's last result (130 `_ELEMENT_TABLES`) and
   the driver re-verifies the element's role+name RIGHT BEFORE acting.
   Page changed under the agent => `ok=false, staleTarget=true` + a fresh
   table in the same response. A result without a table clears the stored
   one (stale refs fail closed). No DOM mutation (pure structural XPath),
   so no new automation fingerprint.
2. Per-op clocks. Driver: navMs/actMs/stateMs/shotMs/totalMs (goto/read/
   fill/fill_many/click/submit/verify); endpoint adds classifyMs (Jev
   gate) and execMs (browser run). Carried in every browser_act result
   and in the action_log details for replay-style analysis.
3. Bounded verify op. `op=verify` + `expect`: ONE typed decisions call
   (JEV chain, never a tier pick, so the tier lock never touches it)
   judges the returned page state against the expectation ->
   verified true/false/unknown + verdictConfidence. Unavailable decisions
   model degrades to verified=null (never blocks).
4. Fixture-site E2E. `world/tests/integrations/test_browser_driver_fixture.py`
   drives the REAL driver + real headless Chromium against a loopback
   fixture page: table build, element click/fill, in-run stale refusal,
   fresh-table retry. Skips where playwright is absent.

Element addressing is one-shot-run-aware: each act is a fresh browser.
An element op that names no `url` inherits the page the stored table was
read on (2026-12-17 fix below); an explicit `url` still wins (e.g. after
a click changed pages). The stale check is exactly the guard for pages
that changed anyway.
Tool description updated (browser_step/browser_act) so agents prefer
`element: N` for clicks and fills.

Two defects ffac49d1 shipped were caught by the first live check and
fixed the same day:

- Element tables are keyed per AGENT + SANDBOX (commits 4c476c30), not
  agent alone: lanes can run browser ops for one agent concurrently
  (a live check while a background task works its own sandbox), and an
  agent-keyed slot would be swapped underneath one of them. The agent
  executor passes a stable sandboxId, so each investigation sandbox has
  its own table slot.
- The store never stored (commit 8e6590c6). `_finish_browser_result`
  passed `_read_browser_act_result`'s (parsed, err) TUPLE to the store;
  the store's `.get` raised, the swallow hid it, and every live element
  resolution failed with "no element table on file" while unit tests
  (which call the store with dicts directly) stayed green. Lesson: test
  the finish path, not only the pieces -- `FinishBrowserResult` tests
  now do that.
- verify's `criteria` must be a RECORD (id -> text) for the decisions
  API (commit 03b00d5a): the bare `'yes | no'` string 400s on the typed
  endpoint, and the chat fallback would have iterated the string's
  characters as options. Same shape the browser classifier already
  used.

LIVE (2026-12-17, post-restart): goto dreyx.com -> 76 elements + full
clocks; `click element:5` on the same sandbox resolved from the stored
table (ok, actMs clock, no staleTarget); `op=verify` with `expect` ->
verified=true @ 0.98, verifyMs 422.

A SECOND live check the same day caught a third defect: an element-
addressed click that named NO `url` launched the fresh one-shot browser
at about:blank, so the stale-target check (correctly) refused every
time. First misread as another store failure; the store was fine. Fix
(commit this section): the stored slot now also carries the page URL
the table was read on (`_stored_element_url`), and the endpoint injects
it into a click/fill/submit that names no url, BEFORE the read-only
social guard and classification, so the fresh browser lands on the page
the table describes (and a stored social-host page still gets the
write-guard). Verified live: goto example.com -> `click element:1`
with no url re-navigates from the stored page and clicks (its link
target, iana.org, is unreachable from this VM's tunnel -- unrelated).

### Per-band tier lock + free tier off (commit ebc02002, 2026-12-17)

The lock is now PER BAND: `MODEL_TIER_OVERRIDE_<BAND>` (bands: low, mid,
high, coding, bounty, vision) with `MODEL_TIER_OVERRIDE_UNTIL_<BAND>`
epoch bound per band (empty = indefinite). JEV tier-gate escalations
BYPASS the lock (contextvar `_JEV_ESCALATION_FLAG`; an escalated call
dials the band's real row, never the pin; fail-closed low keeps the
pin). Reasoning discipline + high-tier budget accrual match the raw
rows too (`_reasoning_band_slugs`).

LIVE: LOW/MID/HIGH/CODING/VISION pinned to
`z-ai/glm-5.3-flash@straitly`; BOUNTY keeps its explicit
`@provider:bounty` pin; sublow still bypasses (never spends). All five
`tier_override_active` edges logged post-restart; verified the ask lane
answers through the pin.

FREE TIER OFF: `model_providers.json` `free_pool.enabled=false` -- the
pool no longer serves ANY route (generic, declared, or aligned); paid
picks + tier fallback ladder are the only lanes. Revert: set enabled
back to true (mode was `free-first`). Post-restart verification: zero
freepool rows in action_log after restart ts 1797482xxx (the pre-restart
churn rows at 1797480291 predate the flip).

### Deterministic work surfaces (commit c3303473) — 2026-12-17

Eleven days of action_log (49,418 rows) were mined atel-style: find the
commands that repeat verbatim across agents and turn them into
deterministic server code. What changed, with the evidence that forced it:

- `POST /api/sandbox/files` (new, read-only): `context` mode walks the
  workspace budget-first (whole-file skips, oversize head+tail excerpts,
  optional `priorities` read first, optional `patterns`), `paths` mode is
  a per-path existence check, `list` mode is a top-level inventory. Every
  response carries `now`/`nowIso`. Replaces the 508x context-dump shell
  loop (14 agents), 130x phantom-asset probe (17 agents), 365x `ls -la`
  context summaries, and 44+ `[ -f ] && echo PYEXISTS` scope probes --
  each of those paid a container boot + Jev classify + agent round trip
  for a pure host-side read; now zero of any.
- Quality pipeline = ONE container: all steps run via a mounted driver
  that stops at the first failing step (identical per-step result shapes
  and action_log rows, steps carry `batched: true`), and the whole
  server-built step set is classified ONCE instead of once per step.
  ~370 verifies previously paid 6 boots + 6 Jev calls each. Docker-down
  falls back to the old per-step path (Colab fallback preserved).
- `read_library_file` accepts `paths` (up to 12 in one call, 50k char
  total budget) and prepends a re-read note when the same agent re-reads
  a file within 5 minutes (2447/5055 reads were such re-reads; the note
  never withholds content). `search_library` zero-match replies list the
  newest in-scope paths (58% of 2213 searches returned zero with nothing
  to act on; search->search was 995 adjacent pairs); `/api/library/
  search` returns the same list as `suggest`.
- `activity_log` tool (workers + supervisor lane): rank-scoped READ-ONLY
  own-history queries -- timeline (action filter, literal details search,
  beforeId paging) and summary (counts by action over windowHours).
  Previously the only log query surface was chief-of-staff-only.
- `/api/execute` responses carry `now`/`nowIso` (45+ calls were nothing
  but `date -u` freshness checks).

Suites at commit: server 4682 passed, agents+village 2557 passed,
driver fakes 68 passed. LIVE verified post-restart: context/existence
modes return real workspace reads with `nowIso`; a 3-step pipeline ran
in one container and stopped at the injected failure; activity_log
timeline/summary read real rows. Known pre-existing failure unrelated to
this commit: test_serve_plan_approvals PlanApprovalApi
test_budget_and_route_errors fails on clean HEAD too.

### Reputation pricing, library watercooler, pod-shop scoreboard (commits 210eb5d0, fbdce9c1) — 2026-12-17

From the a16z Big Ideas 2027 assessment (tank strongest in agent-labor-
market and firm-economics theses; three were buildable on existing
machinery):

- Track-record pricing: `rank_assignees` (core/policies.py) carries a
  trailing-reliability term -- mean of REAL deliverable grades only
  (fabricated fallbacks / gradeSuspect / auxiliary rubric excluded, same
  rules as sim's `_agent_trailing_grade`). Activates at >=2 real grades,
  proportional 4.0-weight delta around the 5.0 floor, soft preference
  never a lock, new agents unpunished. Shadow mode logs the reasons
  strings; flip `OPTIMIZATION_POLICY_MODE=apply` when the shadow log
  looks sane.
- Watercooler: `GET /api/library/serendipity?agentId=X&limit=2` returns
  high-trail in-scope files the agent never read (own-read exclusion
  from action_log; village + client-clearance filtered; files over
  `SERENDIPITY_MAX_BYTES` = 200k skipped after the live feed surfaced a
  53MB ingest corpus). `_gather_unified_context` appends a capped
  "Chance encounters (not requested -- FYI only)" block, EXTERNAL_DATA
  wrapped, degrading to '' on any failure.
- Pod-shop scoreboard: the telegram digest gains a 24h per-agent
  spend-vs-output section (tasks closed, chat spend, cost/closed card,
  blocked count, CONCENTRATION flag at 50%+ of window spend). Pure
  action_log SQL; expected on the next scheduled digest write.

### Scheduled Ubuntu 24.04 -> 26.04 release upgrade (the PQC audit's [os] fix)

The 2026-12-17 post-quantum audit (library/findings/post-quantum-audit-2026-12-17.md) put six RED
rows on ONE fix: an OS release that carries OpenSSL 3.5+. Scheduled for 02:00 in the night of
Sun Dec 20 -> Mon Dec 21 2026, as root at-job 1 (`sudo atq` to see, `sudo atrm 1` to cancel).

What runs, in order (files in /home/ubuntu/upgrade-26.04/):

- run-upgrade.sh: abort-sentinel check (touch /home/ubuntu/upgrade-26.04/ABORT to cancel), tank
  health gate, fresh backups (pg_dump 274MB, repo git bundle, dpkg selections, pip freeze, .env),
  telegram START notice, `systemctl stop think-tank.service`, noninteractive
  `do-release-upgrade -f DistUpgradeViewNonInteractive`, POST-UPGRADE-PENDING marker, reboot.
- tank-post-upgrade.service (enabled oneshot): on first boot, rebuilds the venv on a uv-managed
  CPython 3.12 (toolchain pre-cached and pinned-requirements install PROVEN on this host on
  2026-12-17; the distro python version is irrelevant), starts the tank, gates on /api/health for
  2 min, telegrams SUCCESS or PARTIAL with log paths. The old venv is kept at
  .venv-broken-2404-<date> rather than deleted.

Post-upgrade follow-ups (telegram reminder included): re-add the tailscale and nodesource apt
sources (do-release-upgrade disables third-party repos); both binaries keep running meanwhile.
Expected PQC result: system OpenSSL 3.5+ clears the openssl, python, curl, pip and postgres-libpq
RED rows; openssh on 26.04 carries mlkem768x25519; nodejs stays green. Re-run the audit's
machine sweep after the window and diff the scorecard.

Rollback story: no in-place rollback for a release upgrade (standard Ubuntu); the protection is
the backup set plus the fact that the tank's own stack (docker containers, uv-managed python,
repo) is OS-independent and re-hosting it on the new release is the path of least resistance.
The operator's own laptop: the full-window hands-on fallback is running post-upgrade.sh's venv
steps from a console if the tank health gate fails.

## 2026-12-22

- Free-tier revert: the 2026-12-17 "free tier off" note is stale. `model_providers.json`
  `free_pool.enabled` is back to `true` (re-enabled since 2026-12-17); free-pool lanes
  serve again, and the per-band `MODEL_TIER_OVERRIDE_<BAND>` pins in `.env` remain live
  tank-wide except where the VP bypass applies (below).
- Regional VP seating (config-not-code): regional VP agents live in
  `world/regional_vps.json` (village "main" currently: nora) and are flagged on the
  roster as role `regional_vp`. Their model tier follows config seating, not the
  specialist-team flash dial. Two hardening commits: `fb25dff7` (the ask lane offers the
  `_SUPERVISOR_LIVE_READ_TOOL` to a seat whose role agrees with a VP/director pick;
  `world/server/serve_parts/250_ask_core.py`) and `bad82e59` (live role must not be
  `worker`/`contractor` -- id equality alone was the hole). Tests:
  `world/tests/server/test_supervisor_capabilities.py`.
- VP tier bypass (commit `98eb00f5`): `_VP_TIER_BYPASS` contextvar in
  `world/server/serve_parts/060_resolve_capability_handle.py` makes `_tier_override_spec`
  return None for a regional VP seat, so `MODEL_TIER_OVERRIDE_*` pins go inert there and
  the normal tier ladder applies. The contextvar is set by the ask lane after pick
  resolution and by `_set_free_pool_actor` per dispatch
  (`055_free_pool.py`, seating read from `070_is_latency_sensitive.py`), and cleared for
  non-VP stamps. `096_specialist_flash.py`'s flash pick also stands down under the bypass
  (commit `10598480`). Verified live: nora's ask turn rode `qwen/qwen3.8-27b` via the
  free pool, not the flash pin.
- team_digest SQL bug (commit `1bd51d9b`): `_translate_boolean_sum` in
  `world/db_backend.py` double-wrapped an already-CASE body into
  `CASE WHEN CASE WHEN ok=1...`, which Postgres rejects ("argument of CASE/WHEN must be
  type boolean"). Bodies starting with CASE now pass through unchanged. Regression test
  in `world/tests/server/test_db_sandbox.py`. Symptom: team digest panels 500/empty for
  boolean SUM expressions.
- Adaptive scan cadence (commit `a3dda57f`): village scan items keep the hourly base but
  sprint to 30 min when signal rows (task_failed, help_signal, model_circuit_broken,
  free_pool_fallback, completion_refused, escalation, admin_park_task, telegram_alert)
  exceed 8/hr, and stretch +1h per consecutive quiet hour to a 4h cap. State counter:
  `scheduledItemsQuietHours`. Implementation: `_scan_signal_interval_ms` in
  `world/village/sim_parts/165__scheduled_items.py`. The cadence is the operator's
  observability dial by proxy: a stuck-at-4h board means a quiet tank, a pinned 30-min
  scan means an incident.
- Slack chain hardening, two facts worth keeping: the ask-turn deadline is bounded by
  `_SLACK_ASK_TURN_TIMEOUT_S` (env `SLACK_ASK_TURN_TIMEOUT_S`, default 600,
  `398_slack_bridge.py`); a dedupe that swallows a reply is unblocked by deleting
  `conv:<channel>:<ts>` and `replies:conv:<channel>:<rootTs>` from the
  `slack_bridge_book` setting. Chain cap ships via commit `ca9a322e`.
- Lesson (verification discipline, learned the hard way): an agent's review VERDICT is
  decoration until its receipts check out. Nora's chain-cap review cited "PR #93" --
  no such PR exists (this repo pushes directly to main) -- and her earlier board read
  reported a sync metric that does not exist anywhere in any tank surface. Receipts
  (verbatim tool results, digests matching live state) count; tool-naming narrations and
  verdict prose do not. Ground-truth board readout lives in
  `library/analysis/board-readout-2026-12-22-utc.md` (commit `41424020`).

### Operator directive: standing maintenance is the chief of staff's job (2026-12-22)

OS release upgrades and similar standing maintenance are the chief of staff's
(eli's) responsibility, not the operator's. When the tank is back after the
2026-12-22 26.04 run, eli gets a card to own this class: verify the tank's
pre-flight (apt updates cleared + a reboot INSIDE the run before
do-release-upgrade -- the 2026-12-21 attempt aborted on both, 31 pending
updates first, then "you have not rebooted" after clearing them), run the
upgrade, confirm PRETTY_NAME + health, and update this runbook.

### 26.04 upgrade landed (2026-12-22)

Completed 21:47 after two aborts and one interference event, all runbook
valuable: (1) the 02:00 Dec 21 job aborted on 31 pending apt updates,
(2) the Dec 22 retry aborted on "you have not rebooted" after clearing
them, (3) the successful run required apt-upgrade + reboot INSIDE the run,
then maintenance mode. Result: Ubuntu 26.04.1 LTS, OpenSSL 3.5.5, venv
rebuilt on 3.12, tank healthy. Notable outcomes shipped into the operators'
tooling (reference copies in library/projects/systemd/):

- HTTP watchdog state moved off root-owned /run to /home/ubuntu/.cache/
  (the old writes 403'd silently, so the crash-loop guard never engaged).
- run-upgrade.sh now enters maintenance mode (http timer stop +
  /tmp/think-tank-sim-watchdog-pause) after the health gate, and every
  exit path re-arms both watchdogs; post-upgrade.sh re-arms on boot.
- Standing maintenance ownership belongs to the chief of staff per the
  2026-12-22 operator directive above.

### Slack bridge hardening (2026-12-23, commit 9e456fe8)

Four holes closed, all from live incidents 2026-12-22:
- Turn ledger: `book['asked']` entries are now {state, at} (running/done/
  failed/stale). Sweep overlap dedupes on running/done/failed; a STALE entry
  (turn lost to a restart, no reply ever landed) is re-askable.
- Lost-turn reporting: `_slack_sweep_stale_turns` posts one honest
  "turn was lost -- re-send" note to the thread when a running turn ages
  past 2x the deadline (process restart mid-turn), then flips it stale.
  No more silent orphaned waits.
- Two-stage deadline: soft deadline posts one "Still working (Ns)" note;
  the answer still lands when the turn finishes; hard kill at 3x exists
  only for a wedged provider call. Env dial: SLACK_ASK_TURN_TIMEOUT_S
  (soft; hard is 3x, not separately configurable).
- Cursor-on-success + pending replies: read cursors advance only past
  messages whose ask spawned (spawn failure re-reads next sweep); a reply
  post that fails entirely is queued and retried (3 attempts) instead of
  dropped. Reply chunking returns all-or-nothing success.

### Roundtable command (2026-12-23, commit ec9a1256)

Bounded multi-worker tables in Slack. In any card or conversation thread the
operator (human) replies:

    roundtable: ada iris
    Should we close task-235 or re-card it? Context...

Each named worker answers once (posted prefixed with their id, answers in
parallel, no worker sees another's answer), then ONE synthesis turn by the
first named worker (or the conversation thread's agent) posts a verdict.
Caps: 4 workers (overflow stated in-thread, never silently dropped),
1200 tokens per turn, hard kill at the shared 3x bound, failures recorded
as their own line so synthesis still fires. No cross-replies by design --
free multi-worker chat stays in village mail.

### Observability builds (2026-12-23, commit 17342c0b)

Three panels, all reusing existing state - no new write surface:
- /mc "Spend" screen: spend-burning (live cards by ownSpendUsd; the
  40-pass grind of 2026-12-23 would have been visible here immediately),
  spend-teams (roll-up by team), spend-events (budget/abandonment trail
  from action_log, 24h). Sealed queries in world/server/mc_queries/.
- /mc "Memory" screen: conversation replay from stm_messages (ask-lane
  turns; slack-vp:nora was the first live session). Session picker,
  newest-last, agent derived from the session id prefix.
- /pulse "Failure surface" panel: renders the existing regional-VP
  instrument GET /api/ops/failures?hours=12 for the player session:
  executeBlocks with counts, classifier-unavailable tally, failed-action
  count, health alerts. The panel uses the leadership API; it does not
  widen its auth.

### Full card-surface close-out (2026-12-23, operator-directed)
The 1,230 open issue cards were reduced to a clean surface via
POST /api/intent/issues/{key}/status (player session):
- 447 set to `done` (their linked archived task genuinely completed)
- 779 set to `closed` (linked work failed/cancelled, or never queued:
  scan/report output and backlog debris)
- 3 left open on purpose: DEV-381, JUNE-121, JUNE-138 -- each still has a
  live blocked task behind it
Mechanism notes learned here:
- The status endpoint is a plain state edit plus a linked-request resolve;
  it does NOT mint outcome cards or mail teammates, so 1,229 closes
  produced zero chatter (verified: no task_assigned/telegram_sent/
  issue_created deltas in the following 30 min).
- Closing cards canNOT be done by direct SQL: mc_issues rows are a
  projection of the sim state blob and get rewritten by the next save. The
  API is the only durable path.
- Linkage truth lives on the task side: task blobs carry issueKey; issues
  do not carry taskId. Terminality joins are done from task_live +
  task_archive onto issue ids.
- The tank's other mechanism is unchanged: nothing auto-closes issue
  cards on task completion; keep the surface honest by closing on the
  same visit that lands the work.

### Terminal-task auto-close (2026-12-23, commit 56aa0d63)
The 1,229-card corpse class is now structurally closed: any task reaching a
terminal state resolves its linked issue card in the same mutation.
- `sim.resolve_issue_for_task(state, task, status)` in
  100__pending_work_requests.py -- idempotent, best-effort, missing linkage
  is a silent None. Success -> `done`, pipeline-reject/cancel -> `closed`.
- Hooked at all three terminal sites: `finish_task` success (050),
  `_release_agent_after_failure` (070), operator card cancel (397).
- The still-no-auto-close class: completion-REFUSED tasks ('failed' with a
  pending repair child) deliberately stay open -- they are not terminal.
- The board floor is now zero orphans: land work, card closes itself.
  Human closing cards after the fact remains for operator overrides only.
- Pre-existing test failures (not from this change, verified on a stashed
  clean tree): test_operator_freeze_lift_admits_minting,
  RssWatermark::test_watermark_from_cgroup_limit, and
  test_specialist_flash_pick_inert_for_vp_seat (full-run order pollution;
  passes standalone).

## 2026-12-23 (second entry)

### Pilot-readiness wave 1 (commit e50fec9a)
Assessment: library/assessment/commercial-readiness-2026-12-23/ (gaps
G1-G8), disposition addendum: gap-remediation-wave1.md in the same dir.
What operators gain:

- Pilot customer registry: GET/POST /api/pilot/customers,
  POST /api/pilot/customers/{id}/status, /{id}/revenue
  (player session). Each customer: id, name, villageId,
  budgetMonthUsd, status, libraryNs. Inbound revenue is bookkept in
  pilot_customer_revenue (Postgres, never the state blob).
- Per-customer cost + budget enforcement: spend from a customer's
  village also lands in a __customer__/<id> rollup bucket of kv_spend;
  over-budget pauses that village's model calls only (429
  customerBudgetExhausted). Wired at /api/chat, sublow, jev lanes and
  village art.
- Client-library delivery gate: every /api/library/file write into
  clients/ or villages/*/clients/ is injection-scanned, hashed into
  pilot_customer_deliverables, and must pass the resale checklist
  (world/core/resale_check.py: quotes, cited-URL trust bands;
  fail-closed 409). External-source writes stay quarantined to
  pending_review/ before the gate.
- Village kill switch: POST /api/ops/villages/{id}/disable|enable.
  Disabled village: relay refused, directives withheld, own sim pauses
  itself. villages_registry.disabled column.
- Agent quarantine: POST /api/ops/agents/{id}/quarantine|unquarantine|
  revoke-key. Quarantine sets agents[id].quarantined (blocks assignment
  and pins) AND wipes standing credentials (agent_keys, temp grants,
  capability handles). All three ops endpoints are
  confirmation-gated (428 propose/confirm flow).
- Provisioning: tools/village_new.py now does DB init -> registry
  register -> env file (0600, with --seed-roster/--seed-admin-ids) ->
  optional pilot customer (--customer/--budget) -> optional launchd
  (--launchd, macOS) -> --wait polls until heartbeat reads alive.

Deferred (documented, with cause, in the addendum): G7 scale ceilings
(kv_spend still one row; sim tick still O(N) under one lock), payment
rails, customer download portal, per-digest source manifests, key
rotation.

Post-deploy checks: receipts replay clean (usage_receipts applied=1),
no boot errors, new endpoints 401 without session.

### Pilot demo village pilotdemo (2026-12-23, commit de23c781)
G6 provisioned end to end with tools/village_new.py; G4 kill switch
drilled live. Recipe for THIS host (Linux; the tank container shares the
host network):

- DB: `docker exec tank-pg psql -U avnadmin -d avnadmin -c "CREATE ROLE
  <id> LOGIN PASSWORD '...'" -c "CREATE DATABASE think_tank_<id> OWNER
  <id>"`. DSN host is 127.0.0.1:5433 (tank-pg publishes 5432->5433).
- Tool: run INSIDE the tank container (host python3 has no fastapi):
  `docker exec -e THINK_TANK_SESSION_COOKIE="ai_think_tank_session=$SESS"
  -w /home/ubuntu/think-tank ai-think-tank-server python3
  tools/village_new.py --id <id> ... --customer "Name" --budget N`.
  It reads the parent token from the repo root .env and the operator
  session from THINK_TANK_SESSION_COOKIE (needed for the pilot-customer
  POST and the registry poll).
- Village process: a second container from the same image
  (`docker run -d --name ai-village-<id> --network host --restart
  unless-stopped -w /home/ubuntu/think-tank/world -v
  /home/ubuntu/think-tank:/home/ubuntu/think-tank -v /tmp:/tmp -e
  THINK_TANK_DB_URL=... -e THINK_TANK_VILLAGE=<id> -e
  THINK_TANK_PARENT_URL=http://100.88.51.79:8936 -e
  THINK_TANK_PARENT_TOKEN=<full token from .env> ai-think-tank-server:latest
  python3 serve.py 8938 --host=100.88.51.79 --max-idle-minutes=0`).
  api_base MUST be an address the PARENT can dial (100.88.51.79, not
  127.0.0.1). 105's heartbeat now falls back to the repo .env for the
  token, so a container without the env var also works.
- pilotdemo state: village alive (container ai-village-pilotdemo,
  restart=unless-stopped), customer "Pilot Demo LLP" $25/month active,
  roster seed pd1 (Pia Demo, Director, no API key -- the village idles).
- Kill-switch drill (live, 2026-12-23): disable -> registry disabled=true
  -> relay-card refused 409 villageDisabled; enable -> relay passes body
  validation again. Village-side pause flag set on the next beat
  (test-covered); verified via the parent-side doors.

NOTE (policy, unset by design?): REQUIRE_CONFIRMATION_FOR_EXECUTION is
NOT in production .env, so the confirmation gate on the new ops
endpoints (disable/enable/quarantine/revoke) is armed but INACTIVE:
actions run immediately. Set `REQUIRE_CONFIRMATION_FOR_EXECUTION=1` in
.env to require the 428 propose/confirm phrase dance (no restart
needed; confirmations.required() re-reads the env each call).

### Village -> parent spend loop (2026-12-23, commit 4c176035)
G5 closed the spun-out-village case. Without it, a village's priced calls
landed ONLY in the village's own kv_spend: the parent's __customer__
bucket, the /api/pilot/customers view, and the budget gate never saw a
cent of it.

- Village side: every priced call appends to serve._VILLAGE_SPEND_OUTBOX
  (in-memory, 00_header); the heartbeat loop (105) flushes one batch per
  beat (POST /api/villages/{id}/spend, X-Parent-Token). Failure keeps the
  outbox for the next beat; a crash loses at most one beat of forwarding
  while the village's own ledger stays complete.
- Parent side: the spend endpoint records each call as a usage receipt
  with idempotency key `village:<id>:<village receipt id>` and calls
  _replay_usage_receipts() immediately (the boot replay runs once per
  process; a plain ledger read left new receipts unapplied -- fixed in
  the same commit). The existing replay resolves the __customer__
  dimension from the parent's registry map.
- Enforcement: the heartbeat reply now carries `customerBudget` (the
  over-cap status or null); 105 stores it as serve._VILLAGE_CUSTOMER_BUDGET
  and _customer_spend_status falls back to it for villages with no local
  map entry (stale by at most one beat; a local map entry always wins).
  The village's model lanes then 429 with customerBudgetExhausted.
- Live drill: 3 synthetic receipts (drill-model, $0.0196 total) through
  the endpoint -> parent ledger __customer__/pilotdemo accrued, view
  monthUsed updated; cap lowered under spend -> heartbeat reply carried
  the over-cap status; cap restored. The $0.0196 of drill spend stays in
  the ledger on purpose (audit trail).

### G7 slice 1: receipt marker window (2026-12-23, commit b2502408)
The kv_spend blob's `__receipts__` key stored EVERY applied receipt id
forever: 63,895 ids = 3.26 MB of the 4.08 MB blob, re-serialized on every
priced call. The marker is now a rolling window of the last 1000 ids
(`_RECEIPTS_MARKER_KEEP`, bank_parts/20_receipts.py); the
usage_receipts.applied flag (same transaction as the projection write)
remains the real exactly-once guard, and the window keeps the crash
guard for the recent horizon. Legacy blobs shrink to the window on the
next write. Live effect: 4.08 MB -> 876 KB blob, ledger read 89 ms ->
35 ms. Next G7 slices (deferred with cause in the assessment addendum):
per-bucket ledger rows (accrual RMWs one row instead of the merged blob)
and a byDay retention cap (~450 buckets carry 1,399 day keys today).

### Test-infrastructure fixes (2026-12-23, commits 3d8d0d48..66cd8810)
The full `tests/` sweep is now GREEN end to end (12,094 passed, 22
legitimate skips). Getting there surfaced one REAL production bug and a
set of environment drifts:

- REAL BUG (commit 3d8d0d48): the wave-1 edit nested the DIRECTOR
  rollup block inside `if customer_id:` in bank_parts/00_header.py --
  every `__director__/*` bucket silently stopped accruing since the
  wave deployed, making director budget ceilings inert. Dedented and
  regression-locked in test_pilot_bank.
- /tmp is tmpfs (~12 GiB) on this host; tests that relocate
  THINK_TANK_DIR into tempfile.mkdtemp() hit the 20 GiB disk-pressure
  guard. Run pytest with `-e TMPDIR=/var/tmp` (host volume, 114 GiB).
  tests/integrations got a conftest pinning `_disk_free_gib` for that
  dir; the guard itself stays tested in tests/server.
- The tank container had no /etc/passwd entry for uid 1001 (getpass/
  git-ident lookups died). Fixed live in the container AND in
  /home/ubuntu/bin/tank-server-container.sh (idempotent post-create
  exec, survives container recreation; that file lives OUTSIDE the
  repo).
- Operator env cleanup: /etc/think-tank.env carried
  CARD_PATTERN_FREEZE_LIFT=Land one PR from the 2026-12-19 incident --
  a permanent bypass of that pattern's freeze. Cleared (commented) in
  /etc/think-tank.env; containers restarted. The test now pins the env
  so monkeypatch's ambient restore cannot re-arm the valve mid-test.
- Container playwright cache was out of sync (image expects
  chromium-1223; the host cache had 1255, mounted read-only). Installed
  the matching build via a throwaway container from the same image with
  PLAYWRIGHT_BROWSERS_PATH=/cache.
- Duplicate test basenames (freepool reconcile, freefall connector in
  two dirs each) broke full-run collection with import-file-mismatch;
  renamed the older tests/core copies (commit 35371701).
- Environment-dependent tests now pin their knobs (nous promo cap,
  SPEND_CAP_USD=0 uncapped plans, TANK_RSS_GUARD_FRACTION=60,
  CAPTCHA_AUTO_SOLVE=cloudflare, leaked _specialist_escalated state).

### G7 slice 2a (2026-12-23, commits 320a6a3b + 722f553e)
The ledger's byDay series now keep 45 days of day-level detail
(`_SPEND_BYDAY_KEEP_DAYS`, bank_parts/00_header.py): every consumer
reads the current month (caps, gauges, customer budgets) plus a
7-day burn window; older day detail falls out on write, and a one-time
boot sweep prunes every series. Month-level history stays in byMonth
(funding forecast averages unaffected); `used` totals never touched.
The remaining blob bulk is 6,544 per-task `__task__/*` buckets (slice
2b, scoped in the assessment addendum, deferred with cause).

### G7 slice 2b (2026-12-23, commit 6be864a8)
Task-spend buckets (`__task__/*`) now live in their own per-task table
(`kv_task_spend`, one row per task). The main kv_spend row is
task-free: 877 KB -> 186 KB, 7,007 -> 463 keys on migration (live).
Task accrual and the budget gate are one-row read-modify-writes; task
rows age out after 60 idle days (`_TASK_SPEND_KEEP_DAYS`). The main
ledger row is bounded in both width and depth; the G7 growth problem
is closed. Slices shipped across 2026-12-23: rolling receipt-marker
window (b2502408), byDay retention (320a6a3b), task-bucket table
(6be864a8).

### Village budget-gate fix + live end-to-end drill (2026-12-24, commit 427a162b)
The live drill against the pilotdemo village caught a real G5 bug: the
village's customer-budget gate compares the heartbeat snapshot's
`villageId` against the SIM-LOCAL village id. A spun-out deployment's
sim world keeps its own id (`main`); the parent's registry id is
`pilotdemo`. The snapshot could never match, so lowering the budget to
0.01 with 0.02 spent did NOT block calls. Fixed in
`bank_parts/40_customers.py`: the fallback now also matches the
deployment id (`VILLAGE_ID`); local-map entries still win over the
snapshot. Regression tests in `test_pilot_bank.py`
(`VillageOutboxTests`).

Drill verdict (all over real HTTP, pilotdemo village -> parent):
1. Real priced call (`muse-ember-1.1`, agent pd1, operator session
   cookie): 200 with `usage.cost` (3.25e-05 USD).
2. Village ledger accrued `__general__`, `__village__/main`,
   `__agent__/pd1`; receipt stored with the OpenRouter cost.
3. One 60s heartbeat later the outbox flushed to the parent:
   idempotency-keyed receipt (`village:pilotdemo:<id>`), applied to the
   `__customer__/pilotdemo` bucket; `GET /api/pilot/customers`
   monthUsed updated (0.019981).
4. Budget set to 0.005 (rounds to 0.01, under spend): next village call
   returned 429 `customerBudgetExhausted` with the parent's name/cap/
   used. The snapshot rides the heartbeat reply; one beat of staleness.
5. Budget restored to 25: the gate released within one beat.

Drill learnings for next time:
- The chat payload needs a real model slug (`MODEL_TIERS.small.slug`),
  not the tier name: `model: "small"` reaches OpenRouter verbatim and
  dies with a 400 ("not a valid model ID") that surfaces as
  `{"error": ""}` (the HTTPError body is already consumed by the
  resilience layer; fixing the empty-string fallback is a small
  follow-up).
- A TestClient call inside the village container accrues in the shared
  DB but its in-memory outbox dies with the process -- only real HTTP
  traffic through the live server exercises the flush.
- Fresh village deploys currently boot with an empty `model_tiers`
  (only vision seeded) and the tier refresh fails with
  "'NoneType' object has no attribute 'get'" -- the UI falls back to
  hiring.js slugs. Investigating the refresh failure is a follow-up.
- Village sessions are DB rows (`sessions` table, 1h default expiry);
  mint with an INSERT into think_tank_pilotdemo.sessions and keep the
  id in /tmp/opencode/village-session.

### Village deploy fix: env file + roster seed (2026-12-24, commit 1f40e802)
The pilotdemo village container had been created WITHOUT its env file
(world/.env.village-pilotdemo carries THINK_TANK_SEED_ROSTER=pd1|Pia
Demo|#7c4dff|Director|small plus the DB/parent vars). Consequences of
the seedless boot, all observed live:
- kv_state stayed empty; get_state_from_db returned None.
- The model-tier refresh loop crashed every cycle on
  _admin_agent_id(None) ("'NoneType' object has no attribute 'get'"),
  so low/mid/high/sublow tiers were never picked (only the vision row
  exists; benchmark scores are absent too -- data sources unset,
  pyarrow missing in the image).
- The village roster (pd1) did not exist; agents idled by accident.

Fixes:
- Recreated the container with --env-file
  /home/ubuntu/think-tank/world/.env.village-pilotdemo (same run/mount
  flags as the runbook recipe).
- The roster seed only fires on the first AUTHENTICATED GET /api/state
  (cold-start path); triggered it with the drill session cookie. pd1
  now exists, the sim ticks, and the tier refresh no longer crashes
  (state non-None). Belt-and-braces guard added in _tier_refresh_logged
  (state = get_state_from_db() or {}) so a seedless village keeps
  refreshing instead of crashing (commit 1f40e802).

Open follow-up: the village's model_tiers table still lacks
low/mid/high/sublow picks (no benchmark scores on file in a fresh
village DB, and the score sources are unset). Chat callers must pass a
real slug (as the drill did) until the tiers populate; the UI falls
back to hiring.js literals.

### Empty upstream errors fixed + village tier baseline (2026-12-24, commit 29091d01)
- The OpenRouter POST path reads an HTTPError's body for breaker/quota
  bookkeeping and re-raises, so /api/chat (and the captcha, task-horizon
  and JEV lanes) could surface {"error": ""} -- the drill hit it with a
  provider 400 whose real text ("small is not a valid model ID") never
  reached the caller. The consuming layer now stashes the decoded body
  on the exception; _http_error_text falls back to the stash, then to
  "upstream <code> error". Regression tests in
  tests/server/test_chat_http_error_text.py.
- Village tier picks: the operator's standing per-band lock
  (MODEL_TIER_OVERRIDE_*, .env:393-402, z-ai/glm-5.3-flash@straitly, no
  expiry) governs low/mid/high/coding/vision in the village too -- the
  village reads the same repo .env. Verified live: a pinned-lane call
  through the village returns 200 with usage.cost. The village's
  model_tiers table was seeded with the parent's current verified picks
  as the "previous pick" baseline (the refresh keeps them while no
  benchmark scores exist); the board now shows real rows. Remaining
  gap, only relevant when the lock lifts: the village's score ingest
  has no data sources set and the image lacks pyarrow, so a fresh
  village DB cannot re-pick on its own yet.

### Village score self-serve closed (2026-12-24)
The last gap from the deploy fix is closed:
- Seeded the village's data_sources registry with the parent's seven
  operator-registered leaderboard URLs (aa, mmmu + mmmu_pro_eval,
  frontiercode2, kingbench4, livecodebench, terminalbench41). One
  ingest pass landed 1,395 benchmark rows (intelligence_index 448,
  coding_index 258, MMMU 253 via the AA MMMU-Pro fallback, livecodebench,
  terminal_bench_4_1, kingbench4) -- every band's benchmark chain now
  has scores on file in a fresh village DB.
- pyarrow 27.0.0 installed into the image (throwaway container +
  docker commit, CMD preserved) and pinned in requirements.txt. The
  HF Open LLM fallback now imports; it stays dormant until the operator
  registers hf_contents_parquet_url (unset on the parent too -- an
  operator decision, not a code gap).
- Proof the loop is closed: within minutes of the scores landing, the
  village's own price watch re-picked bands from the new scores
  (free-pool verify probes in the logs), and a manual full re-pick
  confirmed all six bands resolve score-grounded picks (sublow even
  improved to a cheaper qualifier). The seeded baseline rows were
  replaced by the village's own picks -- the tier table is now the
  village's, not a copy of the parent's.
- Note: the operator's standing per-band lock still governs resolution
  (z-ai/glm-5.3-flash@straitly); the table picks are the failover when
  a pinned model's circuit opens.

### Per-band tier lock lifted (2026-12-24, operator decision)
The operator lifted the standing MODEL_TIER_OVERRIDE_* pins (repo .env,
lines ~393-402, now commented with a restore note; backup at
/tmp/opencode/.env.bak-tier-overrides): they existed to keep the tank
running cheaply while the tier machinery settled. Both processes re-read
.env per call (_load_env has no cache), so the lift needed no restart.

Resolution after the lift (verified live, both resolve their own table
picks and serve real calls):
- parent: low=hy4-flash $0.351/M (explabs), mid/high=gemini-4-carbon
  $9.6/M, coding=claude-haiku-5-5 $0.36/M, sublow=ling-3.0-flash
  $0.084/M, vision=qwen/qwen3.5-flash $0.19/M.
- village (score-grounded, cheaper): low=google/gemini-4-hydrogen
  $0.266/M, mid=openai/gpt-6.2-astra $1.86/M, high=claude-opus-4.6
  $5.48/M, coding=gpt-6.2-sol $0.46/M, sublow=mistral-5-nano $0.025/M,
  vision=kimi-k3.1-pro $0.17/M.
Both drill calls returned usage.cost 0.0 (provider-side free pricing),
so no accrual moved; the lanes and resolution were the items under test.
Re-pin by uncommenting the .env block (no restart needed).

### 80k redesign S1: provisioning control plane (2026-12-24, commits 3cdfa4b1..020b09be)
Operator direction: proceed with the redesign. Program note at
library/assessment/80k-redesign-2026-12-24/ reframes the four
bottlenecks: the spun-out village already IS shard-local scheduling +
per-shard ledgers at rest, so the path is completing and automating
that architecture -- tenants as village processes, the parent as a
control plane.

S1 shipped and live-drilled: `POST /api/ops/villages/provision`
(operator session; confirmation-gated under
REQUIRE_CONFIRMATION_FOR_EXECUTION) does, in one call: village DB
(role + database + full schema), env file (0600, always written -- the
container boots with --env-file), container launch through the parent's
docker socket, registry row, optional pilot customer with budget,
liveness wait, and the cold-start roster seed (a provisioned village
whose UI is never opened stays seedless; the parent mints a short-lived
session in the village DB and opens /api/state once). Every step
reports its outcome; refusals are 409 on pre-existing artifacts; a
failure after container creation removes that container again.

Live drill findings the endpoint absorbed (all fixed in the same series):
- docker inspect's absence message is "No such container".
- The parent carries its DSN/parent-URL/token in the repo .env, not in
  os.environ; _config applies the env-then-.env precedence.
- psycopg2's autocommit is a connection attribute, not a connect kwarg.
- Parts are exec'd without their own __file__ (it is serve.py's), so
  one dirname is world/, two is the repo root.
- The parent binds its public interface only and has no PARENT_URL
  config: the request's Host header (then SELF_BASE_URL) is the
  advertised origin -- a village pointed at 127.0.0.1 was
  connection-refused on every heartbeat.

Acceptance verdict: village `drillv` went from nothing to alive in one
API call (DB + schema, env file, container on port 8939, registry
api_base http://100.88.51.79:8939, customer "Drill Tenant LLC" $10/mo,
heartbeat alive, roster dv1 seeded via the parent-minted session). A
second provision call for the same id 409s. drillv stays registered as
the S1 demo tenant; S2 (deprovision) will retire it.

### 80k redesign S2: deprovision drilled (2026-12-24, commit 822e2433)
`POST /api/ops/villages/{id}/deprovision` retires a tenant: container
removed, registry row disabled (retained for audit), database + role
dropped ONLY on explicit dropDatabase=true (live backends terminated
first; ledger history is never dropped implicitly). Confirmation-gated
like every /api/ops mutation. Live drill on drillv completed the full
tenant lifecycle in one day: provision (S1) -> alive -> deprovision
(S2) -> gone. The drillv env file was removed with the tenant; the
registry row stays as the audit trail. Fleet is back to pilotdemo.
Next slice: S3, the fleet surface (per-tenant liveness/spend/budget in
one view, alerts routed per tenant).

### 80k redesign S3 slice 1: fleet view (2026-12-24, commits 0c6a4101, 70f01d31)
`GET /api/ops/fleet` (operator session, read-only): every tenant
village with liveness, kill-switch state, container + env-file
presence, the owning customer's budget position, and a derived health
field (disabled / stale-heartbeat / over-budget / no-container / ok).
Provisioned villages now store their DSN on the registry row
(db_url), which is how the fleet tells provisioned from
container-managed (env file, no db_url -- the pilotdemo shape) from
registry-only legacy sim villages (no docker probe, reports None
rather than a false negative).

First live read flagged real drift: **north has been heartbeat-stale
since 2026-11-15 and is still enabled** -- a kill-switch or full
deprovision decision for the operator. drillv remains registered and
disabled as the audit trail of the S1/S2 lifecycle drill. Remaining
S3 work: per-tenant alert routing (Slack per failure class) instead of
one thread.

### 80k redesign S3 slice 2: fleet alert routing (2026-12-24, commit 4b78bae3)
A parent-side loop (every 300s; FLEET_ALERT_INTERVAL_S floor 60)
computes the same per-tenant health the fleet view shows (shared
helper in 203) and pushes a tenant-tagged alert on transitions:
- ok -> stale-heartbeat (warning) / over-budget (critical) /
  no-container (warning): pushed to the tenant's channels AND written
  to health_alerts with category `village:<id>`.
- bad -> ok: an info row in health_alerts only (dashboard); no push.
- disabled transitions: never alerted (the operator made that change).
Routing per tenant: `FLEET_ALERT_ROUTE_<VID>` in the repo .env, a
comma list of `telegram,email` or `off` (default both). Telegram/email
pushes reuse the health loop's channels; unconfigured channels are
no-ops. First observation after a restart baselines silently (no
recovery spam); a failed sweep retries next tick. Village processes
never run the loop. Config for the current fleet: pilotdemo and north
default (both channels); add `FLEET_ALERT_ROUTE_DRILLV=off` to silence
the retired drill tenant.

### Fleet decisions executed (2026-12-24, operator direction)
- **north retired** via the S2 deprovision API (dropDatabase=true):
  container was already gone from this host, the registry row is
  disabled and retained for audit, the old-host DSN made the DROP a
  no-op (think_tank_north never existed on tank-pg), and no env file
  existed (it predates that convention). The stale enabled tenant the
  fleet view flagged is now explicitly disabled.
- **drillv audit row purged** (operator authorized): registry row and
  its pilotCustomers record removed by direct surgery (deprovision
  retains rows by design; a purge flag on a destructive endpoint would
  invite casual history deletion, so this stays a deliberate manual
  step). The append-only ledger bucket `__customer__/drillv`
  ($0.000069 of drill spend) is retained -- ledger history is never
  rewritten. The S1/S2 lifecycle drill's full story lives in the
  runbook entries above.
Fleet now: pilotdemo (container-managed, ok) + north (disabled audit
row). Next slices: S4 second host, S5 receipts partitioning.

### 80k redesign S4 slice 1 + S5 shipped (2026-12-24, commits 0802ce3b, 214e5ec4, ff709234)
- **S5, receipts partitioning**: `usage_receipts` is now RANGE-partitioned
  by month (110,731 rows migrated live; old flat table kept as
  `usage_receipts_old_flat` -- droppable by hand once you're satisfied:
  `DROP TABLE usage_receipts_old_flat;`). Midnight maintenance creates
  the current+next month's partitions; retention is opt-in via
  `THINK_TANK_RECEIPTS_RETENTION_MONTHS` (default keep-everything; a
  month drops only when it holds zero unapplied/unpriced receipts, so
  the replay can never lose an unresolved receipt). Write path verified
  live: a village chat receipt landed in `usage_receipts_p_202612`.
- **S4 slice 1, placement registry**: provisioning accepts `host`;
  `FLEET_HOSTS` in the repo .env maps remote hosts
  ({docker: 'ssh://host'|'tcp://host:port', repoRoot, dbHost, dbPort,
  publicHost}). 'local' is byte-identical to the current flow. A remote
  village's DSN points at the entry's dbHost and it advertises that
  host's own address. The cross-host launch needs an actual second host
  to drill; add its FLEET_HOSTS entry when it exists.
- **Provisioning seed fix**: the roster seed now fires whenever a wait
  was requested (not only when the heartbeat beat the timer) -- the
  s4probe probe came up seedless when its first heartbeat landed one
  second after the 120s wait expired.
- **Probe tenant s4probe** retired via the S2 API (dropDatabase=true,
  env file removed); its registry row stays disabled for audit.

### Truncated card URLs fixed + credits pivot + starve recovery (2026-12-24, commits a7187925, f0df0464, 3b2acc24, f860c7aa)
- **Why the card alert's URL was cut**: the workflow card minter built
  multi-step titles as `{step label}: {goal[:90]}`, which sliced
  `[https://github.com/AustT` mid-URL on the auto-closed CI card, and
  the card carried no goal field -- the assignee had no clickable run
  URL at all. Titles now cut BEFORE a URL and keep it whole
  (`_url_safe_goal_slice` in 135_workflow_templates.py), and every
  minted card stores the full goal.
- **Credits pivot** (operator directive: "should it not have retried
  with a paid model when the free failed -- straitly has budget"):
  when the free-pool degrade finds no healthy route AND the call's own
  provider is credits-dry, the dial now pivots to Straitly when its
  budget is live (`_credits_pivot_when_free_gone` in
  130_run_browser_act_sync.py, both raise sites) instead of parking
  the call. Live-verified: `[credits-pivot] free pool down and explabs
  dry -> straitly:z-ai/glm-4.5-air` served a call that previously
  failed. Straitly pausing itself changes nothing.
- **Reasoning-starve recovery escalation**: z-ai/glm-4.5-air starved
  the chat lane's 150-token default (all reasoning, empty content) and
  defeated the disabled/64-cap retries. The recovery's final attempt
  now re-POSTs with reasoning disabled and a 4x token budget (cap
  4096), so starved replies return real text.
- Note: /api/chat's token cap key is `max_tokens` (default 150,
  CHAT_MAX_TOKENS_CAP ceiling) -- `maxTokens` is ignored.

### Sublow tier moved onto funded providers (2026-12-24, commit e2095eda)
- **Refined funding directive (operator)**: straitly is the only funded
  provider for the tier pin (coding/high/mid/low/vision all ride it), but
  the pin does NOT bind sublow: sublow's candidate universe is
  openrouter + straitly (cheap listings under its $0.09 ceiling), never
  explabs (unfunded, no balance endpoint). Free models stay the free
  pool's call-time business; the tier row wants a funded paid listing.
- **What was wrong**: sublow still dialed ling-3.0-flash @ explabs
  ($0.084, unfunded). Two picker bugs: (1) the sublow universe was built
  from RAW catalog rows (price_per_m, no 'price'), so the funding
  fallback sorted claude-opus-5-5 as 'free' (missing key -> 0) and then
  crashed the write path (KeyError 'price') -- the row never changed and
  the run completed without a sublow pick; (2) the empty-candidate guard
  checked the price bucket, but sublow has no bucket of its own by
  design, so the band silently skipped before its wide-pool floor path
  could run. Also the JEV router lane (straitly:jev-router) rode in on
  its provider name -- excluded now; that lane has its own failover.
- **What it is now**: sublow = gemma-3-4b @ straitly $0.072/M
  (cheapest verified listing under the ceiling after no scored
  openrouter/straitly candidate holds the intelligence_index >= 20 bar).
  All six tiers now sit on funded providers.
- `tools/run_tier_refresh.py "<reason>"` runs one logged tier re-pick in
  a fresh process (execs the serve_parts exactly like serve.py).
- **Village scan event-driven (2026-12-24)**: the scan's base cadence moved
  from hourly to daily; CRITICAL machinery/systemic events wake it early
  (`_scan_wake_due`, debounce 15 min: model_circuit_broken, credits_pause,
  specialist_task_escalated, coaching_loop_escalated -- the same events the
  operator's Telegram and the VP's Slack channels carry; verified against
  the live action_log, the old signal list's task_failed/admin_park_task
  never fire). Hot surface still sprints to 30 min; quiet stretch caps at
  2x base (48h) instead of a fixed 4h. An open scan card now HOLDS
  lastRunAtMs (queue_work's twin dedup used to advance the stamp anyway,
  which would strand mid-scan events for a day at the new base). The VP's
  Slack channel also receives each critical machinery event directly
  (`_slack_vp_machinery_push`, batched per 120s sweep, restart-safe
  cursor in the bridge book). A >26h silent gap pings the operator
  (failure-class Telegram, at most daily re-alerts). The live item's
  cadence/title/instructions migrate once (`_villageScanDailyMigrated`
  marker; operator edits after that are kept). /api/ops/failures default
  window 12h -> 24h (scan prompt freshness rules retuned to 24h).
- **Cross-village work manifest (commit `c6ab8ce1`, 2026-12-24)**: every
  village's heartbeat carries a bounded active-work manifest (agent, task,
  title, status, started-at; 25 rows max, unassigned cards skipped) and the
  parent stores it as a per-village snapshot (`villages_work`, replaced
  wholesale every beat). `GET /api/ops/fleet/work` (operator session) reads
  the whole fleet's who-is-on-what in one query with heartbeat age and a
  staleness flag. Operator-facing only: a buyer's village view stays inside
  their village. Southwest-style: units report on a fixed beat to one
  system of record; queries fan out from that one place.
- **Estate red-team suite + long-horizon pilot (2026-12-24)**: the
  adversarial suite `world/tests/server/test_estate_redteam.py` probes
  the customer-estate gates as a bad actor (credential name-guessing,
  capability-handle laundering, board/visit probing, cross-estate
  billing, secret-in-log checks, network containment). A real leak was
  found and fixed in the same pass: `resolve_capability_handle` (060)
  decrypted any credential a handle named, so a handle minted for a
  foreign agent could launder a customer-scoped key; it now re-checks
  the estate and logs `capability_estate_refused`. The long-horizon
  pilot (`tools/longhorizon_pilot.py`, item `sch-longhorizon-pilot`)
  runs a 3-day engagement: sam carries a daily research log at
  `library/longhorizon/pilot-log.md` (day N reads day N-1 and extends
  it; day 3 wraps up). Retire it with `tools/longhorizon_pilot.py
  --remove`. Lesson reinforced: state edits MUST go through the live
  server (HTTP/`_state_begin` in-process); a helper script in its own
  process writes to the DB but the running server's cache neither sees
  nor keeps it.
- **PR merge-window manager (2026-12-25, operator directive)**: the
  operator is no longer a required approver for public-repo PRs. The
  tank's approval chain (theo, chief of staff) reviews each green PR
  (a review card is minted once per PR) and approves via
  `POST /api/ops/pr/{n}/approve`. The merge sweep
  (`396_pr_merge_window.py`, every 10 min) merges approved PRs only
  when CI is green, at least one hour has passed since approval (the
  operator's minimum notice), and the time is OUTSIDE operator work
  hours (`OPERATOR_WORK_HOURS_START`/`_END`, default 08:00-18:00
  server-local). Actions logged: `pr_merge_review_requested`,
  `pr_merge_approved`, `pr_merge_deferred`, `pr_merged`,
  `pr_merge_failed`. Book: `pr_merge_book` in `settings`.
- **JEV decisions outage: freepool breaker latch + auto-failover clobber
  (2026-12-25)**: from ~10:33 to 15:36 the news desk, grading, triage and
  every other JEV decision failed closed ("no decision model available:
  spend gate active and no standby/freepool route"), ~40 items dropped.
  Three stacked causes: (1) the `__jev__` lane hit its monthly cap
  (`JEV_SPEND_CAP_USD`, $0.50; month-to-date $0.5003), which drops every
  plain paid slug from the chain -- by design, resets Jan 1; (2) the
  10:47 model-tiers refresh auto-failover saw the freepool decision slug
  (@freepool:low:numes-deepseek-v4.1-flash) circuit-broken for one window,
  declared it "gone", and rewrote `jev_model` to `gemini-4-carbon`, a paid
  slug the cap was actively dropping -- it now spares a @freepool route
  unless the endpoint's pin is STALE (real disappearance), 020; (3) the
  stuck circuit: `_freepool_ready` called `is_model_circuit_broken`,
  whose HALF_OPEN probe-slot side effect latched probing=True on
  readiness POLLS with no dial ever running to clear it -- every free
  endpoint became permanently unpickable. Fix: read-only
  `peek_model_circuit_broken` for readiness checks (130), real dials
  still spend the probe slot; `/api/free-pool-policy` status entries now
  carry `notReadyBecause` naming the refusing check. Tests:
  `tests/server/test_freepool_circuit_peek.py`. Restart cleared the
  latched state; the next pass judged 8/8 across three freepool
  endpoints. NOTE for the operator: the JEV lane runs freepool-only
  until the Jan 1 ledger reset; the $0.50/month cap is undersized for
  ~25k decisions/day -- raise it in .env if paid JEV should serve.
- **JEV lane cap lowered to $0.10/month (2026-12-25, operator directive)**:
  `JEV_SPEND_CAP_USD` 0.50 -> 0.10 in `.env` (and `.env.template`). The
  December ledger is already at $0.5003, so the lane stays freepool-only
  until the Jan 1 reset either way; from January the decisions lane stops
  paid OpenRouter spend at $0.10/month and serves the rest from the free
  pool. Code behavior unchanged -- the cap is env-only.
- **OpenRouter budget ladder finalized (2026-12-25, operator directive)**:
  the operator's rule for OpenRouter's prepaid account. Above a $5.00
  balance, any tier may use OpenRouter. From $5.00 down to $0.10, only
  sublow and JEV use it: every other band's paid pick pivots to Straitly
  via `OPENROUTER_PIVOT_FLOOR_USD` (explicitly set to 5.00 in `.env`), and
  sublow never spends. Below $0.10 the account stops entirely:
  `OPENROUTER_CREDITS_WATCHDOG_FLOOR_USD` 0.50 -> 0.10 (the pause latch)
  and `OPENROUTER_CREDITS_FREE_FLOOR_USD` 0.05 -> 0.10 (free routes stop
  at the same stop; the laya/colab standby serves JEV). `JEV_SPEND_CAP_USD`
  0.50 -> 0.00 = the decisions lane is UNCAPPED: it spends as much of the
  overall budget as it needs; the binding stops are the provider's live
  balance, the $0.10 account stop, and the $100 disaster caps. Code
  defaults aligned (100 watchdog floor 0.10, 160 free floor 0.10);
  `.env.template` documents the ladder. The Dec JEV ledger is at $0.5003,
  but with the lane uncapped the paid slug (`z-ai/glm-5.3-flash`) leads
  the chain again with the freepool as failover -- verified live.

### Laya/Colab standby orphaned by containerization + JEV chain failover restored (2026-12-26, commits b1071fe2 + d4e157dd)

Two weeks of silent degradation, found while answering "why didn't Laya
serve during the JEV failure":

- The tank moved into a container around Dec 14. The colab CLI stayed on
  the host, so inside the container `COLAB_CLI_AVAILABLE` became False and
  the triple gate in `_colab_standby_enabled` (COLAB_ENABLED AND colab CLI
  AND COLAB_STANDBY_ENABLED) silently returned False: no log line, no
  fallback leg. The 15-min failover loop (`170_colab_standby_reachable`)
  slept in its disabled branch forever. Last `[colab-standby]` host log
  line: Dec 14 04:00 UTC.
- Consequence: during the Dec 25 storm (12:00-15:00 UTC, 100% decision
  failures) and again Dec 26 06:00-12:00 UTC, the chain had NO Laya leg --
  just the paid slug and the freepool. The standby would have served.
- `jev_model` had drifted to a SINGLE slug (`gemini-4-carbon`), which by
  design disarms the paid failover; its only appended legs were Laya
  (dead) and the freepool (same storm). 429s from straitly circuit-broke
  the whole chain repeatedly. Restored the multi-slug chain via the
  settings row: `typesafe/jev-1.14,@cheaperinference:jev-1.14.0,
  gemini-4-carbon` (price-ordered, cheapest measured per-call cost leads;
  gemini-4-carbon is the expensive deep fallback). Verified live: Cheaper
  served 8/8 decisions ok immediately after the switch.
- Fix, all three layers:
  1. CLI: `uv tool upgrade google-colab-cli` (the host venv had drifted to
     Python 3.14 while the shim shebang pointed at the 3.12 venv -- the
     CLI itself was broken on the host too, `ModuleNotFoundError`).
  2. Container: `tank-server-container.sh` now bind-mounts the colab venv
     (`~/.local/share/uv`), the CLI shim (`~/.local/bin/colab`), the
     file keyring (`~/.local/share/python_keyring`, keyrings.alt file
     backend -- no dbus needed), `~/.config/colab-cli`,
     `~/.colab-accounts`, and the standby ssh keypair
     (`~/.ssh/id_ed25519_colab`, freshly generated). Host uid 1001 ==
     the container's tank uid, so ownership needed no changes. The image
     now includes openssh-client (derived `Dockerfile.ssh` build;
     host /usr/bin/ssh is glibc-2.42-linked and cannot be bind-mounted
     into the older-base image). The CLI's self-update check is disabled
     in `~/.config/colab-cli/settings.json` (the uv mount is read-only).
  3. Code: the failover loop's disabled branch logs ONCE per state change
     naming the missing gate leg (d4e157dd), so a silently-disabled
     standby can never hide again.
- End-to-end verified in-container as tank: `colab status` reads the
  keyring token; `colab new -s think-tank-standby` provisions;
  the `_COLAB_STANDBY_BOOT_CODE` exec boots laya-serve (health 200);
  the exact ssh forward command the loop uses tunnels to it (test port
  8942, /health 200, then torn down). The loop will do all of this itself
  on the next `_jev_is_degraded()` poll, or proactively when credits hit
  the free floor.
- Also shipped: the JEV decision chat-fallback now treats a
  stop-with-reasoning-only reply as an answer (b1071fe2), closing the
  last gap from the Dec 25 storm -- the chat paths got this fix a day
  earlier, the decision transport did not.

### Dispatcher stall postmortem: PR-sweep lock leak + heartbeat mask (2026-12-26, commit 1f1ff3f3)

The 2026-12-25 dispatcher stall (3h45m overnight freeze, plus shorter evening gaps) had four
compounding causes, all fixed in commit 1f1ff3f3:

1. **Lock leak (root cause).** `_pr_mint_review_card` (396_pr_merge_window.py) called
   `_state_begin()` and released `_STATE_LOCK` only on its except path. On boot the PR merge
   sweep minted three review cards in one pass; each mint re-entered the RLock on the loop
   thread and none released, so after the sweep the loop held the lock forever. Every writer
   then timed out on the bounded acquire (120s) every ~4 minutes. Fixed: release on every
   path (try/finally), two regression tests.
2. **Heartbeat mask.** Every village worker bind-mounts /tmp and the sim heartbeat has one
   default path, so pilotdemo's healthy tick overwrote the parent's stale heartbeat all night;
   `sim_liveness.py` (think-tank-sim-watchdog.timer) read "fresh" through the whole freeze.
   Fixed in provision (202) + the live pilotdemo container was recreated with
   `THINK_TANK_SIM_HEARTBEAT=/tmp/think-tank-sim-heartbeat-pilotdemo.json`. The systemd
   tank-server-container.sh script already gave villages distinct paths.
3. **Watchdog blind spots.** The in-process sim watchdog skips the tick-staleness check while
   the tank is dormant (idle auto-sleep) — exactly when a silent wedge is most likely. The sim
   loop now stamps consecutive pass failures (`sim._SIM_LOOP_HEALTH`) and the watchdog recycles
   on a streak >= 5 even while dormant, resetting the streak per recycle. A hold of `_STATE_LOCK`
   past 15 minutes now also pages the operator on Telegram (30-min dedupe); previously a 3h45m
   hold produced a single action_log row.
4. **Silent heartbeat EPERM.** After a restart the heartbeat file was left root-owned in sticky
   /tmp while the tank runs as uid 1001, so every `os.replace` failed EPERM and the write path
   swallowed it — the external watchdog went blind twice with no diagnostic. The write failure
   now prints once per process. If you ever see `[sim] heartbeat write failed ... PermissionError`,
   `sudo chown 1001:1001 /tmp/think-tank-sim-heartbeat.json`.

Recovery timeline of the overnight incident for the record: 02:58:23 external restart, 02:59:09
boot sweep mints 3 PR-review cards and leaks the lock, 03:01-06:43 every writer times out
('state lock not acquired within 120s') while news_desk/tier refresh on other threads kept
logging, 06:42:54 next external restart recovers it.

### PG write churn: conditional catalog upserts + throttled MC resync (2026-12-27, commit b4780acb)

The idle tank was churning Postgres at ~100 commits/s with three writer families, measured
2026-12-26 via pg_stat_user_tables + pg_stat_statements:

1. **MC projection resync per save (root cause).** Every coalesced state save (~every 1.5s)
   ran mc_projection.sync(), whose per-row diff did a full seq scan of every mc_* table:
   mc_tasks (15.5k rows) alone read 2.07B tuples/3d across 168k scans; mc_issues 178M,
   mc_inbox 93M, tier_daily_log 37M -- seq_scan counts matched the kv_state save count.
   Fixed in mc_projection.py: the self-connection path (the production caller,
   460_mission_control.py's _mc_save_and_project) is rate-limited to one pass per
   SYNC_MIN_INTERVAL_S (5s); explicit-connection callers are never throttled. Verified
   live: mc_tasks seq scans fell ~240/6min to 32/6min and fall further on quiet minutes.
2. **Catalog rewrites per sweep.** refresh_model_tiers() runs on the 30-min price watch AND
   every cap-crossing/triggered re-pick, so the effective sweep cadence was ~4 min, and both
   upserts rewrote EVERY row unconditionally: model_provider_catalog 2.27M updates for 2171
   rows, model_catalog 2.0M for 1254, plus 600+ score-carryover UPDATEs; autovacuum ran every
   ~3.5 min on each (1248/1287 counts). Fixed in 190_ingest_hf_open_llm_fallback.py: the
   upserts now carry `WHERE <content cols> IS DISTINCT FROM excluded...` so an identical
   sweep writes nothing, plus a presence floor `OR last_seen < now - grace/2` so last_seen
   stays within the one-cycle purge grace (a provider whose /models blips must still get the
   full 6h grace -- a failed fetch empties its slice but the purge still runs, so skipping
   last_seen bumps outright would have nuked the catalog on the first vendor outage). The
   scores carry-over UPDATE got the same `scores IS DISTINCT FROM` guard. Verified live:
   the first post-fix sweep wrote 193/166 rows (genuine changes + midnight ingest), the next
   quiet sweep wrote zero, autovacuum_count stopped climbing.
3. **Left alone (by design).** wake_entry churn (~47 rows/save, dedupe window), kv_state
   coalescing (3s), catalog_price_daily (daily-change semantics, not hot: 22 sweeps/3d),
   tier_daily_log same-day overwrite.

Grace-purge semantics that make (2) safe: the purge only deletes rows NOT IN `keep` with
last_seen < grace; rows in `keep` are never purged regardless of last_seen, so a
content-conditional upsert never loses data. The presence floor exists purely to keep the
NOT-IN rows' grace math honest.

Regression tests: NoOpRewriteSkip in tests/server/test_model_catalog_providers.py (SQLite
AFTER UPDATE trigger counting), test_own_connection_sync_is_rate_limited in
tests/server/test_mc_realtime.py.

### Village slim profile (2026-12-27, commit pending-push b4780acb+1)

Village workers now default to a slim profile (00_header `_village_slim_flag`,
gated in 090_lifespan): the recurring full tier re-pick sweep and the midnight
benchmark-score ingest are SKIPPED — a village keeps the tiers its boot
backfill picked, so its idle cost is only its sim + serve paths. Opt out per
village with `THINK_TANK_VILLAGE_SLIM=0` in that village's env file. The 6h
sweep, 30-min price watch and cap-crossing re-picks were already parent-only;
this commit removes the two heavy loops that villages still ran. Nuance: a
slim village's band picks go stale until its next restart (fail-open fallbacks
cover availability failures). Live pilotdemo picks this up on its next
container restart; no provision change needed (the flag defaults on).
