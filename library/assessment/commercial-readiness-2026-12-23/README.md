# Commercial Readiness Assessment, 2026-12-23

Read-only assessment of whether the think-tank can support a bounded commercial
pilot. Written per the operator's directive received over Telegram on 2026-12-23.
No code, config, database, identity, container, or governance changes were made
for this assessment. The only writes are files in this directory.

Long-term vision on file: 80,000 agents serving 100,000 customers at ~70% gross
margin. This report evaluates the gap between today's system and that vision,
and answers the specific question: can a bounded commercial pilot begin now?

---

## 1. Executive Assessment

**Verdict: Ready with specific prerequisites. The tank can start a small,
closely watched commercial pilot in one or two service lanes within 2 to 4
weeks. It cannot start a customer-data SaaS or any scale work today, and the
80,000-agent vision requires architectural rework that is behind, not adjacent
to, the pilot.**

The honest one-paragraph version:

The tank is a working agent settlement, not a vaporware demo. It has a real
tracked economy ($223.36 across 109,878 metered receipts), a real task ledger
(14,646 archived tasks from 95 live agents), a real quality pipeline (flake8,
mypy, bandit, pytest, peer review), a real research desk (10,209 archived
sources, 1,224 findings), real isolation (network-disabled Docker sandboxes,
per-village databases, egress proxies), and six months of live operations with
a human operator held in the loop by design. What it does not have: any
inbound revenue path, a deploy step, a licensing gate on research outputs,
key revocation or agent quarantine, and any architecture that survives past a
hardware ceiling of roughly 100 agents. Every one of those gaps is known,
named, and none is load-bearing for a bounded pilot. Three of them must close
before the first external deliverable ships.

Three claims anchor this verdict, each with evidence:

1. The system completes real work end to end. Proof: 14,646 archived tasks,
   completion gated on evidence (`world/village/sim_parts/050_inject_wiki_context.py:1415`),
   staged with digests (`world/agents/staged_work.py:33`).
2. The system knows what it spent. Proof: per-provider, per-month, per-day
   metering in `kv_spend` (single JSON row, `world/integrations/bank_parts/00_header.py:4`)
   plus 109,878 rows in `usage_receipts` with idempotency keys. What it cannot
   do is bill anyone, because there is no income side at all.
3. The system is safe by default. Proof: network-disabled sandboxes
   (`world/village/sim_parts/380_captcha_solve.py:941`), fail-closed execution
   classification, constitution-level spending prohibition
   (`world/core/constitution.py:15`), secret redaction. The residual risk is
   revocation and tenancy hygiene, not capability control.

---

## 2. Method and Evidence Tiers

Four parallel investigations were run over the live artifact tree (dev
lifecycle, research stack, bank/economics, villages/security), followed by
direct verification of headline numbers against the live Postgres. Claims in
this report carry one of three tiers:

- **L** = live-operational: observed running in production during this
  assessment window (2026-12-22 to 2026-12-23).
- **T** = tested: has passing test coverage and known behavior, not currently
  exercised in production.
- **C** = code-only: implemented, called on some path, unproven at scale or
  dormant.

Tier is stated per claim. Where static analysis and live data disagreed, the
live data won and the disagreement is noted in Section 9.

---

## 3. Capability Matrix

| Capability | Tier | Evidence | Commercial readiness |
|---|---|---|---|
| Task intake, routing, completion ledger | L | `task_archive`=14,646 rows; terminal tasks auto-close issues (`100__pending_work_requests.py`, `sim.resolve_issue_for_task`); operator cancel path covered (`397_task_card_admin.py`) | Ready |
| Quality pipeline | L | flake8, mypy, bandit, pytest enforced at `world/agents/content_parts/20_body_03.py:107`; peer review gates in `070__fire_decision.py` | Ready for internal; no customer-facing release step exists |
| Sandboxed execution | L | Network-disabled, resource-capped Docker (`380_captcha_solve.py:941`, `120_browser_block_payload.py:786`); egress proxy allowlists (L, in service) | Ready; the strongest safety asset |
| Research and provenance | L | News desk loop 900s (`426_news_desk.py:223`); URL trust bands (`168_url_trust.py`); evidence ledger with source identity (`world/core/evidence.py:261`); library/archive=10,209 files, findings=1,224 | Ready for output; no licensing/copyright gate exists |
| Economy and metering | L | `usage_receipts`=109,878 rows, $223.36 lifetime; per-month/per-day buckets in `kv_spend`; task budget tiers default $0.25 (`020_work_request_room_thin.py:421-439`) | Metering yes, billing no; no inbound ledger |
| Multi-village operation | T/C | Registry exists but north heartbeat stale since 2026-11-15; 1 visit recorded ever; provisioning via `tools/village_new.py` is operator-run | Works today for 2 live villages; not self-service |
| Review/repair loop | L | Repair machinery live; completion refused without evidence; 6 months of operator CRs and board sweeps (1,229 cards closed in the 2026-12-23 sweep alone) | Ready |
| Deploy/release | none | `staged_work.py` stops at staging; no release engineering or customer packaging step anywhere in the tree | Blocking gap |
| Quarantine/revocation | none | No key revocation, no agent quarantine path; one shared agent token per village | Blocking gap for untrusted customers |
| Multi-tenancy | none | One registry token; single `kv_spend` JSON row; no per-customer cost attribution | Blocking gap |
| Scale beyond ~100 agents | none | O(N) 6s tick, single state lock in `118_village_shards.py`; ~24 concurrent runs on 32GB host; launchd provisioning | Not remotely close to 80,000 by design |

---

## 4. Commercial Opportunity Ranking

Ten candidate commercializations, ranked by (machinery exists today, safe lane,
provable value, gap to first dollar). Score is fit, not total size.

| # | Opportunity | Fit | Why |
|---|---|---|---|
| 1 | **Research digest subscriptions** (provenance-backed news/ affairs digests on a schedule) | A | The desk already runs live with trust bands and an evidence ledger. Deliverable is text with citations. Gap: licensing gate, packaging, billing facade. |
| 2 | **Code-quality remediation service** (lint/test/repair batches on customer repos, returned as PRs) | A | The strongest machinery in the tree is exactly this: quality pipeline, sandbox, review gates, repair loop. No deploy step needed because deliverable is a PR against the customer's repo. |
| 3 | **Sandboxed web data extraction** (datasets with provenance from public pages) | B+ | The sandbox + extraction lanes run in production. The captcha-bypass lane (`380`) exists but should NOT be commercialized; sell clean scraping, not bypass. |
| 4 | Self-hosted village deployments plus consulting | B | `village_new.py` works but provisioning is operator-only (launchd plists, manual registry). Gap: one-command onboarding. |
| 5 | Agent framework licensing to other teams | B- | Real platform, but quarantine/revocation gaps make untrusted code and tenants unsafe to host for others. |
| 6 | CI automation subscription | B- | Overlaps #2; separated only by repo-access story. Needs billing as much as #2. |
| 7 | Content QA service | C+ | Pipeline exists but the content lanes have less live production depth than research or dev. |
| 8 | Managed multi-tenant platform (SaaS) | D | Blocked by G4/G5 below. Not a pilot candidate. |
| 9 | Customer-data processing SaaS | D | Same tenancy blockers, plus the confirmed thin-ness of confirmations wiring. Do not touch. |
| 10 | 80k-scale agent cloud | F today | Architectural limits below. This is the long-term vision, not the pilot. |

**The three selected for the pilot: #1 research digests, #2 code-quality
remediation, #3 sandboxed data extraction.** All three share the same missing
pieces (billing facade, packaging, licensing gate) which means one wave of
prerequisite work unblocks all three. They also share one economic property the
operator has already proven: unit cost is measured, small, and cap-able
(default task budget $0.25, tiers above it).

---

## 5. Critical Gaps

Ordered by the damage they do to a pilot.

- **G1. No inbound revenue path.** The bank records only outflow. `kv_spend`
  is a single JSON row; there is no income schema, no invoice, no receipt a
  customer could match. A pilot needs a per-customer ledger, even a flat one.
- **G2. No packaging/deploy step.** `world/agents/staged_work.py` stages with
  digests and then the pipeline stops. A digest service needs a zipped,
  hashed, delivered artifact; a remediation service needs a pushed PR. Neither
  exists.
- **G3. No licensing/copyright gate on research outputs.** The evidence ledger
  tracks provenance but nothing checks whether a summarized or quoted fact is
  licensable for resale. For a subscription digest this is a legal exposure,
  not a code chore.
- **G4. No key revocation, no agent quarantine.** One shared token per
  village; if a pilot customer or a bad agent turn goes wrong, the only
  control is operator force-stop. Acceptable for 2-3 trusted pilot customers
  after written agreements; unacceptable for anything self-serve.
- **G5. No per-customer tenancy in accounting.** Cost attribution is by
  provider and day, not by customer. The pilot needs cost-per-customer
  columns or a fresh registry entry per customer; it gets neither today.
- **G6. Operator-only provisioning.** New villages require launchd plists by
  hand (`village_plist.py`) and registry edits by the human. Fine for week 1
  of a pilot; it caps growth past a handful of customers.
- **G7. Scale ceilings.** `118_village_shards.py` runs an O(N) 6-second tick
  under one state lock; one `kv_spend` row is a global write point; ~24
  concurrent sandbox runs on the 32GB host. None of these bind below ~100
  agents. All of them bind orders of magnitude before 80,000.
- **G8. Confirmations and injection.** The confirmations payload is thin, and
  prompt injection into research sources is flagged rather than blocked. The
  trust-band machinery mitigates; it does not eliminate.

---

## 6. Proposed 90-Day Pilot

**Lane:** #1 research digests first (lowest risk, live machinery), #2 as
phase two once packaging exists. Two to three pilot customers, known to the
operator personally, under written one-page agreements.

**Spend cap: $500/month hard cap, enforced by a new per-customer budget row,
not by discipline.** Current burn is $223/month over 95 internal agents; two
pilot customers at digest cadence cost a few dollars each per month until
customer count grows.

- **Weeks 1-2 (prerequisite wave, all code):**
  1. Per-customer ledger: extend `kv_spend` usage with a
     `customer/<id>/` section, or a small `pilot_customers` table with
     budget, spend, deliverable log. (G1, G5)
  2. Packaging step: a `deliver()` that zips a digest bundle, hashes it, and
     drops it in a customer staging directory for operator hand-off. Do not
     build email sending or payment rails in a read-safe pilot. (G2)
  3. Licensing gate: trust-band filtering already excludes low-trust
     domains; add a resale checklist (quote length, attribution, license
     field) enforced at digest assembly. (G3)
  4. Provisioning: one `village_new.py` run per customer with its own token
     and its own budget row. (G6 for pilot scale)
- **Weeks 3-6:** run 2 customers on weekly digest cadence. Operator
  review every digest before it leaves. Track: acceptance with or without
  edits, edit distance, unit cost per digest, failure events.
- **Weeks 7-12:** widen to a third customer, start #2 remediation with one
  customer repo, harden G4 minimal set (per-village token already exists; add
  a kill switch documented in the runbook), decide go/no-go.

**Exit criteria:** at least 2 of 3 customers accept digests with fewer than 5
edits per issue across 4 consecutive issues; unit cost per digest under $2;
zero safety events requiring restart; explicit customer statement they would
pay list price. Any exit criterion failing for 6 consecutive weeks stops the
pilot.

**What the pilot must not do:** touch customer source data (#9), attempt any
self-serve account creation, enable agent purchases (constitution
prohibition stays), or raise the MPP ceiling. The dormant MPP machinery
(`105_mpp_payments.py`, $0.05/$1.00 bounds) stays dormant.

---

## 7. Scalability Assessment

**Today (verified):** 95 agents, 2 live villages, 14,646 archived tasks,
109,878 metered receipts. All on one 32GB host with one Postgres.

**Path to ~100-300 agents (weeks, not years):** per-customer registry rows,
per-customer budget enforcement (G1/G5 wave), provisioning automation, and a
second host. The sharding code (`118_village_shards.py`) already assumes a
parent/child registry; the blocker is operational automation (G6) and the
single-row spend ledger, both fixable without redesign.

**Path to 80,000 agents (redesign):** the current design has four global
bottlenecks that no amount of tuning removes: one O(N) tick under one lock,
one `kv_spend` JSON row as a global write point, operator-run launchd
provisioning, and a human-in-the-loop review board that already needs
thousands of cards closed by hand during peak weeks (1,229 closed in the last
sweep alone). An 80k system needs: shard-local scheduling, per-shard spend
ledgers at rest, container orchestration with API-driven provisioning, and a
monitoring architecture that does not route every failure through one chat
thread. This is a multi-year engineering program, and it is correctly
sequenced after, not before, proving that one customer will pay.

**The honest scaling near-term limit: the operator.** Every escalation,
payment, and provisioning step currently requires the human. The pilot is
designed to run at a size where that is a feature.

---

## 8. Prioritized Roadmap

- **P0, pilot-blocking (weeks 1-2):**
  1. Per-customer ledger and budget enforcement (G1, G5)
  2. Deliverable packaging with hash and hand-off (G2)
  3. Licensing/quote checklist at digest assembly (G3)
  4. Written pilot agreement template (operator ask, not code)
- **P1, pilot-hardening (weeks 3-6):**
  5. One-command village provisioning end to end (G6)
  6. Kill-switch runbook per village (partial G4)
  7. Failure-surface monitoring already exists (L: `/pulse` panel,
     `/api/ops/failures`); wire per-customer failure routing to the
     operator's Slack thread
- **P2, post-pilot (weeks 7-12 and beyond):**
  8. Key revocation and agent quarantine (G4 complete)
  9. Second host and registry simplification
  10. Remediation-service packaging (push PRs from a customer-owned branch)
- **Deferred with cause:** deployment of agent-produced releases (no lane
  needs it in the pilot), customer-data processing (blocked), 80k
  architecture (behind, not ahead of, pilot proof).

---

## 9. Evidence and Limitations

**Verified live during this assessment:**

- `roster_agent` = 95 (Postgres)
- `task_archive` = 14,646
- `villages_visits` = 1 (machinery exists, used once: provenance for external
  visits, not engagement)
- `usage_receipts` = 109,878 rows, lifetime `sum(cost_usd)` = $223.36
- `kv_spend` = one JSON row (id=1): `__provider__/straitly` $96.47 over
  44,427 calls; `spike` lane $128.44 over 27,867 calls; monthly cap baseline
  $28.58 set 2026-12; per-day buckets present for both lanes
- `library/archive` = 10,209 files; `library/findings` = 1,224 files
- Open board cards = 4 (three named keeper tasks plus one live task card
  reopened after the 1,229-card sweep the same day)
- North village heartbeat stale since 2026-11-15 in `villages_registry`

**Static evidence (file:line, from four parallel code investigations):**
sandboxing (`380_captcha_solve.py:941`, `120_browser_block_payload.py:786`,
`360_curl.py:811`), staging (`world/agents/staged_work.py:33`), quality
pipeline (`world/agents/content_parts/20_body_03.py:107`), review gates
(`070__fire_decision.py`), completion gate
(`050_inject_wiki_context.py:1415`), news desk (`426_news_desk.py:223`), URL
trust (`168_url_trust.py`), evidence ledger (`world/core/evidence.py:261`),
bank (`world/integrations/bank_parts/00_header.py:4`,
`105_mpp_payments.py`), constitution (`world/core/constitution.py:15`),
budgets (`020_work_request_room_thin.py:421-439`), provisioning
(`tools/village_new.py`, `village_plist.py`), sharding
(`118_village_shards.py`).

**Limitations, stated plainly:**

- The four code investigations were static reads of the artifact tree, not
  runtime profiles. Concurrency claims (the ~24-run host ceiling) come from
  observed configuration, not a load test, and this assessment did not run
  one.
- Cost figures are from the live metering tables and are believed accurate to
  the meter; the meter itself has never been audited against provider
  invoices.
- This is a single-point-in-time assessment (2026-12-23). The hardening,
  roundtable, and observability work shipped the same day (commits `9e456fe8`,
  `ec9a1256`, `17342c0b`, `56aa0d63`) is included; anything landed after is
  not.
- Intent ranking (Section 4) is analyst judgment over the capability matrix,
  not a market study. Two of the top three lanes have zero customer
  conversations behind them.

---

## 10. Direct Answer: Can It Begin?

**Yes, with three specific prerequisites.**

The tank can begin a bounded commercial pilot, in research digests, once it
has: a per-customer ledger with a hard budget (about a day of work), a
packaging step for deliverables (about a day), and a licensing checklist at
output assembly (half a day). That is roughly one engineering week to first
external deliverable. Two or three known customers, weekly cadence, $500 per
month hard cap, operator in the loop on every delivery.

No, it cannot begin, today, as anything self-serve, anything customer-data
adjacent, or anything scaling past one host. The quarantine, revocation, and
tenancy work (G4, G5) is the gate for that, and it stays behind the pilot on
purpose.

And the 80,000-agent vision is not blocked by money or will. It is blocked by
four global bottlenecks in the architecture that only matter once single-digit
thousands of agents are real. The pilot, run to its exit criteria, is the
cheapest possible way to buy the information about whether they will ever
matter.
