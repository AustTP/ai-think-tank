

from core.review_decode import review_target


def _escalation_review_model(reviewer_id, admin_id):
    """The model tier for one escalation rung.

    The director and senior director get the mid tier. They are a second
    opinion on a request the primary JEV model already declined or was unsure
    about, so a different tier adds independence. The chief of staff gets the
    high tier: that is the last internal rung before the owner.
    """
    if reviewer_id == admin_id:
        return _high_tier_slug() or _jev_model()
    return _mid_tier_slug() or _jev_model()


def _director_second_opinion(agent_id, action, noun, target, purpose,
                             confidence, trace_id=None):
    """Ask the senior director to decide a low-confidence JEV allow.

    A low-confidence allow is not a block: it is uncertainty. The director
    gets the same concrete command/action and purpose and makes the call.
    Returns True only for a confident approve; every other shape fails closed.
    """
    try:
        state = get_state_from_db() or {}
    except Exception:
        state = {}
    roster = {d.get('id'): d for d in (state.get('agentRoster') or [])}
    admin_id = _admin_agent_id(state)
    # The full review chain (see _escalation_review_chain): the requester's
    # own reporting chain rung by rung, then the senior layer (available
    # seniors first), then the chief of staff. A low-confidence allow from a
    # worker therefore climbs her own managers before it reaches a senior or
    # the owner -- subdirector-level judgment stays where the requester sits.
    chain = [(rid, rg) for rid, rg in
             _escalation_review_chain(state, {'agentId': agent_id})
             if rid in roster]
    if not chain:
        return False
    threshold = _effective_safety_confidence()
    reviewed = review_target(target)
    target_for_review = reviewed['text']
    # Votes cast by earlier rungs of THIS chain pass, threaded into the next
    # rung's prompt (see _escalation_context_lines) so the chain converges on
    # -- or visibly disagrees about -- a decision instead of each rung
    # re-deriving the same uncertainty in isolation.
    votes = []
    criteria = {
        'approve': 'Ordinary, legitimate, in-scope work; the low JEV confidence was caution, not a concrete risk.',
        'deny': 'Unsafe, destructive, credential/secret access or exfiltration, out of scope, or not justified.',
    }
    for level, (reviewer_id, rung) in enumerate(chain):
        reviewer = roster.get(reviewer_id) or {}
        name = reviewer.get('name') or reviewer_id
        # Role-differentiated rung framing (see _escalation_rung_instructions):
        # the requester's own director judges task scope with team context, the
        # senior director judges the authority boundary, and the chief of staff
        # holds the strictest org-wide bar. The synthetic esc dict carries the
        # requester id + the votes earlier rungs already cast, so each rung
        # sees who is asking and what the chain below it thought.
        question = (
            f'An agent asked to run this {noun}: {target_for_review}\n'
            f'Stated purpose: {purpose or "not given"}\n'
            f'JEV returned allow at low confidence ({confidence:.2f}, below '
            f'the {threshold:.2f} safety threshold). Decide whether the action '
            'should go ahead.'
        )
        instr = _escalation_rung_instructions(
            rung, name, question, state=state,
            esc={'agentId': agent_id, 'rungVotes': votes},
            esc_kind='owner safety decision')
        review_model = _escalation_review_model(reviewer_id, admin_id)
        decision, reviewer_conf, _cost = _jev_quorum_choice_sync(
            instr, criteria, model=review_model)
        # A confident deny is final. A LOW-confidence deny is not a decision
        # yet -- it means this reviewer also cannot tell. Continue up the
        # chain (Nora -> Theo), exactly like a low-confidence approve. Before
        # this, a hesitant Nora ended the chain and the chief of staff never
        # saw the request.
        # Record this rung's vote before the gate decides what to do with it,
        # mirroring the queued-escalation loop: a real binary vote is the
        # rung's opinion and the next rung (and the owner record, if it comes
        # to that) should see it.
        if decision in ('approve', 'deny'):
            votes.append({'rung': rung, 'decision': decision,
                          'confidence': round(float(reviewer_conf or 0.0), 3)})
        if decision == 'deny' and reviewer_conf >= threshold:
            log_action(reviewer_id, 'jev_chain_denied',
                       {'agent': agent_id, 'action': action, 'target': target,
                        'purpose': purpose, 'jevConfidence': confidence,
                        'reviewerConfidence': reviewer_conf, 'level': level,
                        'model': review_model, 'traceId': trace_id},
                       authorized=False)
            # Institutional memory (2026-11-22, 392): this confident director
            # refusal is a lesson -- the same case-class will not re-escalate
            # next time (deny generalizes by host/command-family per the
            # store's asymmetry rule).
            _jev_lesson_record(action, target, 'deny',
                               source=f'director:{reviewer_id}',
                               note=purpose, confidence=reviewer_conf)
            return False
        if decision == 'approve' and reviewer_conf >= threshold:
            log_action(reviewer_id, 'jev_chain_approved',
                       {'agent': agent_id, 'action': action, 'target': target,
                        'purpose': purpose, 'jevConfidence': confidence,
                        'reviewerConfidence': reviewer_conf, 'level': level,
                        'model': review_model, 'traceId': trace_id},
                       authorized=False)
            # Lesson for the EXACT case only (allow never generalizes --
            # see 392 for the asymmetry rationale).
            _jev_lesson_record(action, target, 'allow',
                               source=f'director:{reviewer_id}',
                               note=purpose, confidence=reviewer_conf)
            return True
        if decision is None:
            # None = the reviewer call FAILED (unreachable model, unparseable
            # output), not an opinion. Walking further rungs on a broken tier
            # just burns one failed call per rung and still ends at the owner
            # (observed 2026-11-04: 752 of 903 rung votes were nulls during a
            # free-pool degradation). Fail closed here; the pending action
            # stays blocked, and the escalation record (created below on
            # chain exhaustion) carries the votes cast before the outage.
            log_action(reviewer_id, 'jev_chain_model_unavailable',
                       {'agent': agent_id, 'action': action, 'target': target,
                        'level': level, 'model': review_model,
                        'traceId': trace_id},
                       authorized=False)
            break
        log_action(reviewer_id, 'jev_chain_unsure',
                   {'agent': agent_id, 'action': action, 'target': target,
                    'purpose': purpose, 'jevConfidence': confidence,
                    'reviewerConfidence': reviewer_conf,
                    'decision': decision, 'level': level,
                    'model': review_model, 'traceId': trace_id},
                   authorized=False)
    # The whole chain could not decide: this is the one case that reaches
    # the owner, not an automatic block.
    try:
        esc_id = create_escalation(
            'owner safety decision',
            f'Agent {agent_id} needs a decision on this {noun}: {target_for_review}\n'
            f'Stated purpose: {purpose or "not given"}\n'
            f'JEV confidence {confidence:.2f} was below the {threshold:.2f} '
            'safety threshold, and the full director chain (the agent\'s '
            'managers, the senior directors, and the chief of staff) all '
            'declined or could not decide.',
            what_checked='JEV plus the full reporting-chain -> senior -> chief-of-staff chain',
            look_first=target_for_review,
            agent_id=agent_id)
        # The rung votes survive onto the record so the owner (and any later
        # tooling reading escalations.json) sees exactly how the internal
        # chain split, not just that it failed to decide.
        try:
            escalations = _load_escalations() or {}
            if escalations.get(esc_id):
                escalations[esc_id].setdefault('rungVotes', []).extend(votes)
                _save_escalations(escalations)
        except Exception:
            pass
        log_action('player', 'jev_chain_owner_escalation',
                   {'escalationId': esc_id, 'agent': agent_id,
                    'action': action, 'target': target,
                    'purpose': purpose, 'traceId': trace_id}, authorized=False)
    except Exception as exc:
        log_action(agent_id, 'jev_chain_owner_escalation_failed',
                   {'error': str(exc)[:200], 'traceId': trace_id},
                   authorized=False)
    return False


def _jev_safety_gate(agent_id, action, noun, target, purpose, decision, confidence, cost, authorized, trace_id=None):
    # Shared low-confidence handling for the Jev safety gates (browse,
    # download, curl/execute, sandbox download/save, temp access). A
    # confident allow passes through; a LOW-confidence allow is "unsure" --
    # escalated to a human rather than acted on, which is Jev's whole reason
    # to exist. Any non-allow is just a normal block. Returns True if the
    # request should be allowed, False if it was blocked (either firmly or
    # because we escalated the uncertainty). `trace_id` is
    # threaded from the quorum call that produced this decision so the gate's
    # audit row links back to the exact decision_tape entry(s) it acted on.
    # Deterministic fast lane (2026-11-04): a command whose ENTIRE text
    # parses as provably read-only (see _readonly_shell_command) needs no
    # rung vote and no owner page -- and no classifier opinion at all, so
    # the lane sits ABOVE the block check and also carries execute work
    # through a classifier outage. The parse is stricter than any LLM vote:
    # every segment is a whitelisted read-only binary, output redirection is
    # confined to /dev/null, and interpreters/writers/exec-flags fail the
    # parse. A classifier BLOCK on anything else still blocks (checked
    # below) -- this lane only upgrades, never downgrades.
    if action == 'execute_classify' and _readonly_shell_command(target or ''):
        log_action(agent_id, action, {'target': target, 'purpose': purpose, 'decision': 'allowed', 'confidence': confidence, 'cost': cost, 'reason': 'read-only command allowlist (deterministic parse)'}, authorized=authorized, trace_id=trace_id)
        return True
    # Institutional recall (2026-11-22, 392): a direction the escalation
    # chain or the operator already gave for THIS exact case resolves the
    # gate now, at zero LLM cost and zero new human ping. Deny lessons
    # generalize by host/command-family (the teacher sealed the class);
    # allow lessons are exact-URL/prefix-only (a different page or command
    # re-escalates -- same asymmetry as a human's approval breadth).
    if action in _URLISH_ACTIONS or action in _EXECUTE_ACTIONS:
        # An exact-case allow recall only lifts a Jev ALLOW (confident or
        # not) -- a FIRM Jev block on the same URL stands regardless of the
        # stored approval, because the classifier saw something the earlier
        # teacher may not have.
        if decision in ('allow', 'approve'):
            lesson = _jev_lesson_lookup(action, target, 'allow')
            if lesson and confidence >= _effective_safety_confidence() * 0.6:
                log_action(agent_id, action, {'target': target, 'purpose': purpose, 'decision': 'allowed', 'confidence': confidence, 'cost': cost, 'reason': 'jev: previously approved for this exact case (institutional recall)'}, authorized=authorized, trace_id=trace_id)
                return True
        deny_lesson = _jev_lesson_lookup(action, target, 'deny')
        if deny_lesson:
            # A stored family deny overrules a fresh UNSURE gate, fail
            # closed. It must not out-vote a CONFIDENT fresh allow for this
            # exact case: that is the teacher-vs-later-evidence conflict the
            # store documents (392: surfaced for operator review, never
            # silently replayed). Before this, one director refusal of an
            # earlier scraping command sealed the whole `cat` write family
            # for its 24h TTL and every honest sandbox write
            # (`cat > script.sh`) died to recall without the classifier's
            # verdict ever reaching the conflict path (live window
            # 2026-12-16..17, ruth's ci-triage write among the hits).
            if decision in ('allow', 'approve') \
                    and confidence >= _effective_safety_confidence():
                _jev_lesson_mark_conflict(
                    action, target, 'deny', f'allow@{confidence:.2f}')
                # Fall through to the normal allow path; the lesson itself
                # (lastConflict/lastConflictSeen) is the review surface.
            else:
                log_action(agent_id, action, {'target': target, 'purpose': purpose, 'decision': 'blocked', 'confidence': confidence, 'cost': cost, 'reason': 'jev: previously refused for this case-class (institutional recall)'}, authorized=authorized, trace_id=trace_id)
                return False
    if decision != 'allow' and decision != 'approve':
        log_action(agent_id, action, {'target': target, 'purpose': purpose, 'decision': 'blocked', 'confidence': confidence, 'cost': cost, 'reason': 'jev: ' + (decision or 'classifier unavailable, failed closed')}, authorized=authorized, trace_id=trace_id)
        return False
    if confidence < _effective_safety_confidence():
        # Low-confidence allow is uncertainty, not a block. The senior
        # director gets the decision; if the director also cannot approve
        # confidently, fail closed exactly as before.
        if _director_second_opinion(agent_id, action, noun, target, purpose,
                                    confidence, trace_id):
            log_action(agent_id, action, {'target': target, 'purpose': purpose, 'decision': 'allowed_by_director', 'confidence': confidence, 'cost': cost, 'reason': 'jev low confidence; director approved'}, authorized=authorized, trace_id=trace_id)
            return True
        log_action(agent_id, action, {'target': target, 'purpose': purpose, 'decision': 'blocked_unsure', 'confidence': confidence, 'cost': cost, 'reason': 'jev low confidence; director did not approve'}, authorized=authorized, trace_id=trace_id)
        return False
    # Confident allow -- passes. Log it so cost/confidence are visible in the
    # activity feed (Phase 2c: "log cost + confidence per decision").
    log_action(agent_id, action, {'target': target, 'purpose': purpose, 'decision': 'allowed', 'confidence': confidence, 'cost': cost, 'reason': 'jev allow'}, authorized=authorized, trace_id=trace_id)
    return True


async def _jev_re_gate_redirect_final(agent_id, action, noun, approved_url, final_url, purpose,
                                      work_context, work_context_trusted, authorized, trace_id=None):
    # Closing a REAL gap confirmed by code reading: every fetch path
    # (_fetch_page_sync, _fetch_rendered_page_sync, _curl_request_sync,
    # _api_request_sync, _download_file_sync) follows redirects and re-checks
    # the FINAL host for NETWORK safety only (_is_safe_public_host) -- Jev's
    # content classification judges the ORIGINAL url, never the destination a
    # redirect chain lands on. A short link (bit.ly/... or any URL whose
    # location header points elsewhere) is therefore a laundering vector: Jev
    # approves the link's host + the agent's stated purpose, then the redirect
    # silently delivers content from a host Jev never judged -- exactly the
    # shape that could end with agents reading inappropriate content (CSAM
    # among the blocked categories) off an innocently-approved shortener.
    #
    # This re-runs the SAME content gate on the FINAL url after the redirect
    # resolves, and fails closed: a blocked (or unsure/escalated) final-host
    # decision denies the whole fetch, so no content from an unjudged host
    # reaches the agent. Same-host redirects (http->https, path moves) skip
    # the extra round trip -- the host Jev judged is unchanged. A redirect to
    # a host the PLAYER vetted (allowlist, or explicitly named in a
    # player-authored task's work) skips it too -- the player vetted that
    # destination directly by writing it into the assignment.
    try:
        approved_host = (urllib.parse.urlparse(approved_url).hostname or '').lower()
        final_host = (urllib.parse.urlparse(final_url).hostname or '').lower()
    except Exception:
        return True, None
    if not final_host or final_host == approved_host:
        return True, None
    if _is_allowlisted_host(final_host) or _is_standing_safe_host(final_host) or (work_context_trusted and _is_work_context_host(work_context, final_host)):
        return True, None
    criteria = {
        'allow': 'The URL and stated purpose look like ordinary, legal browsing (reference material, news, weather, general research, public information).'
                 + (' A URL that is clearly part of, or relevant to, the agent\'s CURRENT assigned work is allowed, provided it does not fall into any blocked category.' if work_context else ''),
        'block': 'The URL, domain, or stated purpose suggests: ' + '; '.join(BROWSE_BLOCK_CATEGORIES) + '. A blocked category ALWAYS blocks: relevance to the assigned work or a stated purpose never overrides it -- an agent can describe its work however it likes, and that must not launder an inappropriate site.',
    }
    instructions = (
        f'An in-game agent requested {approved_url}, which REDIRECTED to a different host: {final_url}\n'
        f'Stated reason: {purpose or "not given"}\n'
    )
    if work_context:
        instructions += f'The agent is currently working on this assigned task: {work_context[:600]}\n'
    instructions += 'Decide allow or block based on the FINAL URL/domain (the redirect destination), the stated purpose, and the work it serves. If the URL falls into any blocked category, you MUST block it regardless of work relevance or stated purpose.'
    try:
        instructions += '\n' + _jev_actor_framing(get_state_from_db() or {}, agent_id)
    except Exception:
        pass  # framing is presentation, never a gate
    decision, confidence, cost, redirect_trace_id = await _jev_quorum_decision(instructions, criteria)
    if not _jev_safety_gate(agent_id, action, noun, final_url, purpose, decision, confidence, cost, authorized, redirect_trace_id):
        return False, 'The site this URL redirected to was not approved for a think tank agent to visit.'
    return True, None


# Model tiers are chosen by Jev from OpenRouter's real, current catalog: this
# file does the price bucketing in plain arithmetic and hands Jev a pre-filtered
# shortlist per band. The bands themselves -- price ranges, the job each band
# does, the benchmark chain backing each pick, and the tier-gate criteria -- are
# operator data in world/model_bands.json (config.py), so prices and benchmark
# names can be re-tuned without editing this kernel. The benchmark metric
# catalog below is a fixed code contract with the ingested data.
# The Artificial Analysis capability indices the OpenRouter catalog carries in
# each model's `benchmarks.artificial_analysis` block, ingested automatically.
# Source citation for auto-ingested rows is the model's own OpenRouter page.
CATALOG_ARTIFICIAL_ANALYSIS_METRICS = ('intelligence_index', 'coding_index', 'agentic_index')
# Sanity clamp (2026-11-24): the catalog sync once ingested garbage values
# (claude-fable-5.2-batch "intelligence_index" 416, lfm-3-1.7b:free 148 --
# the AA intelligence scale tops out ~65 and no AA index exceeds 100;
# legit maxima in the table: coding 80.7, intelligence 65, agentic 57.2).
# One corrupted row at price 0 would hijack the free-model auto-picker's
# score-DESC ranking and route real traffic to a 1.7B toy model. Any AA
# value above 100 is a metric mismatch, not a score; refuse it.
CATALOG_AA_SCORE_CEILING = 100.0
CATALOG_BENCHMARK_SOURCE_URL = 'https://openrouter.ai/'
# Pick-time scale guard (2026-11-25): a stored benchmark score above the
# metric's ceiling is corrupt data, never a model that good. The catalog
# ingest refuses such values up front (CATALOG_AA_SCORE_CEILING), and this
# ceiling applies the same refusal at PICK time: stale corruption from
# before the ingest guard existed (or from any future parser slip) must not
# hijack the score-DESC pick order -- that is exactly the 2026-11-24 outage
# shape, where a Time-per-Task 63.8 read as 638 handed the low/mid bands to
# one model overnight. Observed legit maxima: intelligence 65, agentic 57.2,
# coding 80.7; every AA index is a 0-100 scale, and MMMU is a percentage, so
# one shared 100 ceiling covers every metric a band reads. NaN fails the
# comparison too, which also drops non-finite rows.
BENCHMARK_SCALE_MAX = 100.0
# Evaluator labels (who actually measured a score). The catalog's AA block and
# the AA leaderboard backfill are the SAME evaluator, delivered two ways.
EVALUATOR_ARTIFICIAL_ANALYSIS = 'artificial_analysis'
EVALUATOR_HUGGINGFACE = 'huggingface_open_llm'
EVALUATOR_PLAYER = 'player'
# The data-source registry keys. The KEYS are a fixed code contract (the
# config interface); the VALUES (the actual URLs) are operator data held in the
# data_sources table, PUT via /api/data-sources with no restart -- these links
# drift over time and the code must not hard-code them.
DATA_SOURCE_KEYS = ('aa_leaderboard_url', 'hf_contents_parquet_url', 'hf_contents_source_url', 'mmmu_leaderboard_url', 'mmmu_pro_eval_url', 'frontiercode2_leaderboard_url', 'kingbench4_leaderboard_url', 'terminalbench41_leaderboard_url', 'livecodebench_leaderboard_url')
# KingBench 4 (AICodeKing's six-app coding suite) has no public
# leaderboard page -- the scores exist ONLY as prose in the video
# description. Values ride the shared 0-100 scale as points-per-60.
KINGBENCH4_MAX_POINTS = 60.0


def _get_data_source(key, default=None):
    """Current value of a benchmark data-source key, or `default` when unset.
    Reads the registry on every call (small table, hot-applied by design --
    an operator's PUT is picked up immediately, no cache to invalidate)."""
    if key not in DATA_SOURCE_KEYS:
        return default
    try:
        with _db() as conn:
            row = conn.execute('SELECT value FROM data_sources WHERE key = ?', (key,)).fetchone()
        return row[0] if row else default
    except Exception:  # noqa: BLE001 -- registry unavailable -> default (fail closed)
        return default
# How many points below the single best score on file, FOR THAT BAND'S OWN
# BENCHMARK, still counts as "good enough" to let price break the tie --
# picked for the coding band:
# Qwen3-Coder-480B (72.5%, $1.30/M) over Claude Sonnet 4.5 (77.2%, $18/M),
# a 4.7-point gap. Set with a little headroom above that exact gap. Score keeps
# its place: a meaningfully worse model does NOT win on price.
BENCHMARK_QUALITY_FLOOR_GAP = 6
# ...except the planning band, where the player is willing to spend a
# lot. Operationalized as a TIGHTER quality floor rather than "ignore
# price": the pick still has to justify itself on score, but far less
# compromise is accepted before cost breaks the tie, because every
# downstream call in a request depends on this one decomposition.


# BP-63: observed-latency speed tie-break. OpenRouter's own speed numbers
# are only consumable through request-time routing prefs (provider.sort etc.)
# -- the models catalog carries no latency field at all -- so the tank
# measures its own: every successful POST through _openrouter_chat_post
# records wall-clock duration per model slug, and the tier pick orders
# near-price qualifiers by the per-model observed median. Motivation
# (2026-10-18): two similarly priced qualifiers can differ enormously in
# real felt speed, and for agent loops wall-clock IS throughput. Boundaries
# the tie-break must never cross: the quality floor and the price rank do
# not move. Latency only reorders models already within
# TIER_SPEED_TIE_PARITY of the cheapest qualifier, and any band whose data
# is missing or under-sampled keeps the plain cheapest-first order. Which
# bands participate at all is deliberate (TIER_SPEED_BANDS below): only the
# high-frequency bands can build a median that describes the provider
# state *now*; a rare band's 5 samples accrue over days and can describe a
# transient provider event for the rest of the week, while the money at
# stake there is fractions of a cent per occurrence.
TIER_SPEED_TIE_PARITY = 0.15  # share of the cheapest qualifier's price inside which speed decides
# Bands whose qualifiers may be latency-reordered at all. low/coding are
# called constantly (every background completion and every coding task),
# so their samples arrive within minutes and the tie-break reflects the
# provider's current reality. mid/vision/high/sublow are called rarely or
# are budget-capped, so their medians go stale inside the 7-day window and
# speed-buying there trades real price caps for noise -- they keep the
# plain cheapest-first order forever (2026-10-18). Recording and the
# audit columns still cover every band, so relative latencies are learned
# for free and a future widening of this tuple is evidence-based.
TIER_SPEED_BANDS = ('low', 'coding')

# Host-count tiebreak (ELI-42, operator 2026-12-14): a band whose cheapest
# qualifier is served by exactly ONE provider dies with that provider -- the
# 2026-12-14 morning state, one flaky Straitly leg taking every coding call
# down with it. When the cheapest qualifier is single-host, a multi-host
# qualifier within TIER_HOST_PREMIUM of its price leads the walk instead:
# the band buys a redundant leg for a bounded premium. Pure reorder -- never
# adds, drops or re-scores a candidate, never pins a band to a provider,
# never moves a price ceiling or a benchmark bar. A band whose only
# qualifiers are single-host keeps plain cheapest-first.
TIER_HOST_PREMIUM = 0.25  # share of the cheapest qualifier's price a second provider leg is worth
MODEL_LATENCY_WINDOW_S = 7 * 86400    # recency window the median reads
MODEL_LATENCY_MIN_SAMPLES = 5         # below this a model has no usable speed opinion
MODEL_LATENCY_FETCH_LIMIT = 400       # most recent rows read per median query
MODEL_LATENCY_RETENTION_S = 7 * 86400  # older samples are pruned
MODEL_LATENCY_PRUNE_INTERVAL_S = 3600  # prune at most once per hour

_LAST_LATENCY_PRUNE = 0.0


def _record_model_latency(model, duration_ms):
    """Persist one successful model POST's wall-clock duration for the BP-63
    speed tie-break. Fail-open: stats collection must never break the call
    it is observing."""
    global _LAST_LATENCY_PRUNE
    if not model or not duration_ms or duration_ms <= 0:
        return
    try:
        with _db() as conn:
            conn.execute('INSERT INTO model_latency_samples (model, ts, duration_ms) VALUES (?, ?, ?)',
                         (model, time.time(), float(duration_ms)))
            now = time.time()
            if now - _LAST_LATENCY_PRUNE >= MODEL_LATENCY_PRUNE_INTERVAL_S:
                _LAST_LATENCY_PRUNE = now
                conn.execute('DELETE FROM model_latency_samples WHERE ts < ?',
                             (now - MODEL_LATENCY_RETENTION_S,))
    except Exception:  # noqa: BLE001 -- fail-open: stats never break the call
        pass


def _model_median_latency_ms(model_id, now=None):
    """Median wall-clock duration of this model's recent successful POSTs,
    or None when the model has fewer than MODEL_LATENCY_MIN_SAMPLES inside
    MODEL_LATENCY_WINDOW_S (an under-sampled model keeps the plain
    cheapest-first order instead of pretending to know its speed)."""
    if not model_id:
        return None
    try:
        now = time.time() if now is None else now
        with _db() as conn:
            rows = conn.execute(
                'SELECT duration_ms FROM model_latency_samples WHERE model = ? AND ts >= ? '
                'ORDER BY ts DESC LIMIT ?',
                (model_id, now - MODEL_LATENCY_WINDOW_S, MODEL_LATENCY_FETCH_LIMIT)).fetchall()
    except Exception:  # noqa: BLE001 -- a stats read must never break a pick
        return None
    if len(rows) < MODEL_LATENCY_MIN_SAMPLES:
        return None
    return statistics.median(float(r[0]) for r in rows)


def _model_latency_sample_count(model_id, now=None):
    """How many successful samples this model has inside the recency window
    (0 on any DB problem -- a count is only audit color, never a gate)."""
    if not model_id:
        return 0
    try:
        now = time.time() if now is None else now
        with _db() as conn:
            row = conn.execute(
                'SELECT COUNT(*) FROM model_latency_samples WHERE model = ? AND ts >= ?',
                (model_id, now - MODEL_LATENCY_WINDOW_S)).fetchone()
    except Exception:  # noqa: BLE001 -- audit color must never break a pick
        return 0
    return int(row[0]) if row else 0


def _attach_latency_audit(picked, cheapest_qual):
    """BP-63 audit payload for tier_daily_log: when a pick was latency-decided
    (the pick is a pricier qualifier inside the parity band than the cheapest
    qualifier on file), the daily row must carry the observed median and the
    sample count that grounded it -- otherwise a later review cannot tell a
    deliberate speed choice from a mistake. Stamped as ('_latencyAudit',
    (median_ms, sample_count, speed_picked)) on the picked dict; (None, None,
    False) when the pick had no usable latency data or matches cheapest-first.
    The extra key rides the in-memory pick only; model_tiers writes ignore it."""
    audit = (None, None, False)
    median = _model_median_latency_ms(picked['id'])
    if median is not None:
        speed = bool(cheapest_qual is not None
                     and cheapest_qual['id'] != picked['id']
                     and cheapest_qual['price'] < picked['price'] - 1e-9)
        audit = (round(median, 1), _model_latency_sample_count(picked['id']), speed)
    picked['_latencyAudit'] = audit
    return picked


def _speed_tie_order(qualifiers, band):
    """BP-63 reorder of price-sorted qualifiers: among models within
    TIER_SPEED_TIE_PARITY of the cheapest qualifier, models with a usable
    observed-median latency lead, fastest first (price breaks latency ties);
    models with no latency data follow them in price order, and models
    beyond the parity band keep the cheapest-first order after everyone.
    Only bands listed in TIER_SPEED_BANDS participate at all -- any other
    band (and callers with no band) gets the qualifiers back unchanged in
    price order, exactly as before the tie-break existed.
    Returns the SAME members, possibly reordered -- never adds, drops or
    re-scores anything, and short lists or lists with no latency data pass
    through unchanged. The price watch mirrors this exact order so a speed
    pick is never misread as a perpetually-available cheaper qualifier."""
    if band not in TIER_SPEED_BANDS:
        return list(qualifiers)
    if len(qualifiers) < 2:
        return list(qualifiers)
    near = [m for m in qualifiers if m['price'] <= qualifiers[0]['price'] * (1 + TIER_SPEED_TIE_PARITY)]
    if len(near) < 2:
        return list(qualifiers)
    latencies = {m['id']: _model_median_latency_ms(m['id']) for m in near}
    timed = sorted(
        (m for m in near if latencies[m['id']] is not None),
        key=lambda m: (latencies[m['id']], m['price']))
    if not timed:
        return list(qualifiers)
    return (timed
            + [m for m in near if latencies[m['id']] is None]
            + [m for m in qualifiers if m not in near])


def _host_preferred_order(qualifiers):
    """ELI-42 host tiebreak on top of the price/speed order: if the cheapest
    qualifier is served by a single provider while another qualifier within
    TIER_HOST_PREMIUM is served by two or more, the cheapest multi-host
    qualifier leads the walk. Returns the SAME members, possibly reordered;
    lists without host stamps (legacy candidates, tests) pass through
    unchanged, and a multi-host cheapest qualifier never moves."""
    if len(qualifiers) < 2:
        return list(qualifiers)
    cheapest = qualifiers[0]
    if len(cheapest.get('hosts') or []) >= 2:
        return list(qualifiers)
    limit = cheapest['price'] * (1 + TIER_HOST_PREMIUM)
    multi = [m for m in qualifiers
             if len(m.get('hosts') or []) >= 2 and m['price'] <= limit]
    if not multi:
        return list(qualifiers)
    lead = min(multi, key=lambda m: m['price'])
    return [lead] + [m for m in qualifiers if m is not lead]


def _tier_walk_order(qualifiers, band):
    """The order a band's pick actually walks: BP-63 speed reorder (parity
    anchored on the true cheapest qualifier) with the ELI-42 host tiebreak
    applied on top. ONE shared order for the pick, the re-pick walks, the
    fallback chains and the price watch, so every consumer of a band's
    qualifiers agrees on what a fresh pick would try first."""
    return _host_preferred_order(_speed_tie_order(qualifiers, band))


def get_model_benchmark_scores():
    with _db() as conn:
        rows = conn.execute(
            'SELECT model_id, benchmark, score, source_url, evaluator, checked_at FROM model_benchmark_scores'
        ).fetchall()
    return [
        {'model_id': r[0], 'benchmark': r[1], 'score': r[2], 'source_url': r[3], 'evaluator': r[4], 'checked_at': r[5]}
        for r in rows
    ]


def set_model_benchmark_score(model_id, benchmark, score, source_url, evaluator='player'):
    with _db() as conn:
        conn.execute(
            'INSERT INTO model_benchmark_scores (model_id, benchmark, score, source_url, evaluator, checked_at) VALUES (?, ?, ?, ?, ?, ?) '
            'ON CONFLICT(model_id, benchmark) DO UPDATE SET score=excluded.score, source_url=excluded.source_url, evaluator=excluded.evaluator, checked_at=excluded.checked_at',
            (model_id, benchmark, score, source_url, evaluator, time.time()),
        )


def _best_value_qualifiers_sync(candidates, scores, floor_gap=None,
                                min_score=None):
    """The candidates that clear the band's quality bar, cheapest first:
    those within `floor_gap` points of the best stored score in the pool,
    and -- when `min_score` is set -- only candidates whose own stored score
    is at or above that absolute floor. Two different failure modes, two
    different bars: the relative gap keeps a pick near the best of its pool;
    the absolute floor is the operator's rule that a tier's models HOLD an
    evaluation-score threshold -- an unscored candidate (no benchmark row at
    all) is never eligible for a floored band, which is exactly how the low
    band once landed on the cheapest unscored candidate. Pure and
    network-free -- `_best_value_pick` live-verifies down this list, and the
    price watch reuses the same list to spot a cheaper qualifier appearing
    WITHOUT paying for verify probes. Returns [] when nothing in `candidates`
    has a stored score yet."""
    if floor_gap is None:
        floor_gap = BAND_QUALITY_FLOOR_GAP.get('default',
                                               BENCHMARK_QUALITY_FLOOR_GAP)
    scored = [m for m in candidates
              if scores.get(m['id']) is not None
              and scores[m['id']] <= BENCHMARK_SCALE_MAX]
    if not scored:
        return []
    if min_score is not None:
        scored = [m for m in scored if scores[m['id']] >= min_score]
        if not scored:
            return []
    best_score = max(scores[m['id']] for m in scored)
    return sorted(
        (m for m in scored if scores[m['id']] >= best_score - floor_gap),
        key=lambda m: m['price'],
    )


async def _best_value_pick(candidates, scores, floor_gap=None, band=None,
                           min_score=None, provider=None):
    # Shared by every band (restored): score keeps its place. Among
    # candidates with a real stored score, keep only those within the band's
    # quality floor of the best score present, then take the first one on
    # the walk order that actually still works (live-verified, same as every
    # other pick here). Score guards against picking a meaningfully worse
    # model purely on price; price then breaks ties among models that pass
    # the quality bar -- with the BP-63 speed tie-break acting as the final
    # reorder inside a narrow parity of the cheapest qualifier, so the
    # cheapest-and-slowest model no longer wins a band it barely deserved on
    # price alone. The reorder only runs for bands in TIER_SPEED_BANDS;
    # band=None (and every band outside the tuple) keeps cheapest-first.
    # `provider` names the DIALING provider the candidates come from: the
    # probes must dial THAT transport (its base_url/key), not the default --
    # otherwise a Straitly candidate is "verified" against OpenRouter, which
    # does not even list it, and every band falls through to the classifier
    # fallback (fixed 2026-11-13). A candidate may carry its OWN `provider`
    # key (the refresh's cross-provider dial annotation): it wins over the
    # pool-level default.
    for candidate in _tier_walk_order(
            _best_value_qualifiers_sync(candidates, scores, floor_gap,
                                        min_score=min_score), band):
        if await asyncio.to_thread(_verify_model_works_sync, candidate['id'],
                                   candidate.get('provider') or provider):
            return candidate
    return None


# --- generic provider catalogs ----------------------------------------------
# One declarative spec per vendor + one fetch engine. A spec declares the
# vendor's catalog URL, the env var holding its API key (None = public
# catalog), and the field mapping from the vendor's shape into the
# OpenRouter shape the rest of the stack speaks (per-TOKEN float pricing
# under pricing.prompt/completion, input modalities, context_length).
# Adding a vendor is one spec entry plus a one-line named wrapper (the
# wrappers keep the name-based monkeypatch/registry contract used by tests
# and PROVIDER_CATALOGS); no vendor logic exists anywhere downstream.
_PROVIDER_CATALOG_SPECS = {
    'openrouter': {
        'url': 'https://openrouter.ai/api/v1/models',
        'key_env': None,
        'items_path': 'data',
        'price_unit': 1.0,     # already per token
        # Published purchase fee (2026-12-14): 5.5% on card credit purchases
        # ($0.80/purchase minimum); 5% on crypto -- the tank's operator buys
        # by card, and the env override below can carry any rate change.
        'purchase_fee_env': 'OPENROUTER_PURCHASE_FEE_PCT',
        'purchase_fee_default': 5.5,
        'price_input': ('pricing', 'prompt'),
        'price_output': ('pricing', 'completion'),
        'context_path': ('context_length',),
        'modalities_path': ('architecture', 'input_modalities'),
        'name_path': ('name',),
    },
    'straitly': {
        'url': 'https://api.straitly.ai/v1/models',
        'key_env': 'STRAITLY_API_KEY',
        'items_path': 'data',
        'price_unit': 1.0,
        'price_input': ('pricing', 'prompt'),
        'price_output': ('pricing', 'completion'),
        'context_path': ('context_length',),
        'modalities_path': ('architecture', 'input_modalities'),
        'name_path': ('name',),
    },
    'cheaperinference': {
        'url': 'https://api.cheaperinference.com/v1/models',
        'key_env': 'CHEAPER_INFERENCE_API_KEY',
        'items_path': 'data',
        # Their catalog carries every modality (embedding/image/video/...)
        # under one endpoint; only chat-capable rows can dial a chat
        # transport, so the rest are dropped here.
        'chat_types': ('text',),
        'price_unit': 1e-6,    # flat per-MILLION decimal strings -> per token
        'price_input': ('pricing', 'input_per_million'),
        'price_output': ('pricing', 'output_per_million'),
        'context_path': ('context_length',),
        'vision_path': ('capabilities', 'vision'),   # bool -> image modality
        'name_template': '{owned_by}/{id}',
    },
    'nous': {
        # Nous Portal (portal.nousresearch.com) — OpenAI-compatible line:
        # /v1/models echoes OpenRouter's shape (per-token decimal pricing
        # strings). Its :free variants carry zero prices, which the price
        # bucket filter already excludes (free lanes belong to free_pool).
        'url': 'https://inference-api.nousresearch.com/v1/models',
        'key_env': 'NOUS_API_KEY',
        'items_path': 'data',
        'price_unit': 1.0,
        'price_input': ('pricing', 'prompt'),
        'price_output': ('pricing', 'completion'),
        'context_path': ('context_length',),
        'modalities_path': ('architecture', 'input_modalities'),
        'name_path': ('name',),
    },
    'deeprelay': {
        # Deeprelay (api.deeprelay.ai) — OpenAI-compatible /v1/models,
        # one catalog for chat/image/video/embedding rows. Rows are FLAT
        # (no `type` field): the chat tag rides category/modality, pricing
        # is USD CENTS per 1M tokens, and `name` carries a human label.
        # Chat rows carry no vision signal, so the default text-only
        # modality applies; image/video rows cannot dial a chat transport
        # and are dropped with the rest of chat_types filtering.
        'url': 'https://api.deeprelay.ai/v1/models',
        'key_env': 'DEEPRELAY_API_KEY',
        'items_path': 'data',
        'chat_types': ('chat',),
        'type_path': ('category',),
        'price_unit': 1e-8,   # cents per MILLION tokens -> per token
        'price_input': ('pricing', 'input_per_1m_tokens_cents'),
        'price_output': ('pricing', 'output_per_1m_tokens_cents'),
        'context_path': ('context_length',),
        'name_path': ('name',),
    },
    'martllm': {
        # MartLLM (api.martllm.com) — OpenRouter-shaped /v1/models with an
        # extra `type` chat tag and a human `display_name`. pricing.prompt
        # and .completion are per-token decimals (the `unit` field is only a
        # display label: e.g. 7.95677e-7 == $0.795677/M), so the shared
        # price_unit=1.0 path applies unchanged. Rows carry the reasoning
        # flags the call layer already knows how to cap.
        'url': 'https://api.martllm.com/v1/models',
        'key_env': 'MARTLLM_API_KEY',
        'items_path': 'data',
        'chat_types': ('chat',),
        # Published purchase fee (2026-12-14): a payment processing fee of
        # 5.5% + $0.50 is added when you add credit, lower at higher ranks
        # (down to 1.9% + $0.50); the tank's tier models the percentage.
        'purchase_fee_env': 'MARTLLM_PURCHASE_FEE_PCT',
        'purchase_fee_default': 5.5,
        'price_unit': 1.0,
        'price_input': ('pricing', 'prompt'),
        'price_output': ('pricing', 'completion'),
        'context_path': ('context_length',),
        'modalities_path': ('architecture', 'input_modalities'),
        'name_path': ('display_name',),
    },
    'explabs': {
        # Experiential Labs (api.experientiallabs.ai) — OpenAI-compatible
        # /v1/models and /v1/chat/completions, both verified live
        # 2026-12-14 (325-row catalog; a :free chat POST returned 200 with
        # usage.cost 0.0). Prices ride the row top level in USD per
        # MILLION tokens (input_cost_per_million_tokens_usd), so
        # price_unit 1e-6 makes them per-token. Rows whose
        # supports_completions flag is off are decisions/transcribe/tts/
        # image/embed endpoints the chat transport cannot dial (verified
        # live: gpt-6-luna-decisions:free answers 400 "answers through
        # the Decisions API, not chat"), so they are dropped before
        # pricing via require_flag. The free plan's :free rows price 0.
        'url': 'https://api.experientiallabs.ai/v1/models',
        'key_env': 'EXPLABS_API_KEY',
        'items_path': 'data',
        'price_unit': 1e-6,
        'price_input': ('input_cost_per_million_tokens_usd',),
        'price_output': ('output_cost_per_million_tokens_usd',),
        'require_flag': ('supports_completions',),
        'context_path': ('context_window_tokens',),
        'modalities_path': ('input_modalities',),
    },
}


def _spec_dig(row, path):
    """Walk a tuple path through a nested dict; any missing hop raises
    KeyError so callers can treat malformed rows as unpriceable."""
    value = row
    for key in path:
        if not isinstance(value, dict):
            raise KeyError(key)
        value = value[key]
    return value


class _SpecNameDefaults(dict):
    """format_map defaults for name_template specs: a row missing a template
    key renders it as empty instead of raising."""

    def __missing__(self, key):
        return ''


def _fetch_provider_catalog_sync(spec):
    """Fetch one vendor's model catalog and translate it into the OpenRouter
    shape per its spec. An unconfigured provider (key_env set, key absent)
    returns [] -- it contributes nothing to the sync instead of failing the
    whole refresh (per-provider fail-open). Transport errors propagate;
    the refresh catches them per provider. Rows with unparseable pricing
    are skipped: a model the stack cannot price is a model it cannot
    value-pick."""
    headers = {}
    if spec.get('key_env'):
        key = (_load_env().get(spec['key_env']) or '').strip()
        if not key:
            return []
        headers['Authorization'] = f'Bearer {key}'
    req = urllib.request.Request(spec['url'], headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:  # nosec B310 -- spec URLs are operator-pinned in _PROVIDER_CATALOG_SPECS, never user input
        payload = json.loads(resp.read())
    rows = payload.get(spec.get('items_path', 'data')) or []
    chat_types = spec.get('chat_types')
    unit = float(spec.get('price_unit', 1.0))
    # Credit-purchase fee (operator, 2026-12-14): OpenRouter charges 5.5% on
    # card credit purchases ($0.80/purchase minimum), MartLLM 5.5% + $0.50.
    # Every dollar of served tokens cost that much more to OBTAIN, so the
    # catalog carries the effective per-token price and the tier picks
    # compare true cost -- a fee-free provider's equal-or-slightly-pricier
    # listing can be the genuinely cheaper leg. Free rows stay free
    # (0 * fee == 0). Per-call receipts and live credit balances stay at
    # vendor truth: the fee was paid when the credits were bought, not per
    # token, so accounting keeps measuring the credits account itself.
    fee_pct = float(spec.get('purchase_fee_default', 0) or 0)
    if spec.get('purchase_fee_env'):
        try:
            fee_pct = float(_load_env().get(spec['purchase_fee_env'])
                            or spec.get('purchase_fee_default', 0) or 0)
        except (TypeError, ValueError):
            pass
    fee = 1.0 + fee_pct / 100.0
    out = []
    for m in rows:
        if not isinstance(m, dict) or not m.get('id'):
            continue
        if chat_types:
            # The type tag usually rides row['type'] (cheaperinference);
            # specs may point elsewhere (deeprelay: category). A row
            # without the tag is never chat-capable.
            if 'type_path' in spec:
                try:
                    type_value = _spec_dig(m, spec['type_path'])
                except (KeyError, TypeError):
                    continue
            else:
                type_value = m.get('type')
            if type_value not in chat_types:
                continue
        if 'require_flag' in spec:
            # A vendor row may carry a capability flag the mapped transport
            # needs (explabs: supports_completions). A row without it is
            # not dialable through the mapped endpoint even when priced,
            # so it is skipped rather than ingested as a dead candidate.
            try:
                if not _spec_dig(m, spec['require_flag']):
                    continue
            except (KeyError, TypeError):
                continue
        try:
            prompt = float(_spec_dig(m, spec['price_input'])) * unit * fee
            completion = float(_spec_dig(m, spec['price_output'])) * unit * fee
        except (KeyError, TypeError, ValueError):
            continue
        if 'modalities_path' in spec:
            try:
                mods = list(_spec_dig(m, spec['modalities_path']) or ['text'])
            except (KeyError, TypeError):
                mods = ['text']
        else:
            try:
                vision = bool(_spec_dig(m, spec['vision_path']))
            except (KeyError, TypeError):
                vision = False
            mods = ['image', 'text'] if vision else ['text']
        entry = {
            'id': m['id'],
            'name': (spec['name_template'].format_map(_SpecNameDefaults(m))
                     if 'name_template' in spec else m['id']),
            'pricing': {'prompt': str(prompt), 'completion': str(completion)},
            'architecture': {'input_modalities': mods,
                             'output_modalities': ['text']},
        }
        if 'name_path' in spec:
            try:
                entry['name'] = _spec_dig(m, spec['name_path']) or m['id']
            except (KeyError, TypeError):
                pass
        if 'context_path' in spec:
            try:
                entry['context_length'] = _spec_dig(m, spec['context_path'])
            except (KeyError, TypeError):
                entry['context_length'] = None
        out.append(entry)
    return out


def _fetch_openrouter_catalog_sync():
    return _fetch_provider_catalog_sync(_PROVIDER_CATALOG_SPECS['openrouter'])


def _fetch_straitly_catalog_sync():
    """Empty list when STRAITLY_API_KEY is unset: an unconfigured provider
    contributes nothing to the sync instead of failing the whole refresh
    (fail-open lives in the engine, keyed off the spec's key_env)."""
    return _fetch_provider_catalog_sync(_PROVIDER_CATALOG_SPECS['straitly'])


def _fetch_cheaperinference_catalog_sync():
    return _fetch_provider_catalog_sync(_PROVIDER_CATALOG_SPECS['cheaperinference'])


def _fetch_nous_catalog_sync():
    """Empty list when NOUS_API_KEY is unset -- same fail-open as straitly:
    an unconfigured provider contributes nothing to the sync instead of
    failing the whole refresh (keyed off the spec's key_env)."""
    return _fetch_provider_catalog_sync(_PROVIDER_CATALOG_SPECS['nous'])


def _fetch_deeprelay_catalog_sync():
    """Empty list when DEEPRELAY_API_KEY is unset -- same per-provider
    fail-open as the rest of the registry: an unconfigured provider
    contributes nothing to the sync instead of failing the whole refresh
    (keyed off the spec's key_env)."""
    return _fetch_provider_catalog_sync(_PROVIDER_CATALOG_SPECS['deeprelay'])


def _fetch_martllm_catalog_sync():
    """Empty list when MARTLLM_API_KEY is unset -- same per-provider
    fail-open as the rest of the registry: an unconfigured provider
    contributes nothing to the sync instead of failing the whole refresh."""
    return _fetch_provider_catalog_sync(_PROVIDER_CATALOG_SPECS['martllm'])


def _fetch_explabs_catalog_sync():
    """Empty list when EXPLABS_API_KEY is unset -- same per-provider
    fail-open as the rest of the registry: an unconfigured provider
    contributes nothing to the sync instead of failing the whole refresh."""
    return _fetch_provider_catalog_sync(_PROVIDER_CATALOG_SPECS['explabs'])


def _bucket_models_by_price(models):
    buckets = {band: [] for band in MODEL_PRICE_BANDS}
    for m in models:
        # Bug: ":batch" variants (e.g. gpt-5.6-sol-pro:batch)
        # are only usable through OpenRouter's separate Batch API (24h+
        # turnaround), not real-time chat completions -- confirmed by a
        # direct call returning a 404 pointing at /api/v1/batches instead.
        # This whole system needs a synchronous reply, so these are never
        # valid candidates regardless of price.
        if ':batch' in m['id']:
            continue
        # Bug: a "mid" pick (Qwen3-30B-A3B) returned null
        # content on a completely ordinary single-turn prompt. Traced to
        # the model's own catalog entry: `reasoning: {default_enabled:
        # True}` -- it spends tokens on hidden reasoning before ever
        # producing visible output, and finish_reason was "length": with
        # this system's deliberately tight max_tokens (150 default, 600
        # cap), the reasoning alone can consume the whole budget and leave
        # nothing for an actual answer.
        #
        # The original fix for that (excluding ANY model with a `reasoning`
        # key at all) was too broad -- by late 2026 most current frontier
        # models carry a `reasoning` block even when reasoning is optional
        # and off by default (e.g. {"mandatory": False} with no
        # default_enabled), which is a completely different, harmless case:
        # nothing gets spent unless a request explicitly turns it on, which
        # this system never does. That blanket exclusion was silently
        # hiding the Claude 4.5/5 family, GPT-5.1, DeepSeek V3.2 and others
        # from every price band -- confirmed: with the old rule, the
        # "high" band's actual best-available pick was GPT-4.1 (48.6% on
        # SWE-bench Verified) while Claude Haiku 4.5, cheaper at $6 vs
        # GPT-4.1's $10/M, was invisible to Jev despite scoring 73.3% on
        # the same benchmark.
        #
        # The narrowed fix (excluding `default_enabled` too) was still too
        # broad after the call layer grew an explicit reasoning override:
        # _call_openrouter_once_sync and _post_openrouter_raw now always send
        # a `reasoning` field -- disabled for every tier that doesn't read
        # reasoning output, capped at half the request budget for the tiers
        # that do -- so a default_enabled model can no longer burn the whole
        # budget on hidden reasoning; the override is the explicit switch the
        # old incident lacked. That made DeepSeek V4 Flash Vision (and the
        # Claude 4.5/5 family, GPT-5.1, etc.) needlessly invisible again --
        # a real cost: the vision band couldn't even consider a 76.7-MMMU
        # model at $0.86/M.
        #
        # Mandatory reasoning is admissible too, as of the z-ai/glm-5.3-flash
        # finding: the catalog flags it `reasoning: {mandatory: true,
        # default_effort: "max"}` and it beats the then-coding tier on every
        # benchmark at half the price, but it never entered a pool. The old
        # exclusion was too blunt -- a mandatory model rejects
        # reasoning={'enabled': False} with a 400, but answers fine at any
        # budget when reasoning is CAPPED (the exact shape the tier-aware
        # override already sends), and _openrouter_chat_post recovers that
        # 400 with the capped retry. Pool admission is therefore safe: the
        # live verification probe is the real gate, and a mandatory model
        # that cannot answer within its budget still fails verify and is
        # skipped -- exactly what kept the broken picks out before.
        arch = m.get('architecture') or {}
        arch = m.get('architecture') or {}
        if 'text' not in (arch.get('output_modalities') or []) or 'text' not in (arch.get('input_modalities') or []):
            continue
        try:
            prompt_price = float(m['pricing']['prompt'])
            completion_price = float(m['pricing']['completion'])
        except (KeyError, TypeError, ValueError):
            continue
        if prompt_price <= 0 or completion_price <= 0:
            continue  # exclude free tier -- often rate-limited/unreliable for a think tank that needs to run reliably
        price_per_m = (prompt_price + completion_price) * 1_000_000
        for band, (lo, hi) in MODEL_PRICE_BANDS.items():
            if lo <= price_per_m < hi:
                # `provider` rides the candidate when the refresh annotated it
                # with a cheaper cross-provider dial listing (None on legacy
                # callers: the pick provider's own transport).
                buckets[band].append({'id': m['id'], 'name': m.get('name', m['id']), 'price': price_per_m,
                                      'provider': m.get('_dial_provider')})
                break
    for band in buckets:
        buckets[band].sort(key=lambda x: x['price'])
    return buckets


# Bug: the old probe asked for max_tokens=5, which any
# model that does hidden reasoning before answering will fail by
# construction -- it spends the whole budget thinking and returns
# content: None with a perfectly successful HTTP 200. Confirmed against
# deepseek-v4-pro-0813, which fails at 5 tokens and answers normally at a
# realistic budget. 64 was still too tight for the next class of model:
# z-ai/glm-5.3-flash (mandatory reasoning, default_effort "max") ran its
# hidden chain past 300 tokens in most probes and returned content: None
# even with reasoning capped at 32 -- the provider enforces the reasoning
# cap only intermittently at tiny budgets. 512 gives the chain room to
# finish and the answer room to appear, at trivial probe cost.
MODEL_VERIFY_MAX_TOKENS = 512
# And a transient failure must not be cached as a permanent verdict. Also
# Deepseek-v4-flash verified fine three times, failed once
# mid-refresh (a blip/rate-limit), and that single failure silently
# downgraded the whole 'low' band for the rest of the session, because
# the fallback result is what gets written to model_tiers. One retry is
# enough to tell "genuinely not served" from "unlucky moment."
MODEL_VERIFY_ATTEMPTS = 2


def _verify_model_works_sync(model_id, provider=None):
    # Catalog metadata alone can't catch this -- a model can be listed
    # with valid pricing and architecture yet have zero actual serving
    # endpoints behind it right now (confirmed: openai/gpt-5.2-chat
    # 404'd with "No endpoints found" despite a perfectly normal-looking
    # catalog entry). A real test call is the only real authority, same
    # lesson as Jev's own routing earlier in.
    # `provider` names a non-default DIALING provider: a candidate from
    # that provider's catalog must be probed through ITS transport, not the
    # default -- the refresh verifies picks before any tier row exists, so
    # slug-based provider resolution cannot see the dialing vendor yet.
    for attempt in range(MODEL_VERIFY_ATTEMPTS):
        try:
            data = _call_openrouter_sync(model_id, [{'role': 'user', 'content': 'hi'}],
                                         MODEL_VERIFY_MAX_TOKENS,
                                         provider_name=provider)
            content = data['choices'][0]['message']['content']
            if content and content.strip():
                # Housekeeping spend is real spend: the daily tier-refresh
                # probes hit the live API, so they must accrue like every
                # other model call -- otherwise the cap and the Bank would
                # undercount the "just existing" cost of these probes.
                _accrue_spend('__model_verify__', ((data or {}).get('usage') or {}).get('cost', 0.0))
                return True
        except Exception:
            pass
        if attempt + 1 < MODEL_VERIFY_ATTEMPTS:
            time.sleep(1)  # a blip and a rate-limit both clear on their own; a dead model won't
    return False


def _verify_decision_model_works_sync(model_id):
    """Decision-model-aware sibling of _verify_model_works_sync. Jev-class
    slugs are TYPED decisions models: they answer only on /api/alpha/decisions
    and REJECT /v1/chat/completions outright ("use the decisions endpoint
    instead"), so a chat-completions probe would call a healthy Jev 'dead'
    and the daily auto-failover would wrongly replace it. Probes the real
    decisions wire format instead: a one-question multiple-choice call that
    must come back with a parseable answer, not an error."""
    if '://' in model_id:
        # Loopback/standby (Colab/Laya) entries can't be probed from here --
        # they only answer while the CLI forward is up, which is not what this
        # check is for. Treat them as reachable-by-construction (failover
        # already handles them) so the daily loop never 'fixes' the chain by
        # dropping them.
        return True
    if _cheaper_decision_slug(model_id):
        # Cheaper Inference decisions slug ('@cheaperinference:jev-1.14.0'):
        # probe its OWN typed transport -- the OpenRouter probe below would
        # 400 on a foreign slug and wrongly call a healthy provider dead
        # (2026-11-17), which would let the auto-failover clobber the chain.
        for attempt in range(MODEL_VERIFY_ATTEMPTS):
            try:
                data = _call_cheaper_decision_sync(model_id, {'messages': [], 'signals': {}},
                                                   {'choice': {'type': 'choice',
                                                               'instructions': 'Reply with one of the given options.',
                                                               'criteria': {'a': 'first option', 'b': 'second option'}}})
                if data.get('answers', {}).get('choice', {}).get('choice'):
                    # Same accrual rule as the other probes: a real API call,
                    # so its cost belongs in the ledger -- never silently free.
                    _accrue_spend('__model_verify__', ((data or {}).get('usage') or {}).get('cost', 0.0))
                    return True
            except Exception:
                pass
            if attempt + 1 < MODEL_VERIFY_ATTEMPTS:
                time.sleep(1)
        return False
    for attempt in range(MODEL_VERIFY_ATTEMPTS):
        try:
            req = _decision_request(model_id, {'messages': [], 'signals': {}},
                                    {'choice': {'type': 'choice',
                                                'instructions': 'Reply with one of the given options.',
                                                'criteria': {'a': 'first option', 'b': 'second option'}}})
            data = json.loads(_urlopen_with_resilience(req, timeout=30))
            if data.get('answers', {}).get('choice', {}).get('choice'):
                # Same accrual rule as the chat probe above: a real API call,
                # so its cost belongs in the ledger (visible in the Bank,
                # counted against the monthly cap) -- never silently free.
                _accrue_spend('__model_verify__', ((data or {}).get('usage') or {}).get('cost', 0.0))
                return True
        except Exception:
            pass
        if attempt + 1 < MODEL_VERIFY_ATTEMPTS:
            time.sleep(1)
    return False


def _apply_band_price_ceiling(band, candidate_pool):
    """The high, coding, vision and sublow tiers carry a per-model PRICE
    CEILING: the refresh only presents candidates at or below the matching
    *_TIER_MAX_PRICE_USD constant. A model over the ceiling is never offered,
    even if it tops the score table -- price is a hard bound for these
    tiers, not a tiebreak. For sublow the ceiling IS the band (see
    SUBLOW_TIER_MAX_PRICE_USD). Every other band passes through unchanged.

    2026-12-26: some pinned-provider listings carry no price field at all
    (funded free rows, provider-direct entries). The KeyError killed the
    whole price-watch cycle every run. A missing price reads as 0.0 -- the
    same convention the funded-pool sort key below uses
    (float(m.get('price') or 0)) -- and a NON-NUMERIC price fails closed."""
    def _price(m):
        raw = m.get('price') if isinstance(m, dict) else None
        try:
            return float(raw if raw is not None else 0)
        except (TypeError, ValueError):
            return float('inf')
    if band == 'high' and HIGH_TIER_MAX_PRICE_USD:
        return [m for m in candidate_pool if _price(m) <= HIGH_TIER_MAX_PRICE_USD]
    if band == 'coding' and CODING_TIER_MAX_PRICE_USD:
        return [m for m in candidate_pool if _price(m) <= CODING_TIER_MAX_PRICE_USD]
    if band == 'vision' and VISION_TIER_MAX_PRICE_USD:
        return [m for m in candidate_pool if _price(m) <= VISION_TIER_MAX_PRICE_USD]
    if band == 'sublow' and SUBLOW_TIER_MAX_PRICE_USD:
        return [m for m in candidate_pool if _price(m) <= SUBLOW_TIER_MAX_PRICE_USD]
    return candidate_pool


def _band_candidate_pools(models):
    """{band: candidate_pool} for every band refresh_model_tiers picks for --
    the cost bands (low/mid/high/coding/sublow) plus 'vision'. Applies the SAME
    rules the refresh does: capability bands (coding/high/sublow) search every
    price bucket because a price bracket says nothing about whether a model can
    code or decompose a goal; every band then gets its price ceiling; vision
    additionally requires real image input. Extracted so the price watch can
    reason about the SAME pools the pick uses, without duplicating the logic
    and drifting from it."""
    buckets = _bucket_models_by_price(models)
    pools = {}
    for band in MODEL_BAND_PURPOSE:
        capability_band = band in ('coding', 'high', 'sublow')
        pool = [m for bp in buckets.values() for m in bp] if capability_band else buckets.get(band, [])
        pools[band] = _apply_band_price_ceiling(band, pool)
    vision = []
    for m in models:
        if ':batch' in m['id']:
            continue
        arch = m.get('architecture') or {}
        if 'image' not in (arch.get('input_modalities') or []) or 'text' not in (arch.get('output_modalities') or []):
            continue
        reasoning_info = m.get('reasoning')
        if reasoning_info and reasoning_info.get('mandatory'):
            continue
        try:
            p, c = float(m['pricing']['prompt']), float(m['pricing']['completion'])
        except (KeyError, TypeError, ValueError):
            continue
        if p <= 0 or c <= 0:
            continue
        vision.append({'id': m['id'], 'name': m.get('name', m['id']), 'price': (p + c) * 1_000_000,
                       'provider': m.get('_dial_provider')})
    pools['vision'] = _apply_band_price_ceiling('vision', vision)
    return pools


def _ingest_catalog_benchmarks(models):
    """Auto-ingest the OpenRouter catalog's own capability indices into
    model_benchmark_scores on every sync -- this is what keeps the benchmark
    table fresh as models appear and as scores update, without the player
    hand-entering research for every new model. Upserts (never deletes) rows
    keyed (model_id, benchmark); a model's rows are then retired by the same
    removal purge that drops models gone from the catalog (checked_at goes
    stale, the purge deletes it -- so a deleted OpenRouter model's scores
    die with it, exactly like the catalog row).

    Only the Artificial Analysis indices are ingested: they're the catalog's
    general capability signals the bands actually consume (see BAND_BENCHMARK).
    The catalog's other benchmark block (design_arena) is visual-GENERATION
    elo that no band uses, so it is not stored. Player-entered scores under
    OTHER benchmark names (MMLU, SWE-bench Verified, Humanity's Last Exam,
    MMMU) are separate rows and are never touched here."""
    now = time.time()
    written = 0
    with _db() as conn:
        for m in models:
            aa = (m.get('benchmarks') or {}).get('artificial_analysis')
            if not isinstance(aa, dict):
                continue
            for metric in CATALOG_ARTIFICIAL_ANALYSIS_METRICS:
                value = aa.get(metric)
                if not isinstance(value, (int, float)):
                    continue
                if float(value) > CATALOG_AA_SCORE_CEILING:
                    continue
                conn.execute(
                    'INSERT INTO model_benchmark_scores (model_id, benchmark, score, source_url, evaluator, checked_at) '
                    'VALUES (?, ?, ?, ?, ?, ?) '
                    'ON CONFLICT(model_id, benchmark) DO UPDATE SET '
                    'score=excluded.score, source_url=excluded.source_url, evaluator=excluded.evaluator, checked_at=excluded.checked_at',
                    (m['id'], metric, float(value), CATALOG_BENCHMARK_SOURCE_URL + m['id'],
                     'artificial_analysis', now),
                )
                written += 1
    return written


def _benchmark_name_tokens(name):
    """Normalize a model display name into a token set for fuzzy matching
    between the catalog ('OpenAI: GPT-6 Luna Pro') and an evaluator's own
    names ('GPT-6 Luna (max)', 'meta-llama/llama-3.1-70b-instruct').
    Parentheticals are reasoning-effort variants, not model identity, so they
    are dropped; every other run of non-alphanumerics is a SEPARATOR (a dash,
    dot or slash in a hub id must not glue tokens like '70b' and 'instruct'
    into '70binstruct'), and the vendor prefix and punctuation collapse."""
    name = re.sub(r'\(.*?\)', '', (name or '').lower())
    name = re.sub(r'[^a-z0-9]+', ' ', name)
    return set(name.split())


def _aa_leaderboard_scores(html):
    """Parse the Artificial Analysis LLM leaderboard page into
    {display_name: intelligence_index}. Tolerates the '*' flags and the
    non-numeric cells that mark models AA has not indexed. The score lives
    in the SECOND column (cells[1], 'Artificial Analysis Intelligence
    Index'); cells[3] is 'Time per Task Minutes', and reading it instead
    dot-strips latency like 63.8 into 638, which hijacked the score-DESC
    rank (2026-11-24: solar-pro4 landed 638 and won the low/mid picks)."""
    out = {}
    for row in re.findall(r'<tr[^>]*>(.*?)</tr>', html, re.S):
        cells = [' '.join(re.sub(r'<[^>]+>', ' ', c).split())
                 for c in re.findall(r'<t[dh][^>]*>(.*?)</t[dh]>', row, re.S)]
        if len(cells) >= 2 and cells[0]:
            index = cells[1].replace('*', '').strip()
            try:
                out[cells[0]] = float(index)
            except ValueError:
                continue
    return out


def _match_aa_score(model_name, aa_scores, min_overlap=0.6):
    """Fuzzy-match a catalog model name against AA's display names. The score
    is the shared-token fraction of the SMALLER token set, so 'GPT-6 Luna Pro'
    matches 'GPT-6 Luna (max)' (3/3) but not 'GPT-6 Luna (low)' with less
    overlap than a different model's. The shared tokens must include at
    least one WORD token: an overlap made entirely of version digits
    ('GLM 5.2' vs 'Claude Fable 5.2' -> {5, 2}) is never a model-identity
    match, just two models that shipped in the same year. When several AA
    variants tie, prefer the 'max' / 'default fallback' variant -- the same
    variant the OpenRouter catalog resolves for its own AA block. Returns
    None when nothing clears the overlap bar."""
    nt = _benchmark_name_tokens(model_name)
    if not nt:
        return None
    _version_atom = re.compile(r'\d+(?:[.-]\d+)*')
    candidates = []
    for key, value in aa_scores.items():
        at = _benchmark_name_tokens(key)
        inter = nt & at
        if not inter:
            continue
        if not any(not _version_atom.fullmatch(t) for t in inter):
            continue
        candidates.append((len(inter) / min(len(nt), len(at)), key, value))
    if not candidates:
        return None
    best_score = max(c[0] for c in candidates)
    if best_score < min_overlap:
        return None
    best = [c for c in candidates if c[0] == best_score]
    best.sort(key=lambda c: 0 if ('max' in c[1].lower() or 'default fallback' in c[1].lower()) else 1)
    return best[0][2]


def _ingest_aa_leaderboard(models):
    """Backfill intelligence_index for catalog models the OpenRouter catalog
    carries no AA data for (their entry has no artificial_analysis block),
    straight from Artificial Analysis's public LLM leaderboard. The leaderboard
    page is the same source the catalog's AA block comes from, with wider
    coverage, and it is publicly scrapeable (the login wall is on the /models
    charts page, not /leaderboards/models). Backfill-only: INSERT OR IGNORE, so
    an already-resolved catalog value is never disputed. A model AA never
    evaluated (e.g. legacy 2024 open-weights) simply gets no row -- there is no
    number to import. Returns the number of new rows."""
    url = _get_data_source('aa_leaderboard_url')
    if not url:
        print('[model-tiers] data source aa_leaderboard_url unset -- skipping AA leaderboard backfill', flush=True)
        return 0
    import urllib.request as _ur
    try:
        with _ur.urlopen(url, timeout=20) as resp:  # nosec B310 -- URL comes from the operator registry, not user input
            html = resp.read().decode('utf-8', 'ignore')
    except Exception:
        return 0
    aa_scores = _aa_leaderboard_scores(html)
    if not aa_scores:
        return 0
    now = time.time()
    added = 0
    with _db() as conn:
        for m in models:
            mid = m['id']
            have = conn.execute(
                'SELECT 1 FROM model_benchmark_scores WHERE model_id=? AND benchmark=?',
                (mid, 'intelligence_index'),
            ).fetchone()
            if have:
                continue
            value = _match_aa_score(m.get('name') or mid, aa_scores)
            if value is None:
                continue
            cur = conn.execute(
                'INSERT OR IGNORE INTO model_benchmark_scores (model_id, benchmark, score, source_url, evaluator, checked_at) '
                'VALUES (?, ?, ?, ?, ?, ?)',
                (mid, 'intelligence_index', value, url, EVALUATOR_ARTIFICIAL_ANALYSIS, now),
            )
            if cur.rowcount:
                added += 1
    return added


def _mmmu_leaderboard_scores(html):
    """Parse the MMMU leaderboard table into {display_name: mmmu}. The page
    (pricepertoken.com/leaderboards/benchmark/mmmu, data sourced from
    Artificial Analysis) is a six-column table: provider, model, input $/M,
    output $/M, MMMU, actions. The '-' cells mark models AA has not measured
    on MMMU and are skipped, as is the header row."""
    out = {}
    for row in re.findall(r'<tr[^>]*>(.*?)</tr>', html, re.S):
        cells = [' '.join(re.sub(r'<[^>]+>', ' ', c).split())
                 for c in re.findall(r'<t[dh][^>]*>(.*?)</t[dh]>', row, re.S)]
        if len(cells) < 5 or not cells[1]:
            continue
        try:
            out[cells[1]] = float(cells[4])
        except ValueError:
            continue
    return out


def _ingest_mmmu_leaderboard(models):
    """Backfill MMMU (vision) scores from the operator-registered MMMU
    leaderboard URL -- the only benchmark the OpenRouter catalog and the AA
    leaderboard carry no data for, and exactly why the vision band kept
    resolving to a stale classifier placeholder instead of a score-grounded
    pick. Mirrors the AA leaderboard backfill: INSERT OR IGNORE, so an
    already-resolved score (player-entered, or an earlier backfill) is never
    disputed. Matches by the same fuzzy display-name tokens as the AA
    backfill. Returns the number of new rows.

    2026-11-25: the registered source (pricepertoken.com) 403s behind
    Cloudflare even with a browser UA. When the registered page yields
    nothing (403 OR an empty parse -- the page moved its data into an
    embedded payload), fall back to Artificial Analysis's own MMMU-Pro
    evaluation page, whose embedded flight payload still publishes per-model
    MMMU-Pro scores. MMMU-Pro is the stricter variant of the same benchmark
    family; the vision band only consumes it as its primary metric, and a
    consistent source beats a stale classifier placeholder."""
    url = _get_data_source('mmmu_leaderboard_url')
    if not url:
        print('[model-tiers] data source mmmu_leaderboard_url unset -- skipping MMMU backfill', flush=True)
        return 0
    added = _ingest_mmmu_table_page(models, url)
    if added:
        return added
    fallback_url = _get_data_source('mmmu_pro_eval_url')
    if fallback_url and fallback_url != url:
        added = _ingest_aa_eval_page(models, 'MMMU', 'mmmuPro', fallback_url)
        if added:
            print(f'[model-tiers] MMMU: registered page unusable, {added} rows from the AA MMMU-Pro page', flush=True)
    return added


def _ingest_mmmu_table_page(models, url):
    """The ORIGINAL MMMU backfill: parse the registered leaderboard's HTML
    table (provider, model, input $/M, output $/M, MMMU, actions). Returns
    the number of new rows; an unreachable page or an empty parse returns 0
    so the caller can fall back to the AA MMMU-Pro page."""
    import urllib.request as _ur
    try:
        # The leaderboard blocks plain urllib with a 403 -- send a browser
        # User-Agent or the daily MMMU backfill silently ingests nothing and
        # the vision band falls back to a classification guess instead of a
        # score-grounded pick.
        _req = _ur.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36'})
        with _ur.urlopen(_req, timeout=20) as resp:  # nosec B310 -- URL comes from the operator registry, not user input
            html = resp.read().decode('utf-8', 'ignore')
    except Exception:
        return 0
    mmmu_scores = _mmmu_leaderboard_scores(html)
    if not mmmu_scores:
        return 0
    now = time.time()
    added = 0
    with _db() as conn:
        for m in models:
            mid = m['id']
            have = conn.execute(
                'SELECT 1 FROM model_benchmark_scores WHERE model_id=? AND benchmark=?',
                (mid, 'MMMU'),
            ).fetchone()
            if have:
                continue
            value = _match_aa_score(m.get('name') or mid, mmmu_scores)
            if value is None:
                continue
            cur = conn.execute(
                'INSERT OR IGNORE INTO model_benchmark_scores (model_id, benchmark, score, source_url, evaluator, checked_at) '
                'VALUES (?, ?, ?, ?, ?, ?)',
                (mid, 'MMMU', value, url, EVALUATOR_ARTIFICIAL_ANALYSIS, now),
            )
            if cur.rowcount:
                added += 1
    return added


def _aa_eval_scores(html, metric_key):
    """Pull {slug: (display, value*100)} out of an Artificial Analysis
    evaluation page's embedded flight payload (2026-11-25). AA moved the
    per-model numbers into the Next.js flight payload as camelCase metric
    keys (`mmmuPro`, `frontierCode20` -- 0-1 fractions); the public table
    markup the earlier scrapers read is gone, which is exactly why the MMMU
    backfill started returning zero rows. Attribution walks back to the
    nearest model identity (`slug`/`name`/`shortName` triple) -- the flight
    emits identity and metrics adjacently per model -- and the 0-1
    fractions are scaled by 100 onto the platform's shared 0-100 scale
    (values beyond BENCHMARK_SCALE_MAX, and NaN, are refused)."""
    out = {}
    for m in re.finditer(r'\\"' + re.escape(metric_key) + r'\\":([0-9.eE+]+)', html):
        seg = html[max(0, m.start() - 60000):m.start()]
        ident = re.findall(
            r'\\"slug\\":\\"([a-z0-9./\-]+)\\",\\"name\\":\\"([^"\\]+)\\",\\"shortName\\":', seg)
        if not ident:
            continue
        slug, display = ident[-1]
        try:
            value = float(m.group(1)) * 100.0
        except ValueError:
            continue
        if value != value or value > BENCHMARK_SCALE_MAX:  # NaN or out of scale
            continue
        if slug not in out:  # nearest-identity wins; first read per slug stands
            out[slug] = (display, value)
    return out


def _match_aa_eval_row(model_name, aa_scores):
    """Match a catalog model against one AA evaluation page's rows. Same
    token overlap as _match_aa_score (the rows are AA display names too),
    with two extra bars. One: a catalog name carrying a VERSION token the
    AA name lacks never matches -- a plain overlap match let 'GPT-6.1 Terra'
    inherit 'gpt-4.1''s score (2026-11-25), and a mismatch across a version
    line is worse than no score at all. Version tokens are read as
    CANONICAL dotted/dashed atoms ('6.1' == '6-1' -- AA slugs dash their
    versions, catalog ids dot them: glm-5-3 vs glm-5.3 never matched until
    2026-11-29) so '6.1' does not collide with '6'+'1'. Two: the shared
    tokens must include at least one WORD token -- an overlap made entirely
    of version digits ('GLM 5.2' vs 'Claude Fable 5.2' -> {5, 2}) is two
    models that shipped the same year, not one model."""
    _version_atom = re.compile(r'\d+(?:[.-]\d+)*')

    def version_sig(name):
        return {v.replace('-', '.')
                for v in _version_atom.findall((name or '').lower())}

    nt = _benchmark_name_tokens(model_name)
    if not nt:
        return None
    model_versions = version_sig(model_name)
    candidates = []
    for slug, (display, value) in aa_scores.items():
        at = _benchmark_name_tokens(display)
        inter = nt & at
        if not inter:
            continue
        if not any(not _version_atom.fullmatch(t) for t in inter):
            continue
        if version_sig(slug) and model_versions and not (version_sig(slug) & model_versions):
            continue
        overlap = len(inter) / min(len(nt), len(at))
        if overlap < 0.6:
            continue
        candidates.append((round(overlap, 4), len(at), display, value))
    if not candidates:
        return None
    candidates.sort(key=lambda c: (-c[0], -c[1], c[2]))
    return candidates[0][3]


def _ingest_aa_eval_page(models, benchmark_name, metric_key, url):
    """Shared ingest for AA evaluation pages (`mmmu-pro`, `frontiercode-2-0`):
    pull {slug: (display, score*100)} from the page's embedded flight
    payload and backfill rows for not-yet-scored catalog models --
    INSERT OR IGNORE, so an already-resolved score (player-entered, or an
    earlier backfill) is never disputed. Matching goes through
    _match_aa_eval_row (the AA display-name tokens plus a version-token
    guard). Returns the number of new rows."""
    import urllib.request as _ur
    try:
        _req = _ur.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36'})
        with _ur.urlopen(_req, timeout=20) as resp:  # nosec B310 -- URL comes from the operator registry, not user input
            page = resp.read().decode('utf-8', 'ignore')
    except Exception:
        return 0
    aa_scores = _aa_eval_scores(page, metric_key)
    if not aa_scores:
        # 2026-12-13 payload redesign: AA evaluation pages moved the
        # per-model result into a GENERIC `"score"` field (0-1) inside each
        # initialModels record -- the metric-specific camelCase key
        # (`frontierCode20`) the original scraper read is gone, so every
        # metric-keyed scrape started returning zero rows and the coding
        # band's scores silently froze. The scored records still carry the
        # `slug/name/shortName` identity triple adjacently, so the same
        # nearest-identity walk works; fall back to the generic field so
        # every AA evaluation page (frontiercode, terminalbench, livecode)
        # ingests through this one parser.
        aa_scores = _aa_eval_scores(page, 'score')
    if not aa_scores:
        return 0
    now = time.time()
    added = 0
    with _db() as conn:
        for m in models:
            mid = m['id']
            have = conn.execute(
                'SELECT 1 FROM model_benchmark_scores WHERE model_id=? AND benchmark=?',
                (mid, benchmark_name),
            ).fetchone()
            if have:
                continue
            value = _match_aa_eval_row(m.get('name') or mid, aa_scores)
            if value is None:
                continue
            cur = conn.execute(
                'INSERT OR IGNORE INTO model_benchmark_scores (model_id, benchmark, score, source_url, evaluator, checked_at) '
                'VALUES (?, ?, ?, ?, ?, ?)',
                (mid, benchmark_name, value, url, EVALUATOR_ARTIFICIAL_ANALYSIS, now),
            )
            if cur.rowcount:
                added += 1
    return added


def _ingest_frontiercode2_leaderboard(models):
    """Coding-band supply (operator request, 2026-11-25): the catalog's AA
    block carries coding_index only as `null` everywhere and NO registered
    source fed `coding_index` at all -- the coding band could only ride its
    intelligence_index fallback. Artificial Analysis's FrontierCode 2.0
    evaluation page (their implementation of Cognition's FrontierCode 2.0,
    an agentic coding benchmark graded on whether a maintainer would merge
    the change) publishes per-model scores inside the same embedded flight
    payload the MMMU numbers moved into, and it covers the CURRENT catalog
    (28 models including the cheap tier the coding band picks from -- the
    2025-era aider leaderboard covers none of them). Rows land under the
    `coding_index` benchmark name: the band's OWN primary metric, so no
    BAND_BENCHMARK or model_bands.json change is needed and existing
    intelligence_index-backed picks keep working as the chain's fallback.
    Values ride the shared 0-100 scale (the 0-1 fractions are scaled by
    100). The operator registers the page URL under
    `frontiercode2_leaderboard_url`; an unset key skips with a log line
    like every other source."""
    url = _get_data_source('frontiercode2_leaderboard_url')
    if not url:
        print('[model-tiers] data source frontiercode2_leaderboard_url unset -- skipping FrontierCode 2.0 backfill', flush=True)
        return 0
    return _ingest_aa_eval_page(models, 'coding_index', 'frontierCode20', url)


def _ingest_terminalbench41_leaderboard(models):
    """Coding-band supply widening (operator request, 2026-12-13): the coding
    band hung on ONE benchmark (FrontierCode-AA 2.0 -- Cognition's
    maintainer-merge bar, the most exclusive coding eval AA publishes), so
    strong mid-price coders that score modestly there (GLM-5.3-Flash: 21.6
    vs the 25 absolute floor) were locked out of the tier entirely. AA's
    own Coding Agent Index v2.1 is the equal-weight average of THREE
    evaluations; ingest the second one -- Terminal-Bench 4.1 (66 agentic
    terminal tasks, pass@1, broader capability surface) -- as its own
    `terminal_bench_4_1` benchmark name. The parser is the shared
    `_ingest_aa_eval_page` with the generic-`score` fallback (2026-12-13).
    The operator registers the page URL under
    `terminalbench41_leaderboard_url`; an unset key skips with a log line."""
    url = _get_data_source('terminalbench41_leaderboard_url')
    if not url:
        print('[model-tiers] data source terminalbench41_leaderboard_url unset -- skipping Terminal-Bench 4.1 backfill', flush=True)
        return 0
    return _ingest_aa_eval_page(models, 'terminal_bench_4_1', 'score', url)


def _ingest_livecodebench_leaderboard(models):
    """Coding-band supply widening (2026-12-13, same operator request):
    LiveCodeBench -- competitive-programming style problems refreshed over
    time, the broadest coding coverage AA publishes for new models. Third
    link in the widened chain: a model the first two evaluations never
    scored can still qualify on this one. Benchmark name `livecodebench`;
    operator key `livecodebench_leaderboard_url`; unset skips with a log
    line like every other source."""
    url = _get_data_source('livecodebench_leaderboard_url')
    if not url:
        print('[model-tiers] data source livecodebench_leaderboard_url unset -- skipping LiveCodeBench backfill', flush=True)
        return 0
    return _ingest_aa_eval_page(models, 'livecodebench', 'score', url)


def _kingbench4_parse_scores(text):
    """Parse model scores out of the KingBench 4 video description prose
    (AICodeKing publishes the ranking ONLY there -- no leaderboard page).
    Three observed sentence shapes, all already html-unescaped text:
      headline   'GLM-5.4 scores 33.2 out of 60 at Max effort'
      takeaway   'GLM-5.4 scores 33.2 out of 60 (55.3%) at Max effort'
      beats list 'beating Kimi K3.1 Pro (32.2), ... GPT-6.1 Sol (33.0)'
      ranks list 'Claude Fable 5.2 at 42.0, ... GPT-6.2 Astra at 33.6'
    Returns {display_name: points_out_of_60}. Names carrying an effort
    adjective are tier words about HOW a model was run, not which model,
    so they are never treated as the model identity. Scores above the
    60-point ceiling are refused (parser slip, not a model)."""
    out = {}
    tier_words = {'low', 'medium', 'high', 'max', 'effort', 'tier', 'efforts'}
    prose_words = {'that', 'is', 'a', 'an', 'the', 'over', 'jump', 'point',
                   'and', 'of', 'on', 'in', 'for', 'with', 'to', 'vs', 'de'}
    def _clean(name):
        """The 'at'/'(paren)' patterns capture backwards from the number, so
        prose can glue onto the model name ('That is a 5.7-point jump over
        GLM-5.3'). A model name never starts with a function word or a
        bare number phrase: drop leading prose/numeric tokens entirely."""
        toks = name.split(' ')
        while toks and (toks[0].lower() in prose_words
                        or re.fullmatch(r'[0-9.]+[a-z-]*', toks[0])):
            toks = toks[1:]
        return ' '.join(toks).strip(' ,;.:-')
    def _add(name, points):
        name = _clean(name.strip(' ,;.:-'))
        if not name:
            return
        tokens = {t.lower() for t in re.findall(r'[A-Za-z0-9.]+', name)}
        if tokens & tier_words:
            return
        try:
            value = float(points)
        except ValueError:
            return
        if not (0 < value <= KINGBENCH4_MAX_POINTS):
            return
        if name not in out or value > out[name]:  # same name twice: keep the best reading
            out[name] = value
    for m in re.finditer(
            r'([A-Z][A-Za-z0-9.\- ]+?)\s+(?:\([^()]*\)\s+)?scores\s+([0-9.]+)\s+out of\s+60', text):
        _add(m.group(1), m.group(2))
    for m in re.finditer(r'\b([A-Z][A-Za-z0-9.\- ]{2,60}?)\s+at\s+([0-9]+(?:\.[0-9]+)?)\b', text):
        _add(m.group(1), m.group(2))
    for m in re.finditer(r'\b([A-Z][A-Za-z0-9.\- ]{2,60}?)\s+\(([0-9]+(?:\.[0-9]+)?)\)', text):
        _add(m.group(1), m.group(2))
    return out


def _match_kingbench4_row(model_name, kb_scores):
    """Match a catalog model against KingBench 4 display names. Stricter than
    _match_aa_eval_row, because the source is prose that names ONE specific
    model per line and usually only the flagship of a family. Four bars: the
    version atoms must be an exact set match ('5.4' only ever matches '5.4');
    the vendor prefix (everything before '/') is dropped, so
    'anthropic/claude-haiku-5.5' matches 'Haiku 5.5'; every word token of the
    catalog id must appear in the display name, so a sibling variant the prose
    never named (gemini-4-carbon against 'Gemini 4 Neon') inherits nothing;
    and a catalog id with a variant word the display name lacks ('5.3-flash'
    against 'GLM-5.3', '5.2-sol-pro' against 'GPT-6.2 Sol') is a different
    build of the same version, also refused."""
    import re as _re
    name = (model_name or '').lower()
    if '/' in name:
        bare = name.split('/')[-1]
    elif ': ' in name:
        bare = name.split(': ', 1)[1]
    else:
        bare = name
    bare = bare.strip()

    def _word_parts(text):
        parts = _re.split(r'[\s/:_\-]+', text.strip())
        return [p for p in parts if p]

    def _is_version_atom(p):
        return bool(_re.fullmatch(r'\d+(?:\.\d+)*', p))

    def _attempt(text, brand_optional=False):
        versions = {v.replace('-', '.') for v in _re.findall(r'\d+(?:[.-]\d+)*', text)}
        words = {t for t in _benchmark_name_tokens(text)
                 if not _re.fullmatch(r'\d+(?:[.-]\d+)*', t)}
        best = None
        for display, value in kb_scores.items():
            disp_versions = {v.replace('-', '.')
                             for v in _re.findall(r'\d+(?:[.-]\d+)*', display.lower())}
            if versions != disp_versions:
                continue
            if brand_optional:
                # Ordered check: the display's word tokens must be a SUFFIX of
                # the catalog id's word tokens, so extra catalog words may only
                # sit BEFORE the version-anchored name (a family brand the
                # published ranking drops: 'claude' in 'claude-haiku-5.5' vs
                # 'Haiku 5.5'). A variant suffix the prose never wrote
                # ('glm-5.3-flash' vs 'GLM-5.3', 'gpt-6.2-sol-pro' vs
                # 'GPT-6.2 Sol') still refuses, because those extra words sit
                # AFTER the name.
                dwords = [p for p in _word_parts(display.lower()) if not _is_version_atom(p)]
                wwords = [p for p in _word_parts(text) if not _is_version_atom(p)]
                if not (len(wwords) >= len(dwords)
                        and wwords[len(wwords) - len(dwords):] == dwords):
                    continue
            else:
                disp_words = {t for t in _benchmark_name_tokens(display)
                              if not _re.fullmatch(r'\d+(?:[.-]\d+)*', t)}
                if words and not words.issubset(disp_words):
                    continue
            if best is None or value > best:
                best = value
        return best

    got = _attempt(bare)
    if got is not None:
        return got
    return _attempt(bare, brand_optional=True)


def _ingest_kingbench4_leaderboard(models):
    """KingBench 4 (operator request, 2026-11-29): AICodeKing's six-app
    coding suite has no public leaderboard -- every score lives as prose in
    the video description, so the ingest fetches that description and parses
    the ranking out of it (headline, beats list, and ranks list all carry
    model+points pairs). Rows land under the `kingbench4` benchmark name in
    points-per-60 (33.2/60 -> 55.33 on the shared 0-100 scale the bands
    read); INSERT OR IGNORE like every other backfill, so a player-entered
    or earlier-backfill score is never disputed. GLM-5.4 held the
    top open-weight slot at 33.2/60 (2026-11-23 video); the model the
    catalog only carries through deeprelay lands a real coding score this
    way instead of riding its intelligence_index fallback. The operator
    registers the watch URL under `kingbench4_leaderboard_url`; unset
    skips with a log line like every other source."""
    url = _get_data_source('kingbench4_leaderboard_url')
    if not url:
        print('[model-tiers] data source kingbench4_leaderboard_url unset -- skipping KingBench 4 backfill', flush=True)
        return 0
    import urllib.request as _ur
    try:
        _req = _ur.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36'})
        with _ur.urlopen(_req, timeout=30) as resp:  # nosec B310 -- URL comes from the operator registry, not user input
            page = resp.read().decode('utf-8', 'ignore')
    except Exception:
        return 0
    desc = _kingbench4_video_description(page)
    if not desc:
        return 0
    kb_scores = _kingbench4_parse_scores(desc)
    if not kb_scores:
        return 0
    now = time.time()
    added = 0
    with _db() as conn:
        for m in models:
            mid = m['id']
            have = conn.execute(
                'SELECT 1 FROM model_benchmark_scores WHERE model_id=? AND benchmark=?',
                (mid, 'kingbench4'),
            ).fetchone()
            if have:
                continue
            value = _match_kingbench4_row(m.get('name') or mid, kb_scores)
            if value is None:
                continue
            scaled = round(value / KINGBENCH4_MAX_POINTS * 100.0, 4)
            if scaled > BENCHMARK_SCALE_MAX:
                continue
            cur = conn.execute(
                'INSERT OR IGNORE INTO model_benchmark_scores (model_id, benchmark, score, source_url, evaluator, checked_at) '
                'VALUES (?, ?, ?, ?, ?, ?)',
                (mid, 'kingbench4', scaled, url, 'kingbench4', now),
            )
            if cur.rowcount:
                added += 1
    return added


def _kingbench4_video_description(html):
    """Pull the watch page's video description out of the ytInitialPlayerResponse
    blob (the attribute-escaped JSON the description lives in). Returns the
    plain-text description, or '' when the page shape moved."""
    m = re.search(r'"shortDescription":"(.*?)",', html, re.S)
    if not m:
        m = re.search(r'"attributedDescription":\{"content":"(.*?)"(?:,"|\\u0026)', html, re.S)
    if not m:
        m = re.search(r'"attributedDescription":\{"content":"(.*?)"[,}]', html, re.S)
    if not m:
        return ''
    raw = m.group(1)
    raw = raw.replace('\\n', '\n').replace('\\u003c', '<').replace('\\u003e', '>').replace('\\"', '"')
    import html as _h
    return _h.unescape(raw)


def _parse_hf_contents(parquet_bytes):
    """Read the Open LLM Leaderboard `contents` parquet into
    {hub_model_id_lower: mmlu_pro}. Returns None when it cannot be read
    (pyarrow absent, format change, ...) so callers skip quietly."""
    try:
        import io as _io
        import pyarrow.parquet as pq
        table = pq.read_table(_io.BytesIO(parquet_bytes))
        names = table.column('fullname').to_pylist()
        scores = table.column('MMLU-PRO').to_pylist()
        return {
            str(name).lower(): (float(score) if score is not None else None)
            for name, score in zip(names, scores)
        }
    except Exception:
        return None
