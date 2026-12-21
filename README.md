# AI Think Tank

AI Think Tank is a running AI organization you delegate to, not a toy and not a chat window. LLM agents hold roles in a durable structure: they pick up work from real cards, refine backlogs, peer-review each other, escalate when unsure, get hired and fired, and leave behind reports, code, and written receipts you can audit. The pixel-art building is one monitoring view. The system is the server.

> **Theo, Control Room:** The building runs whether you watch it or not. Every position and every decision lives on the server. The browser is a window, not the machinery.

> **Nora, Personnel:** I keep the files. I know who was hired, who was let go, and who is still pretending the backlog is under control. Read this before you start the server.

## The four rules everything else serves

1. **State is a database, not a chat.** Tasks, issues, plans, mail, decisions, and memory are rows with provenance. Restart the process mid-run and the tank resumes where it stopped. Agent history can be replayed.
2. **Deterministic code decides what may spend.** Every model call is priced, logged, and gated by the JEV routing rule in `world/core/jev.py`: deterministic code first, calibrated ML second, JEV (a quorum-sampling decision engine) for open-ended judgment, the operator for the irreversible.
3. **The cheap supervision stands in for expensive judgment.** Work is decomposed into cards resolved by fresh-context sub-calls; groom cascades and a route-shadow classifier (which reports disagreement but never decides) keep every model call locally in-distribution. Escalation, not context length, is the only reason a decision leaves the deterministic or calibrated lanes.
4. **The tank audits itself.** Scheduled digests, failure investigations, an epistemic ledger that separates what was asserted from what was established, and price-drift and URL-reputation checks on its own traffic. Idle means quiet: an idle tank spends no model budget.

## Run it

```bash
cd world
python3 serve.py 8936
# open http://127.0.0.1:8936  (default port)
```

On a genuinely fresh checkout with no database yet:

1. Start the server as above.
2. The startup log prints the auto-created admin account **once**:
   ```
   [auth] First run -- admin account created.
   [auth] username: admin
   [auth] password: <generated>  (shown once -- save it)
   ```
3. Log in at `http://127.0.0.1:8936`. The first authenticated state load seeds agent identities into the database.

Secrets live in `.env` at the repo root (git-ignored). Copy `.env.template` and set at least `OPENROUTER_API_KEY`. Values may be single- or double-quoted so `source .env` stays safe; the server's loader strips one matching quote pair. If admin credentials and `SERVER_SECRET` are absent, the server generates them on first boot.

Only `OPENROUTER_API_KEY` is required. Every other key is optional and blank equals unset: leave out what you do not use, and its feature stays off. Storage is SQLite (`think_tank.db`) by default; set `THINK_TANK_DB_URL` (Postgres) and the store routes through `world/db_backend.py` instead.

### Verify and soak

```bash
python3 -m pytest world/tests -q          # 11,900+ collected Python tests
node world/tests/js_coverage.mjs          # JavaScript suite, 90% floor
bash world/tests/run_all.sh               # both, plus the package-boundary check

python3 evals/run_evals.py --dry-run      # prompt-contract evals
TANK_AGENT_KEY=... python3 evals/run_evals.py

python3 scripts/soak_tank.py --duration 21d --kill-every 6h   # restart-and-recovery soak:
# seeds live + archived tasks, SIGKILLs, restarts, one DB-restore test; fails on any lost task
```

Doc map: `CONSTITUTION.md` (the standing rules), `DESIGN.md` (full architecture), `BUSINESS-PROCESSES.md` (per-gate procedures, BP-xx), `OPERATOR-RUNBOOK.md` (knobs, recovery, migration), `SECURITY.md` (read before exposing to a network), `CHANGELOG.md`.

## The work floor

**Cards to artifacts.** A goal enters as a large request, is proposed as a durable plan revision (the player approves, rejects with a reason, or revises; approval binds the exact plan hash and route), then breaks down into cards in a dependency DAG (`dependsOn` join semantics; cycles are pruned at birth, not deadlocked). Agents pick cards up by room and priority, act through executors (`world/content.py`: research crawls, code writing and review, media, distillation, bank reviews, time-boxed spikes), hand work to reviewers through peer gates, and land deliverables in the shared Library with receipts.

**The tick.** `world/sim.py` moves agents, assigns tasks, runs ceremonies, enforces gates, and drives sprint lifecycles in one read-modify-write pass every 6 seconds, plus a durable wake-on-mail queue with coalescing and claim recovery. Scheduled standing work (the VP's Telegram alert digest, the hourly village scan that files cards off that digest) lives in `state['scheduledItems']` with per-item `lastRunAtMs` stamps, so quiet periods still count as scanned.

**Villages.** A village is the top-level identity and memory boundary; every agent belongs to one, each has a regional VP, and villages exchange work only through a durable cross-village mail queue, never through each other's agent state. Wiki pages and taste docs are village-scoped, owned, clocked (slow/fast), and expired by `reviewAfterMs`; expired pages stop counting as trusted context and every shared-memory write lands in a provenance ledger.

**Model tiers and money.** Work starts on the cheap `low` tier; JEV decides which calls earn `mid`/`high`; coding has its own band (never equal to mid: mid peer-reviews coding's output). Each band's best-value model is re-picked from the live catalog by intelligence score and price, with per-provider utilization pacing for free tiers so one throttled key cannot take the pool down. `world/model_providers.json` can pin any band to a custom endpoint (pins skip the refresh and the price watch). Budgets stack: monthly hard cap `SPEND_CAP_USD` (default $50), a high-tier monthly budget, and tighter per-provider caps; every priced call writes a durable usage receipt replayed after an interrupted projection.

**The gate ladder in practice.** Provably read-only shell commands (`182_readonly_shell.py`) are pre-approved and never pay for a classifier round-trip. External URLs get reputation first (RDAP age, URLhaus, VirusTotal, Safe Browsing; trusted plain GETs skip JEV, writes always see it). Money-losing or irreversible paths route to the player. Confident director-chain verdicts are stored as JEV lessons and recalled before re-escalating the same case.

**Shipping discipline.** Agent-initiated code changes never land live: an armed self-edit applies only inside an operator-approved dormancy window with at least 6 hours' notice, wholly outside Eastern-time business hours, unless the server is already down (`tankDown=True`). A missed window fails closed.

## The staff

- The roster lives in `think_tank.db`; no agent names are hardcoded. Seeding happens from `.env` on a cold database.
- Hiring and firing are real processes with approvals, reviews, and records; nothing is fired quietly.
- Agents do not hold standing cookies for operator web accounts: an auth wall produces an `operator_login_request`, the operator signs in once through the session vault, and the run writes the canonical session back.
- Agents never reach into another village's memory. They can, however, file work across villages by mail.
- Room descriptions are editable by directors. Room geometry is not; it is a code-graph invariant.

## Where things live

| Component | What it owns |
|-----------|-------------|
| `world/serve.py` + `world/server/serve_parts/` | FastAPI app: state DB, model calls, tools, auth, spend ledger, sim driver, hierarchy, tier refresh |
| `world/core/jev.py` | JEV decision engine: quorum policy, choice parser, per-kind floors, and the routing rule |
| `world/sim.py` + `world/village/sim_parts/` | Simulation: movement, task lifecycle, ceremonies, peer gates, sprints |
| `world/content.py` + `world/agents/content_parts/` | Per-room executors: research, code, media, distill, spikes, bank teller |
| `world/integrations/bank.py` | The Bank: spend ledger, per-service budget gates, spend cap, forecasts |
| `world/core/epistemics.py` | Epistemic ledger: asserted vs established, evidence lineage, validations, contradictions |
| `world/core/seer.py` + `world/core/issue_engine.py` | Failure investigations; clusters to root causes to deduped fix cards |
| `world/core/confirmations.py` + `world/server/confirmations_api.py` | Durable two-phase confirmations (target + argument binding, exact phrase, expiry) |
| `world/core/redact.py` | Edge secret-scrubbing before any ledger write |
| `world/core/agent_replay.py` | Agent-run replay from typed action_log frames |
| `world/core/model_config.py` | Model-band validation and the operator table |
| `world/index.html` + `world/js/*.js` | Browser renderer. A viewport, never the state machine. |
| `world/tests/` | Python + JavaScript suites, JS coverage harness |

## Repo layout

- `world/`: the implementation. Server, sim, renderer, tests.
- `agents/*`: per-agent identity mirrors (`agent.json`, `AGENTS.md`, `MEMORY.md`) regenerated from the DB, git-ignored, never the source of truth.
- `library/`: the shared project Library; skills tracked, runtime content gitignored and regenerated.
- `sandboxes/`: isolated per-agent development directories.
- `evals/`, `scripts/`, `datasets/`: prompt evals, soak and ops scripts, fixtures.
- `.env` (+ `.env.template`): per-install secrets. Never commit.

## Integration surfaces

Everything external is registered, priced, and gated; nothing is an implicit free-for-all:

- **Search lanes**: local SearXNG (`SEARXNG_URL`), a free fan-out (Hacker News, Wikipedia, GitHub, arXiv), then paid Tavily; only real page fetches accrue.
- **API services**: `world/api_services.json` prices each call (per page, per size bucket, per item), quotes before spend; a 6-hour drift audit compares quoted vs charged and tips the operator rather than auto-editing.
- **Feeds**: websocket and RSS registries (`world/ws_feeds.json`, `world/rss_feeds.json`), with temp windows an agent can grant itself for 1-24h.
- **Webhooks out**: `POST /api/webhooks` with signed deliveries (`X-Tank-Signature`), public-host SSRF checks, one bounded POST, no retries.
- **A2A in**: the tank is one A2A agent at `/.well-known/agent-card.json` and `POST /a2a` for goal submission, read, and cancel of queued goals.
- **Colab jobs**: opt-in runtimes for heavy work (YOLO vision, faster-whisper standby, rare-day IP bootstrapping), each under the same budget and account-affinity gates as everything else.
- **MCP**: GitHub and REA servers from `mcp_servers.json`, operator-local overrides in `mcp_servers.local.json`.

## House rules

- Agent identities live only in `think_tank.db`; the codebase hardcodes no agent names.
- An idle tank spends no model budget.
- The high tier is bounded twice: per-model price ceiling (unset until configured) and monthly spend cap (default $5).
- Villages never reach into each other's state; mail is the boundary.
- Health surfaces at `/api/health`; the personnel record is the roster itself. If either disagrees with this tour, the code wins and this doc gets fixed.

## Security

Read `SECURITY.md` before exposing this server to a network. Never commit `.env`, cookies, API keys, tokens, or real user data. Report vulnerabilities through GitHub's private vulnerability reporting, not a public issue.
