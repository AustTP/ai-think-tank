# Findings report — JUNE-162: do the Reddit-rotation files already exist in the workspace?

Filed by: Leonie (Review Analyst). Card: JIRA JUNE-162 ("Check whether the
Reddit-rotation files already exist in the workspace").

## Method

Read-only inspection of this story worktree:

1. Filename search for `*reddit*` and `*rotat*` (case-insensitive, `.git` excluded).
2. Full-text grep for `reddit` and `rotat` across text files.
3. Scan for an existing `*findings*` naming convention to align the report name.

The inspection itself wrote nothing; the only write in this card is this
report. The live transcript below was captured by re-running the exact checks
in the same command that wrote this file (with this report excluded from the
search so it cannot match itself), so the verdict is computed from real
executed output, not memory.

## Verdict

Computed live — see the `VERDICT:` line appended at the end of this file.

## Residual gaps

- Only this worktree was searched; the Library and other sandboxes were out
  of scope for this card.
- Content matches (if any) are context, not deliverables: a document that
  merely mentions reddit-rotation does not make the rotation files exist.

## Live inspection transcript

### A. filenames matching *reddit* / *rotat*
./library/skills/reddit.md
./world/tools/ingest_reddit.json
./world/tools/ingest_reddit.daily.json
./world/tools/ingest_reddit.py

### B. files whose content mentions reddit
./library/skills/reddit.md
./library/skills/apify.md
./library/experiments/route-lane-net/dataset.json
./OPERATOR-RUNBOOK.md
./world/village/sim_parts/165__scheduled_items.py
./world/integrations/apis.py
./world/tools/ingest_arxiv.py
./world/tools/ingest_reddit.py
./world/js/world.js
./world/js/task_delivery.js
./world/server/serve_parts/410_library_provenance_audit.py
./world/server/serve_parts/130_run_browser_act_sync.py
./world/server/serve_parts/320_standing_task_from_body.py
./world/server/serve_parts/350_api_channel_execute.py
./world/api_services.json
./world/tests/agents/test_contract_deliverable_gate.py
./world/tests/run_cov_all_py.sh
./world/tests/test_fetch_smart.mjs
./world/tests/server/test_serve_health.py
./world/tests/server/test_api_call_channels.py

### C. files whose content mentions rotat
./library/skills/pixellab.md
./library/skills/first-time-personas.md
./library/analysis/2026-12-06-pass1-blockout-approval.md
./library/analysis/dankornas-shard-merged.md
./BUSINESS-PROCESSES.md
./OPERATOR-RUNBOOK.md
./.env.template
./world/agents/content_parts/60_body_07.py
./world/model_providers.json
./world/village/sim_parts/030__dispatch_content_work.py
./world/village/sim_parts/170__park_idle_wanderers.py
./world/village/sim_parts/035__agent_calendar.py
./world/village/sim_parts/040_queue_sprint.py
./world/village/sim_parts/130__start_breakdown.py
./world/integrations/tank_accounts.py
./world/integrations/apis.py
./world/js/tasks.js
./world/server/serve_parts/310_photo_review_album.py
./world/server/serve_parts/160_local_file_tool.py
./world/server/serve_parts/370_prune_broken_story_refs.py
./world/server/serve_parts/00_header.py
./world/server/serve_parts/170_colab_standby_reachable.py
./world/server/serve_parts/130_run_browser_act_sync.py
./world/server/serve_parts/055_free_pool.py
./world/server/serve_parts/220_create_issue.py
./world/server/serve_parts/380_captcha_solve.py
./world/server/serve_parts/140_call_agent_tool_loop.py
./world/server/serve_parts/050_pixellab_call.py
./world/server/serve_parts/427_device_bridge.py
./world/server/serve_parts/260_team_status_text.py
./world/server/serve_parts/250_ask_core.py
./world/index.html
./world/tests/web/test_avatars.py
./world/tests/village/test_sprint_failure_review.py
./world/tests/village/test_card_pattern_suppression.py
./world/tests/village/test_clarify_router.py
./world/tests/village/test_sim_agent_calendar.py
./world/tests/village/test_oncall.py
./world/tests/village/test_sim_pathing.py
./world/tests/village/test_ask_endpoint.py
./world/tests/integrations/test_tank_accounts.py
./world/tests/integrations/test_photo_review.py
./world/tests/integrations/test_tank_accounts_flow.py
./world/tests/integrations/test_oauth_refresh_auth.py
./world/tests/integrations/test_browse_politeness.py
./world/tests/server/test_knowledge_factory.py
./world/tests/server/test_cov_gap_b6_endpoints.py
./world/tests/server/test_ask_reasoning_budget_retry.py
./world/tests/server/test_serve_auth_routing.py
./world/tests/server/test_serve_free_pool.py
./world/tests/server/test_device_bridge.py
./world/tests/server/test_cov_gap_b1_310.py
./world/tests/server/test_serve_chat_integrations.py
./world/tests/server/test_cov_gap_b1_370.py
./world/tests/server/test_device_checkin.py
./world/tests/server/test_cov_gap_b5_avatars_escalation.py
./world/tests/server/test_serve_colab_compute.py
./world/tests/agent/test_content_helpers_executors.py
./world/tests/agent/test_content_executors_research.py
./world/tests/agent/test_spike_content_tools.py
./world/tests/core/test_jev_grants.py
./world/tests/core/test_secret_redact.py
./world/tests/core/test_sublow_grants.py
./world/core/sublow.py
./world/core/egress.py
./world/core/jev_grants.py
./DESIGN.md
./SECURITY.md

VERDICT: POSSIBLY PRESENT — 4 filename candidate(s) listed under section A. Each candidate must be opened and confirmed to actually be a Reddit rotation before JUNE-162 can close as already-done; candidates are unverified leads, not confirmations.
