# The 80k redesign: program note (2026-12-24)

Operator direction: proceed with the redesign. This note turns the
commercial-readiness assessment's "path to 80,000 agents" (four global
bottlenecks, `../commercial-readiness-2026-12-23/README.md:207`) into a
sequenced program, and ships slice 1.

## The reframe the live drill bought us

The assessment named the bottlenecks as if the tank were one big process:
one O(N) tick under one lock, one kv_spend row, operator-run provisioning,
one chat thread for failures. The spun-out village work (2026-12-23) plus
this week's live drill changed the picture:

- **Shard-local scheduling already exists.** A village process runs its own
  sim, its own state blob, its own tick, in its own DB. pilotdemo's tick is
  O(1 agent). The parent's O(N) tick is a property of the SHARED sim, which
  is one tenant ('main'), not the architecture.
- **Per-shard ledgers at rest already exist.** Each village DB holds its own
  kv_spend; the parent holds rollups + receipts. G7 bounded the rollup row
  (877 KB -> 186 KB live) and proved the per-key-table + per-row-RMW
  migration pattern works on live data.

So the 80k architecture is not a rewrite of the sim. It is completing and
automating the spun-out-village architecture until **every tenant is a
village process** and the parent is only a control plane: registry,
customer budgets, receipts rollup, and fleet operations.

## Workstreams (mapped to the assessment's four)

1. **Control plane** (was "operator-run provisioning"): provision,
   inspect, and retire tenant villages through authenticated API calls.
   The human leaves the provisioning loop; confirmation gates stay.
2. **Fleet operations** (was "one chat thread"): per-tenant failure
   routing, fleet health surface, capacity alarms (heartbeats stale,
   containers restarting).
3. **Scale-out** (was "single host"): second host, then N hosts; the
   registry's api_base is already the abstraction a multi-host scheduler
   needs; container placement becomes a parameter of provisioning.
4. **Per-tenant sim scaling** (was "the O(N) tick"): only matters when a
   SINGLE tenant's sim grows large. Deferred per-tenant; not on the
   fleet's critical path anymore.

Shared services that need attention as the fleet grows: `usage_receipts`
(110k rows; partitioning or rollup archiving), the receipts replay pass,
and the parent's own DB as the control-plane store.

## Slices

- **S1 (today): provisioning control plane.** `POST /api/ops/villages/provision`
  does, in one authenticated call: village DB (role + database + schema),
  env file (0600, the --env-file lesson baked in), container launch via the
  parent's docker socket, registry row, optional pilot customer with
  budget, liveness wait. Idempotency refusals at every step; every step's
  outcome in the response; confirmation-gated (428 dance) when
  REQUIRE_CONFIRMATION_FOR_EXECUTION holds. Acceptance: a village goes
  from "nothing" to "alive in the registry" with one operator API call.
- **S2 (SHIPPED 2026-12-24, commit 822e2433): retire/teardown**
  (`/api/ops/villages/{id}/deprovision`): stop + remove container,
  disable in registry (row retained for audit), DB retention explicit
  (dropDatabase=true only; live backends terminated first). Drilled
  live on the S1 demo tenant: the full tenant lifecycle -- nothing ->
  provisioned -> alive -> retired -- now runs through two operator API
  calls with zero shell work.
- **S3 slice 1 (SHIPPED 2026-12-24, commits 0c6a4101, 70f01d31): fleet
  view.** GET /api/ops/fleet: per-tenant liveness, kill-switch state,
  container + env-file presence, owning customer's budget position, and
  a derived health field. Live on first boot it flagged the known
  drift: north stale since 2026-11-15 and still enabled. S3 slice 2 (SHIPPED
  2026-12-24, commit 4b78bae3): the fleet alert loop -- the same
  per-tenant health the view shows, pushed tenant-tagged on
  transitions (stale-heartbeat warning, over-budget critical,
  no-container warning; recovery dashboard-only), routed per tenant
  via FLEET_ALERT_ROUTE_<VID> ('off' silences drill/retired tenants).
  Live-verified running clean; unit tests cover every transition.
- **S4 slice 1 (SHIPPED 2026-12-24, commits 214e5ec4, ff709234):
  placement registry.** Provisioning takes a host: FLEET_HOSTS maps
  {name: {docker, repoRoot, dbHost, dbPort, publicHost}}; 'local' is
  byte-identical to today (request Host header still governs). Remote
  entries ride docker -H, point the village DSN at the entry's dbHost,
  and advertise that host's own public address. Also fixed in the same
  series: the roster seed now fires whenever a wait was requested (the
  s4probe drill hit the heartbeat-lands-a-second-late race). The
  cross-host launch itself needs a second host to drill (slice 2).
- **S5 (SHIPPED 2026-12-24, commit 0802ce3b): receipts partitioned by
  month.** 110,731 rows migrated live to RANGE (created_at); PK (id,
  created_at); index names preserved so the write path's IF NOT EXISTS
  stays a no-op; DEFAULT partition covers gaps; the old flat table kept
  as usage_receipts_old_flat until the operator confirms. Midnight
  maintenance keeps current+next partitions and applies retention via
  THINK_TANK_RECEIPTS_RETENTION_MONTHS (default keep-everything; a
  month drops only when it holds no unapplied/unpriced receipts).
  Verified: a live village call's receipt landed in
  usage_receipts_p_202612.
- **S5+: receipts partitioning; per-tenant sim scaling when a real tenant
  needs it.**

## What this does NOT change

- The confirmation gate on destructive actions (G8) carries into every new
  ops endpoint by construction.
- The kill switch, quarantine, and credential model are per-tenant and
  per-agent already; they do not need redesign.
- The pilot's exit criteria remain the cheapest source of truth on demand.
