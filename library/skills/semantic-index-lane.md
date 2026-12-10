# Semantic index lane (embedding side channel for retrieval/matching)

Operator-approved 2026-12-09. Text remains canonical and audited in
task_archive / action_log / cards; `semantic_index` is DERIVED data, rebuildable
at any time. It is an index for retrieval and matching only -- never a message
channel, never a source of truth.

## What exists now
- Table `semantic_index` (Postgres, tank DB): (source, source_id) unique,
  title, body, `embedding vector(2000)`, embed_model, embedded_at.
  HNSW cosine index. Table comment records the provenance contract.
- Backfilled: all 10,657 task_archive rows (30-day window) as card titles,
  model `embed-v5.0-fast` @ cheaperinference (2048-d, truncated to 2000 for
  the pgvector 2000-dim HNSW limit).
- ANN query latency ~50-60ms p95 on the full index.

## Semantics measured (probe, 2026-12-09)
- Same-title duplicates: cosine distance 0.000 (exact cluster).
- Same lane, different line number (s6-n45 vs s8-n62): 0.866 cos / 0.13 dist --
  near-dup, NOT auto-dedup; requires a lane-aware rule if we ever dedup those.
- Unrelated titles: dist > 0.9.
- Recommended dedup threshold: dist < 0.05 = same card; 0.05-0.30 = same
  family (review before dedup); > 0.30 = different work.

## Cost (measured)
- embed-v5.0-fast $0.052/M tokens. Full backfill (10.6k titles) ~= $0.01.
- Steady state (~200 cards/day x 80 tokens) ~= $0.001/day.
- cheaperinference cap is $0.50/month: the embedding lane fits inside it but
  competes with other cheaperinference use; batch embeddings (16/batch).

## Rules of record
1. Writes go through one helper only (to be added in serve_parts); direct
   INSERTs from cards are forbidden.
2. Never store secrets in `body`; it feeds a third-party API.
3. The index is disposable: rebuild = TRUNCATE + backfill script
   (/tmp/opencode/backfill_semantic.py is the reference implementation).
4. No Neuralese-style inter-agent latent messaging: this lane is retrieval
   only (operator decision 2026-12-09). Latent-channel research is watched
   via watchlist.json (NullLabTests/Neuralese topic).

## Next slices
- BUILT 2026-12-10 (G-Brain review takeaways): `semantic_upsert` /
  `semantic_nearby` / `semantic_recall_block` in
  world/server/serve_parts/490_semantic_index.py. Writes wired into
  `_reconcile_task_archive` (every archived task title upserts; the index
  stays current instead of a one-off backfill). Reads wired into
  `_wiki_context_for_task` as the pre-task PRIOR WORK recall block.
- Standing-card dedup-before-mint: intentionally NOT wired. A same-title
  distance rule would break legitimate recurring standing tasks (identical
  titles are expected on every cron fire), and the StandingScheduler
  already prevents double-fire while a card is running. Revisit only if
  agent-authored declarations produce duplicate spam.
- Backfill action_log digests (optional, second source).
