# 72h incident sweep + fixes (2026-12-09)

Operator-authorized sweep of journal + telegram audit over Dec 6-9; all
fixes applied, merged (PR #8, squash 1ea5bce, main CI green run
48333489944), and verified live.

## Fixed
1. **DB backups dead 6 days (CRITICAL).** ~/bin/pg_dump18 ran pg_dump inside
   the postgres:18 container; the DSN's 127.0.0.1:5433 is the container's own
   loopback under the bridge -> "connection refused" for 142 hourly attempts.
   Last good snapshot had been Dec 3. Fix: --network host in the wrapper.
   Verified: manual dump (148MB) + restore --list OK, weekly systemd unit
   now passes (GitHub release asset uploaded), hourly checkpoint resumed
   15:54 UTC (3 kept).
2. **Story worktree race (HIGH).** ensure_story_worktree's rev-parse probe
   transiently failed under concurrent git access -> 34 "a branch named
   'story/task-...' already exists" failures since Nov 28. Fix in
   370_prune_broken_story_refs.py: show-ref --verify probe (retries once on
   non-1 exit) + one-shot attach retry when -b loses the race.
   Regression tests: world/tests/server/test_story_worktree_race.py.
3. **Telegram no-backoff storm (MEDIUM).** Failed getUpdates (wrapper
   swallows 429/5xx into None) spun with no sleep -> 1x429 + 8x502 in 3s
   during the 01:11 outage. Fix in 061_telegram_bridge.py: 5s doubling to
   120s ceiling, reset on success. Asserted in the poll-loop test.
4. **Dead providers purged (HIGH).** deeprelay + martllm deleted from
   model_provider_catalog/model_catalog (295 rows, snapshotted to
   *_purged_20261209 tables first). deeprelay had been dialed 411 times in
   72h, every call circuit-broken then rescued by free-pool fallback. Zero
   deeprelay dispatches since the purge.
5. **Stale story branches pruned.** 378 dead story/* branches deleted from
   workroom-shared (they existed without worktrees and were one source of
   the race); 53 branches / 55 worktrees remain, base synced to main 1ea5bce.

## Known open items (not fixed, flagged)
- cheaperinference spend cap hit ($0.50/mo); its catalog fetches still time
  out hourly. Cap is operator-controlled.
- spike lane over-cap: $60.87 spent of $50 this month, no enforcement.
- OpenRouter balance $4.85 remaining.
- 45 task_completion_refused (missing_saved_deliverable) Dec 2-8 from the
  lip-sync lane churning on the known spike-toolbelt Library-write gap.
- Provider incidents (14, Anthropic elevated errors) drove the runs -62%
  dip in the morning report; provider-side, not tank-side.
