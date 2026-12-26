# Board Verdict: Universal Three-Party Commission & Referral Rail

*Operator-convened board meeting, 2026-12-25. Members: theo (chair), june, ada, cora, maya.*
*Operator-engineer overlay, assembled by the operator's engineer from the sections the board actually saved, after the tank's dispatcher lost several assignments. Source sections: june-wedge (archive/1798236982726-spike-task-44825.md), fraud lens x2 (archive/1798238833255-spike-task-44858.md by harold, archive/1798240544694-spike-task-44880.md by cora), theo's chair minutes (task-44811/44824), maya's round-1 legal minutes (task-44810).*

*Correction on the record: theo's corrective synthesis card (task-44901) completed at 2026-12-26T00:12Z, four minutes before this overlay was written, and its full text landed at archive/1798243927898-spike-task-44901.md. The full meeting record is library/meetings/commission-rail-2026-12-25-transcript.md. The chair synthesis is the board's official verdict; where this overlay disagrees, the disagreement is kept here as advisory dissent, not as a rival verdict. Three conflicts: (1) wedge vertical, theo picks Shopify merchants (AOV >= $100, premium home goods), this overlay picks Square/Toast local restaurants; (2) minimum qualifying order, theo $75, this overlay $25; (3) split architecture, theo 55/30/15 plus $29/mo, this overlay $29/mo plus 1% of pool. The fraud controls, the declined-registration fix (delete the uplift), and the 30-day-MVP shape agree on substance in both.*

**Evidence discipline note:** harold and cora explicitly withdrew invented figures; june's section did not, so every market/competitor number in her section is treated as UNVERIFIED. Nobody verified Stripe pricing, chargeback windows, or any legal claim against a primary source. The verdict below is therefore an engineering judgment on the design, not a diligence memo.

---

## 1. Cold-start & wedge (from june's section, corrected)

June's competitive read is directionally right and needs no external source to stand: incumbent affiliate platforms (Refersion-class) charge a monthly SaaS fee plus a revenue share, built for marketing-team affiliates, with onboarding friction. That is the wedge: **this rail wins where affiliate software is too heavy and per-transaction commissioning is native to the POS.**

**The wedge: local/independent restaurants and cafes on Square or Toast.**
- High per-merchant integrability: both expose settled-transaction webhooks today; no custom POS work.
- Clear incrementality signal: in-person referral ("scan the QR at the counter") is attributable to a person, unlike e-commerce link-sharing where attribution is contested.
- Say-yes-in-one-call pitch: "your regulars bring you new customers; you pay only on settled new-customer orders; the split comes out of a pool you already control." No monthly fee at pilot size.
- Cold-start asymmetry resolved by starting single-sided: the merchant is the only signup required to begin. Commissionees are recruited by the merchant's own customers at the counter (the customer scan is the acquisition channel), so the two-sided trap is dodged rather than solved.

Kill-criteria for the wedge: if a merchant cannot name five regulars who would carry the QR, the merchant is not a pilot candidate.

## 2. Pricing & split architecture (no board section landed; chair position, unverified economics)

The 60/30/10 split is not the core problem. Two structural problems are:

**(a) The 90% declined-registration uplift is a fraud bounty (cora, harold — both sections independently reached this).** When the customer declines to register, the commissionee is paid $9 instead of $6 for a $100 sale — $3 for a *failed* registration, to the person standing next to the customer at the point of registration. That is the exact act a fraudster would simulate. **Recommendation: delete the uplift.** Declined registration pays the commissionee the standard 60% or nothing; the incentive to register the customer must flow to the commissionee, never away from it.

**(b) The platform's 1% take cannot fund per-payout rails.** Stripe Connect's published shape (per the operator's own brief: ~$2/mo active account + 0.25% + $0.25/payout) means every $3 customer micro-payout loses money. **Recommendations:**
- Minimum qualifying order: **$25** (floor where a 10% pool = $2.50 pool, platform $0.25 — still thin; see SaaS fee below).
- Platform take: **hybrid** — $29/mo SaaS per merchant (undercuts Refersion's $19+20% for merchants who hate rev-share; matches the $3k-$8k/yr incumbent spend june cited, UNVERIFIED) **plus** 1% of pool. The SaaS fee funds the fixed rail costs; the transaction fee stays symbolic.
- Customer balances below **$10** are not cashed out: they roll as store credit or a monthly batched payout. Gift-card/store-credit routing for sub-threshold balances removes the per-payout fee exposure entirely.
- Withdrawal threshold: **$25 minimum** commissionee cash-out, monthly sweep default.

The exact break-even needs Stripe's current fee sheet pulled and recomputed — flagged as the one number the whole pricing argument hangs on (theo's section made the same point).

## 3. Adversarial & fraud (harold + cora, the strongest board material)

The webhook signature proves the message came from the processor. It proves nothing about whether the sale was real or who the humans are. Controls, by vector:

| Vector | Control (source section) |
|---|---|
| Self-referral / same-person two roles | Identity graph binding: card fingerprint, payout bank account, phone, email hash, device. Hard block on strong-signal match (180d), manual review on 2+ weak signals; one commissionee credit per customer identity ever (harold #1) |
| Receipt interception | Attribution binds to the token presented BEFORE settlement; post-settlement claims refused by state machine, not reviewed (harold #2) |
| Webhook replay | Signature covers timestamp + nonce; 300s window; nonce-hash store with unique constraint; **uniqueness on provider payment id taken from the signed webhook, not a client nonce** — a client-generated nonce with a fresh value passes replay (cora's correction, adopted over the brief) |
| Tampered amounts | Recompute pool from the provider's own transaction record by order_id, never from the webhook's stated amount; mismatch → hold + flag (harold #4) |
| Fake accounts | KYC gate before first withdrawal; velocity limits on new accounts; payout destination name must match verified identity (harold #5) |
| Friendly fraud / chargebacks | Pending-to-cleared reserve window on ALL three parties (not just customer); clawback by netting against future payouts (harold #6) |
| Refund timed against clearing clock | Clearing timer resets on any dispute event; cleared only after full window with no dispute flag (harold #7) |
| Merchant gaming conditions | Campaign version frozen at token issue; changes apply only to new tokens; pool computed from server-side record (harold #8) |
| Insider/admin abuse | Chained-hash append-only ledger; manual clear requires two approvers as a separate event type (harold #9) |
| Merchant key compromise | Per-merchant signing keys, rotated (harold #10) |
| Payout endpoint abuse | Idempotency key per payout request; rate limits (harold #11) |

**Ledger state machine (cora's design, adopted):** lot-based — one capture = one lot, entries immutable, balances are derived views. `pool_base` = provider settled amount net of tax/shipping/tip/discounts, capped at min(merchant-stated, provider-reported) so a merchant cannot inflate the pool by editing order totals. States: ATTRIBUTED → FUNDED → HELD → DISPUTED/MATURED → WITHDRAWAL_REQUESTED → PAID, with REVERSED and CLAWBACK_PENDING contra paths; forward-only transitions; `cleared` reachable only by the scheduled job. Cora's key insight, adopted: **the customer's pending balance does not protect against chargebacks — the reserve window does.** Split changes create a new `split_version`, never touch existing lots.

One correction to the operator's brief that both fraud sections support: "customer pending balance (30%)" as designed protects nothing by itself; the reserve window is the actual mechanism, so the pending state must apply to all three shares.

## 4. Go/no-go verdict & MVP scope (chair, informed by all sections)

**Verdict: conditional GO — one wedge, one merchant vertical, 30 days, with the fraud fixes as day-one design constraints, not backlog.**

The idea survives because three things hold together: the legal shape (never custody funds), the wedge (Square/Toast restaurants where incrementality is visible and integration is one webhook), and the corrected incentive design (no decline-uplift, reserve windows, provider-id uniqueness). It fails if any of those three is negotiated away under time pressure.

**Thinnest 30-day MVP:**
1. Merchant console: register, set pool % and qualifying conditions (min order, new-customer), per-merchant signing key. (Week 1)
2. Token mint + QR: short-lived signed tokens bound to campaign version. (Week 1)
3. One webhook: Square (then Toast) settlement webhook, HMAC-verified, provider-id uniqueness constraint, lot creation per cora's schema. No Stripe Connect yet — pilot payouts run manually by the operator from the platform's own bank account while volumes are tiny, which also sidesteps the MTL question at pilot scale. (Week 2)
4. Commissionee ledger + pending balances, reserve window from the provider's documented chargeback window. (Week 2-3)
5. Five pilot merchants, paid reconciliations weekly. Merchant willingness-to-pay is validated by converting pilots to the $29/mo at day 30, not by free pilots. (Week 3-4)

Deliberately excluded from MVP: Stripe Connect automation, gift-card rails, multi-vertical, mobile app. The MVP's only job is to prove a merchant will pay for incremental settled customers.

**The single biggest year-one kill-risk:** **collusion economics at small scale.** A fake $100 sale costs the platform its $1 share if caught before withdrawal, and the full $9 (decline-uplift) if not — and at pilot scale (a handful of merchants) the platform has no volume to amortize either the fraud tooling or the per-payout costs, so a single committed fraud ring can burn the trust (and the merchant relationships) that the whole wedge depends on. The decline-uplift removal and identity-graph binding are not enhancements; they are the preconditions for turning the pilot on at all.

**Open items the board flags as required before launch (none verified by anyone):**
- Stripe Connect current fee sheet → recompute break-even (theo).
- MTL analysis per state for the chosen rail; whether gift-card/store-credit instruments are actually outside transmission licensing (cora §4 — a gift-card rail may be the WEAKER leg).
- Who owes the chargeback when a customer balance was already spent (cora §4).
- 1099-NEC threshold mechanics and W-9 collection point (cora §4).
- Escheatment of unclaimed balances (cora §4).

*Filed: 2026-12-25. Verdict assembled by the operator's engineer because the board's synthesis card was lost twice to the dispatcher stall documented separately in the runbook.*
