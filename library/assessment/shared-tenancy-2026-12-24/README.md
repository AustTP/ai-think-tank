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

Slice 2 (SHIPPED, 2026-12-24): cards gain an `ownerCustomer` stamp,
resolved from the assigned agent's bank binding at queue_work and
surviving the queue -> task round trip through the work-card contract
and assign_task's extra whitelist. The card-level confidentiality gate
(`_may_see_task`, the single hook project_board and team_status call)
hides a renter-owned card from other renters' workers; the owner's
bound agents and the tank's unbound staff see it; client-namespace
clearance still applies on top. Known limit: a minted-but-unassigned
renter card is visible until assignment stamps it.

Slice 3 (SHIPPED, 2026-12-24): the cross-customer collaboration
contract. A collab card carries `collabCustomers` -- every
participating customer; their workers see the card AND are eligible to
claim it. The assignment pass gained a HARD tenancy gate: a renter
card's candidate pool narrows to its owner's agents, the collab
customers' agents, and unbound staff; with no eligible candidate the
card WAITS rather than leaking to another renter's idle worker (the
same wait contract as the product-ownership pin). Cost needs no split
config: slice 1's per-agent attribution means a borrowed worker bills
their own owner's bucket -- you lend capacity, you eat the cost, and
the collab agreement prices that. Material exchange stays an explicit
mutual clearance grant (operator-gated clientClearances on the roster);
shared machinery (suppressor, breaker, scan) stays communal by design
and billable per agent through the ledger.

## Failure surface (shared machinery, accepted by design)

A renter's misbehaving worker feeds the same pattern suppressor, failure
breaker, and daily scan as everyone else's. Slice 1 keeps that honest:
the ledger shows exactly whose worker did what, so an incident is
billable and attributable even though the machinery is communal.

## The estate model (2026-12-24, operator directive)

A CUSTOMER is the tenant. Their estate = their villages (one customer
may own several) + their workers. Estates are closed to outsiders.

1. **Multi-village estates**: customer records gain a `villageIds` list
   and the registry gains a `customer_id` owner stamp per village
   (`_village_customer_id` is the authoritative map). Provisioning with
   an explicit customerId binds the new village into that estate
   (villageIds grows, registry stamped) instead of minting a new
   single-tenant customer. The bank's village->customer map honors
   villageIds; two customers claiming one village stays ambiguous for
   unbound agents (never bills a renter).
2. **Customer-provided API keys**: `external_credentials` gains a
   `customer_id` scope. The operator stores a key the customer handed
   over (`POST /api/pilot/customers/{id}/credentials`); it is encrypted
   at rest and resolves ONLY for that customer's bound agents
   (`_credential_payload_for_agent`) -- the tank's own unbound staff are
   refused. Revocation bites at the read chokepoint as before; values
   never land in logs or digests. Tank-internal rows keep the legacy
   path (capability handles unchanged).
3. **Intra-estate travel**: a bound agent may only VISIT villages in
   their own customer's estate (`_perform_visit` gate, registry-keyed);
   the tank's unbound staff visit anywhere.
4. **Customer resources (images, files, etc.)**: they land in the
   customer's `libraryNs` namespace and the clearance machinery gates
   reads as it does today. Known gap, deliberately deferred: a
   multi-village estate's libraries are per-village filesystems, so
   shared resources need a distribution path (parent outbox or
   provision-time copy) before a multi-village customer shares one
   resource set across their villages.
