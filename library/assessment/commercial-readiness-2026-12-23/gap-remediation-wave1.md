# Gap remediation wave 1 -- what shipped, what is deferred (2026-12-23)

Follow-up to `README.md` (the readiness assessment). This file records,
per gap, what was implemented the same day, with the honest remainder.

## G1 inbound revenue -- IMPLEMENTED (operator-entered)

* `world/integrations/bank_parts/40_customers.py`: `_record_customer_revenue`,
  `_customer_revenue_total`, `_list_customer_revenue` -- inbound money books
  into its own `pilot_customer_revenue` table (same accounting isolation as
  `usage_receipts`; never the state blob).
* `POST /api/pilot/customers/{id}/revenue` (serve part 492): operator books
  an invoice/payment with amount/kind/note. No payment rails, by pilot
  design (constitution.py:15 stays).

## G5 per-customer cost attribution -- IMPLEMENTED

* Spend rides the bank's own dimension machinery: a priced call whose
  village belongs to a pilot customer also lands in a
  `__customer__/<id>` rollup (`_apply_spend_buckets`, byDay series), added
  to `_ROLLUP_BUCKET_PREFIXES` so it never double-counts shared caps.
  Receipt replay resolves the dimension too (`20_receipts.py`).
* Enforcement: `_customer_spend_status` + `_customer_budget_gate` (492)
  wired at every model chokepoint next to the director gate: /api/chat
  (310), sublow + jev lanes (380), village art (055). A customer over
  budget pauses THEIR village only.
* Registry/config in `state['pilotCustomers']`
  (id/name/villageId/budgetMonthUsd/status/libraryNs), TTL-cached for the
  accrual hot path. Endpoints: GET/POST /api/pilot/customers,
  /{id}/status, /{id}/revenue.
* Note: revenue vs budget reconciliation (margin view) is a read-side
  join already visible in GET /api/pilot/customers (revenueTotal +
  monthUsed); a dedicated margin report is not built.

## G2 packaging -- IMPLEMENTED (library lane)

* Every client write through `/api/library/file` into a customer's
  namespace is hashed (sha256) into `pilot_customer_deliverables`
  (`_pilot_record_delivery`, 492 + 290 hook). That row is the audit
  anchor: what the customer received, byte-exact.
* NOT built: a zip/bundle step or a customer-facing download portal. The
  code-work lane delivers via PR on the customer repo (unchanged, and the
  right shape for remediation work). Documented, not silently skipped.

## G3 licensing gate -- IMPLEMENTED (heuristic floor)

* `world/core/resale_check.py`: deterministic checklist -- long
  unattributed quotes refused; every cited URL must pass the url-trust
  bands (bad/suspect refused, unknown refused unless allowed); verdict
  callable injected (serve's cached `_url_trust_verdict` in production).
* Wired fail-closed into the resale gate for client namespaces
  (`_pilot_delivery_gate`): any checklist error refuses the write.
* Honest limits: it is a heuristic floor, not legal advice; the pilot
  still has a human review each digest. Single-source-provenance
  (per-digest source manifests with claim ids) is NOT built.

## G8 partial (resale lane only)

* Injection-flagged content can no longer land in a client namespace:
  `_external_content_flags` runs on every clients/ write and refuses with
  409 (the existing pending_review quarantine remains the lane for
  flagged content). External-source writes into clients/ keep their
  forced pending_review relocation.
* The broader G8 (thin confirmations across all mutating endpoints) got
  the two most destructive controls: village disable/enable, agent
  quarantine/unquarantine, revoke-key are all confirmation-gated
  (confirmations.gate, 428 flow, serve part 201).

## G4 kill switch + quarantine -- IMPLEMENTED

* `villages_registry.disabled` column (lazy ALTER, 197/194). Disabled
  village: relay cards refused (195), directives withheld (195), heartbeat
  replies `enabled: false` (194), the village's own sim pauses itself
  (105 reads the reply, sets serve._VILLAGE_PARENT_PAUSE;
  `_credits_pause_blocks_assignment` + `automation_paused` honor it).
* Agent quarantine: `state['agents'][id]['quarantined']` refuses
  assignment (`_eligible_candidates`, 050) and pins (170); the quarantine
  endpoint also wipes every standing credential (`revoke_agent_credentials`
  sweep). Endpoints: /api/ops/villages/{id}/disable|enable,
  /api/ops/agents/{id}/quarantine|unquarantine|revoke-key.
* NOT built: automatic key rotation, per-key expiry, quarantine audit UI.

## G6 provisioning -- IMPLEMENTED

* `tools/village_new.py` now does the whole loop: DB init, registry
  register, village env file (0600) with roster seeds, optional pilot
  customer registration (--customer/--budget), optional launchd
  install via village_plist (--launchd, macOS), and --wait polls the
  parent registry until the village's heartbeat reads `alive`.

## G7 scale ceilings -- PARTIAL, DEFERRED (with cause)

* Incremental win shipped: customer spend no longer shares one JSON blob
  row's namespace -- it has its own bucket + its own tables, and budget
  checks read the cheap ledger row instead of the whole state.
* The structural items stand as assessed: the ledger is still ONE
  kv_spend row (every accrual is a serialized read/modify/write of one
  JSON blob), the sim tick is still O(N) under one lock, and the host
  still caps at ~24 concurrent runs. Fixing these is a real refactor
  (per-customer ledger rows or a receipts-only projection; tick
  sharding) that should not ride along with a pilot branch. Revisit if
  the pilot grows past ~5 concurrent customers.

## Tests

* `world/tests/core/test_resale_check.py` (10)
* `world/tests/integrations/test_pilot_bank.py` (11)
* `world/tests/server/test_pilot_customers_api.py` (13)
* `world/tests/server/test_village_control.py` (12)
* `world/tests/tools/test_village_new.py` (6)
All green; the two remaining reds (RssWatermark cgroup test,
operator-freeze-lift order pollution) fail identically on clean main and
predate this wave.

## G7 addendum (2026-12-23, later same day)

* Shipped: the ledger's applied-receipt marker no longer grows with
  history (rolling window of the last 1000 ids). Live: blob 4.08 MB ->
  876 KB, read 89 ms -> 35 ms. The structural items (one kv_spend row,
  O(N) tick, ~24 concurrent runs) stand as assessed; per-bucket rows and
  a byDay retention cap are the named next slices.
* Also shipped (was not in the original gap list): the spun-out-village
  spend loop. A village's priced calls now reach the parent's customer
  ledger over the heartbeat channel (outbox flush, idempotent receipts,
  budget status in the heartbeat reply, gate fallback), so per-customer
  budgets are enforced for remote villages too, with the kill-switch
  pattern's one-beat staleness.

## G7 addendum 2 (2026-12-23, later same day)

* Shipped (slice 2a, commits 320a6a3b + 722f553e): byDay series retention
  capped at 45 days (every consumer reads the current month plus a
  7-day burn window; month-level history stays in byMonth, so the
  funding forecast's multi-month averages are untouched). A one-time
  boot sweep prunes every series. `used` totals are never touched.
* Measured next target (slice 2b, NOT shipped -- deferred with cause):
  the ledger's remaining ~877 KB bulk is WIDTH, not depth -- 6,544
  `__task__/*` budget buckets (one per durable task ever run, no
  expiry) dominate it; per-series depth is under 45 entries everywhere.
  Slice 2b is therefore a targeted per-bucket-row split: `__task__/*`
  buckets move to their own kv_spend row (id=2) with stale-bucket
  eviction, so the main blob stays small and task history ages out.
  NOT done in this session because it touches every write path
  (accrual, receipts replay, gates) and deserves a fresh session with
  the same care slice 1 got.

## G7 addendum 3 (2026-12-23, later same day)

* Shipped (slice 2b, commit 6be864a8): task-spend buckets moved to their
  own per-task table (`kv_task_spend`), one row per task. The main
  kv_spend row is task-free after a one-time boot migration; task
  accrual (`_accrue_task_spend`) and the budget gate
  (`_task_budget_spent`) are now one-row read-modify-writes instead of
  whole-blob RMWs; task rows age out after 60 idle days (the budget
  gate only reads live tasks; a longer-lived task re-creates its
  bucket on its next accrual, and its ceiling enforcement restarts
  from 0 -- accepted). Seeding through `_spend_ledger_write` still
  routes task keys into the table, so test harnesses keep working.
* Live effect: kv_spend row 877,801 -> 186,547 bytes (78% smaller),
  7,007 -> 463 keys, 6,551 task rows migrated with history verified
  (per-task reads return the moved values). The main ledger row is now
  bounded in both dimensions; G7's growth problem is closed.
