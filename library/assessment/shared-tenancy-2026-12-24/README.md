# Shared tenancy (multi-renter villages), 2026-12-24

Operator directive: revisit shared tenancy and make it real. The motivation
is the value rented workers could provide each other (a shared talent pool,
cross-collaboration) and the operator's own use cases. Today the unit of
sale is a whole village (own server, own DB, own org). Shared tenancy puts
workers owned by DIFFERENT customers inside ONE village.

## What already isolates (no build needed)

- Documents and deliverables: per-agent client clearances gate
  read/search/write on engagement paths (285), each customer gets a
  `libraryNs` namespace, and the resale gate quarantines injection-flagged
  writes and hashes passing deliverables into the customer's ledger
  (492). Two renters' material in one village is as separated as two
  client engagements are today.
- Tool policy, confirmations, execution classification are per-agent
  already.

## What shared tenancy adds (the build)

Slice 1 -- billing attribution (the load-bearing piece):
- Customer records gain an `agents` binding (list of agent ids the
  customer owns in that village).
- The money path resolves the `__customer__/<cid>` dimension from the
  AGENT first, then falls back to the village (today's single-tenant
  behavior). One resolution point per path: live accrual
  (bank_parts/00_header `_accrue_spend`), receipts replay (20_receipts),
  and the village spend POST (492). All three share the agent-first rule.
- The budget gate consults the agent's OWN customer before the village's:
  renter A over budget blocks renter A's workers only; renter B keeps
  working in the same village.
- The heartbeat snapshot carries `customerBudgets` (per-customer records,
  each with its agents list) alongside the single-tenant
  `customerBudget`, so a spun-out shared village enforces the parent's
  numbers with the same at-most-one-beat staleness as today.

Slice 2 -- renter-scoped surfaces: a shared village's board, pulse, and
sessions filter by the renter's owner tag; the tank's own VP and admin
keep the full view. (Board cards gain an owning-customer field;
project_board/read_pulse filter on it; the digest stays tank-internal.)

Slice 3 -- cross-customer collaboration contract: shared work is
explicit. A collab card names both customers, cost splits across their
buckets, and material exchange is a mutual clearance grant (one-way
isolation stays the default; sharing is always opt-in per engagement).

## Failure surface (shared machinery, accepted by design)

A renter's misbehaving worker feeds the same pattern suppressor, failure
breaker, and daily scan as everyone else's. Slice 1 keeps that honest:
the ledger shows exactly whose worker did what, so an incident is
billable and attributable even though the machinery is communal.
