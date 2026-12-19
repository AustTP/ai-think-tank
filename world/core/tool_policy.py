"""Tool replay and trust-tier metadata.

The Pi Durable review's takeaway applied to this think tank's own surface:
every tool is labelled with whether it is safe to replay and how much trust it
needs. Read-only tools may be repeated. Commit-tier tools need an explicit
per-conversation approval. Unknown tools default to unsafe/commit so a new tool
cannot silently become replayable or low-trust.
"""

_READ_ONLY_TOOLS = frozenset({
    'search_library', 'read_library_file', 'search_web', 'browse_page',
    'github_get_repo', 'github_search_code', 'github_list_issues',
    'github_get_issue',
    # CI run status/conclusion lookup plus the failing job's log excerpt
    # (live 2026-12-14: a spike chasing a red CI run got the hard refusal --
    # the name starts with 'github_', not 'get_', so it fell through to
    # commit-tier and the whole night's fix loop ran blind). Three
    # authenticated GETs against the check-runs / workflow-runs / job-log
    # APIs; no mutations, no side effects. Standing read.
    'github_get_ci_run', 'read_ais_feed', 'read_market_feed',
    'read_live_feed', 'read_rss_feed', 'read_weather', 'read_google_sheet',
    'read_live_coverage', 'mcp_list_servers', 'mcp_list_tools', 'mcp_read',
    'list_event_streams', 'list_object_stores',
    'list_cli_tools', 'read_cli', 'list_capability_handles',
    'list_calendar_events', 'search_gmail_messages', 'read_gmail_message',
    'read_google_doc', 'list_services', 'apify_get_dataset_items',
    'db_records', 'state_records', 'supervisor_db_records',
    'supervisor_state_records', 'supervisor_report', 'live_read', 'runbook',
    'read_mailbox', 'read_peer_reviews', 'team_digest', 'team_status',
    'service_prices',  # price awareness: spend NOTHING, pure internal quote

    # ElevenLabs catalog/account reads (2026-12-05): the vault credential is
    # injected server-side, the tool spends no credits, and the subscription
    # check is how the agent verifies its real budget. Read-only.
    'elevenlabs_list_voices', 'elevenlabs_subscription',

    'allowlist_status', 'team_overview', 'treasury_status', 'x_trending_topics',
    'search_linkedin_posts', 'self_edit_status', 'selfedit_status', 'selfedit_recheck',
    'selfedit_read', 'selfedit_validate', 'read_pulse', 'project_board',
    'audit_agent_readiness',
})
_PREPARE_TOOLS = frozenset({
    'create_gmail_draft', 'create_google_doc', 'write_spike_report',
    'write_report', 'draft_email', 'save_note', 'execute_script',
    'download_file', 'youtube_transcript', 'mark_mailbox_read', 'pulse_watch', 'browser_step',
    'browser_act', 'solve_captcha', 'ack_event_stream', 'read_event_stream',
    'read_object_store',
    # Model-driven conversation compaction (2026-11-29): mutates ONLY the
    # caller's own session memory (redacted, size-capped, protected recent
    # window, audit-logged) -- a prepare-tier side effect like save_note,
    # never shared state.
    'manage_context',
})
_COMMIT_TOOLS = frozenset({
    'apify_run_actor', 'create_calendar_event', 'append_google_sheet_row',
    # device_observe reads the OPERATOR'S SCREEN through the call-home
    # bridge (427). Commit-tier is deliberate: it is only legal on a card
    # whose approvedTools names it -- an explicit operator grant per
    # assignment, never a standing capability. Results are text + frame
    # digest only; frames never cross the bridge.
    'device_observe',
    'generate_pixel_character', 'generate_agent_avatar', 'generate_image',
    'generate_video', 'assign_task', 'direct_backlog', 'delegate', 'schedules',
    'supervisor_grant_budget', 'propose_api_service', 'request_allowlist',
    'grant_allowlist', 'revoke_allowlist', 'request_capability_handle',
    'adversarial_village', 'local_file', 'app_script', 'send_email',
    'send_sms', 'send_telegram', 'publish_skill', 'send_mail', 'api_call',
    'self_edit', 'schedule_dormant_apply', 'selfedit_fix', 'policy_edit',
    'mcp_call', 'write_object_store', 'run_cli',
    'request_credential_access', 'request_operator_login',
    'start_live_coverage', 'stop_live_coverage',

    # Generic Library write (2026-12-05): creates/overwrites a Library file at
    # a caller-chosen path. Side effect = commit-tier; the endpoint's ACL and
    # provenance still apply server-side. Casting v11's deliverable stranded
    # in archive/ because the spike surface had no way to honor a named
    # deliverable path.
    'write_library_file',

    # ElevenLabs text-to-speech (2026-12-05): real metered spend (1 credit
    # per character) against the operator's account, files a new MP3 into
    # the Library. Commit-tier: a task must carry allowCommit or list it in
    # approvedTools (the operator's standing-task declaration does).
    'elevenlabs_tts',
})


def tool_replay_safety(name):
    """'safe' when repeating the call cannot create a second side effect."""
    name = str(name or '')
    if name in _PREPARE_TOOLS:
        return 'unsafe'
    if name in _READ_ONLY_TOOLS:
        return 'safe'
    if name.startswith(('read_', 'search_', 'list_', 'get_')):
        return 'safe'
    return 'unsafe'


def tool_trust_tier(name):
    """research | prepare | commit. Unknown tools are commit (fail closed)."""
    name = str(name or '')
    if name in _COMMIT_TOOLS:
        return 'commit'
    if name in _PREPARE_TOOLS:
        return 'prepare'
    if tool_replay_safety(name) == 'safe':
        return 'research'
    return 'commit'


def tool_policy(name):
    return {'replay': tool_replay_safety(name), 'tier': tool_trust_tier(name)}


def is_known_tool(name):
    """True when the name is in the declared surface. Unknown names stay
    unwrapped so their real runtime error reaches the caller instead of being
    swallowed by the idempotency ledger."""
    name = str(name or '')
    return (name in _READ_ONLY_TOOLS or name in _PREPARE_TOOLS
            or name in _COMMIT_TOOLS
            or name.startswith(('read_', 'search_', 'list_', 'get_')))


def _names_library_deliverable(task):
    """True when the task's own contract names a library/ path as its
    deliverable. A player-filed issue that names the exact file IS the
    sanction for the generic Library write (live 2026-12-16: the spike
    toolbelt advertises write_library_file, but spike cards mint with an
    empty approvedTools grant -- every deliverable write was denied at the
    loop and the sweep chains churned requeue after requeue without ever
    landing their findings file)."""
    import re as _re
    blob = ' '.join(str(task.get(k) or '') for k in
                    ('instructions', 'summary', 'title', 'goal',
                     'description', 'userStory', 'note'))
    for crit in (task.get('acceptanceCriteria') or []):
        blob += ' ' + str(crit)
    desc = task.get('description')
    if isinstance(desc, dict):
        blob += ' ' + ' '.join(str(v) for v in desc.values() if isinstance(v, str))
        for crit in (desc.get('acceptanceCriteria') or []):
            blob += ' ' + str(crit)
    return bool(_re.search(r'library/[A-Za-z0-9_\-./]+', blob))


def task_tool_policy(task):
    """Build the per-conversation allowlist for a task.

    Research and prepare tools are always allowed. A commit tool is allowed
    only when the task carries `allowCommit` or lists it in `approvedTools`
    -- or, for `write_library_file`, when the task's own contract names a
    library/ deliverable path (the named path is the sanction). Code/review/
    QA pipeline tasks are trusted to use commit tools because their job is
    to change the repository; research, report, supervisor, and ask
    conversations are not.
    """
    task = task or {}
    approved = {str(t) for t in (task.get('approvedTools') or []) if t}
    trusted_pipeline = task.get('taskType') in ('code', 'review', 'qa')
    allow_all = bool(task.get('allowCommit')) or trusted_pipeline
    library_write_sanctioned = (task.get('taskType') == 'spike'
                                and _names_library_deliverable(task))

    def policy(name):
        if tool_trust_tier(name) != 'commit':
            return True
        if allow_all or name in approved:
            return True
        if name == 'write_library_file' and library_write_sanctioned:
            return True
        return False

    return policy
