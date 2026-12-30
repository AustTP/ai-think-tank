

from core.review_decode import review_target
import os


def _roster_row_for(state, agent_id):
    if not agent_id:
        return None
    for d in ((state or {}).get('agentRoster') or []):
        if d.get('id') == agent_id:
            return d
    return None


def _jev_actor_role(state, agent_id):
    """The actor's authority rank for JEV presentation: 'chief_of_staff',
    'director', 'worker', or 'unknown'. The roster carries the truth:
    isAdmin marks the chief of staff, isDirector marks every director
    (supervisors and the senior director alike), everyone else is a worker."""
    row = _roster_row_for(state, agent_id)
    if not row:
        return 'unknown'
    if row.get('isAdmin'):
        return 'chief_of_staff'
    if row.get('isDirector'):
        return 'director'
    return 'worker'


def _jev_actor_framing(state, agent_id):
    """One prompt paragraph telling JEV WHOSE request it is judging and what
    "in scope" means for that rank. Before this, every gate prompt described
    the requester as a generic "in-game agent", so JEV weighed a worker's
    command and the chief of staff's allowlist grant with the same standard
    even though their authority (and the cost of a wrong approval) differs
    by orders of magnitude. Three ranks, three stances:

    - worker: task scope -- ordinary work serving the current assignment is
      routine; org-wide effects are not theirs to request.
    - director: team stewardship -- judge against their team's assigned work
      within a director's authority; cross-team/org-wide is not theirs.
    - chief of staff: org-wide authority -- strictest bar, because an
      approval here takes effect tank-wide and is the hardest to undo."""
    row = _roster_row_for(state, agent_id)
    role = _jev_actor_role(state, agent_id)
    if role == 'chief_of_staff':
        name = (row or {}).get('name') or agent_id
        return (f'{name} is the chief of staff, the owner\'s standing delegate '
                'with org-wide authority (spend, allowlists, cross-team coordination). '
                'Hold the strictest bar: an approval here takes effect tank-wide and '
                'is the hardest to undo; when genuinely unsure, leave it for the owner.')
    if role == 'director':
        name = (row or {}).get('name') or agent_id
        role_label = (row or {}).get('role') or 'director'
        return (f'{name} is a director ({role_label}) deciding for their own team. '
                'Judge team stewardship: whether this serves their team\'s assigned '
                'work within a director\'s authority; cross-team or org-wide effects '
                'are not theirs to grant.')
    if role == 'worker':
        name = (row or {}).get('name') or agent_id
        role_label = (row or {}).get('role') or 'worker'
        return (f'{name} is a worker ({role_label}) executing an assigned task. '
                'Judge task scope: ordinary work serving their current assignment is '
                'routine; requests beyond one task\'s needs (org-wide settings, other '
                'teams\' work, spending) are not theirs to make.')
    return ('The requester is an agent not on the roster; treat them with '
            'worker-level task scope: ordinary work serving a current assignment '
            'is routine, anything org-wide is not theirs to request.')


def _escalation_rung_instructions(rung, reviewer_name, question, state=None,
                                  esc=None, esc_kind=None):
    """The delegated-approval prompt for ONE rung of the escalation chain.

    The old chain asked every rung the same question with the same standard
    ('You are X, the senior-most director ... standing in for the owner'),
    swapping only the reviewer's name and model tier -- so three similar-
    strength models kept re-deriving the same uncertainty in isolation. Each
    rung now judges from its own vantage point:

    - immediate (the requester's own director): richest context, task-scoped
      standard, unsure means HAND UP, not deny.
    - senior: judges the authority boundary and whether the immediate
      director's hesitation was over-caution.
    - admin (chief of staff): org-wide authority, strictest bar, unsure
      means LEAVE IT FOR THE OWNER.

    `esc` may be a real escalation record (queued chain) or a lightweight
    dict carrying agentId + rungVotes (in-flight chain); `state` enables the
    requester's role framing."""
    if rung == 'admin':
        framing = (
            f'You are {reviewer_name}, the chief of staff -- the owner\'s standing '
            'delegate and the last internal check before the owner. Your approval '
            'grants org-wide effect (spend, allowlists, cross-team access) without '
            'the owner seeing it first, so hold the strictest bar: approve only what '
            'is unambiguously safe, in-scope, and justified, and leave anything '
            'genuinely uncertain for the owner.'
        )
    elif rung == 'senior':
        framing = (
            f'You are {reviewer_name}, the senior director -- the second opinion '
            'between the team\'s own director and the chief of staff. A director '
            'below you already passed on this. Judge whether this needs more '
            'authority than a director has, or whether the hesitation was mere '
            'over-caution; hand up only what you genuinely cannot judge.'
        )
    else:
        framing = (
            f'You are {reviewer_name}, the requester\'s own director. You know '
            'their assignment better than anyone else in this chain, so use that '
            'context: approve what plainly serves their assigned work and is safe; '
            'deny what does not; hand up only what you genuinely cannot judge.'
        )
    parts = [framing, f'Decide the following escalation. Kind: {esc_kind or "unspecified"}.',
             f'Question: {question}']
    if state and (esc or {}).get('agentId'):
        parts.append(_jev_actor_framing(state, esc['agentId']))
    if esc:
        parts.extend(_escalation_context_lines(esc))
    return ' '.join(p.strip() for p in parts if p)


def _review_question(esc):
    q = (esc or {}).get('reviewQuestion')
    if q:
        return q
    return review_target((esc or {}).get('question') or '')['text']


def _escalation_context_lines(esc):
    """The escalation-record context the delegated-approval prompt was
    silently dropping: the requester's note, what they already checked, and
    where to look first (fields set by the escalation creators; mostly empty
    for safety escalations, real for allowlist and review kinds). Also renders
    the rung votes earlier internal reviewers already cast on THIS escalation
    -- the old chain asked each rung the same under-specified question in
    isolation, so three similar-strength models kept re-deriving the same
    uncertainty (90% of delegated decisions came back under the confidence
    floor) instead of converging on, or visibly disagreeing about, a decision.
    Returns a list of sentence strings; empty when there is nothing to add."""
    lines = []
    if esc.get('note'):
        lines.append(f'Note: {esc["note"]}')
    if esc.get('whatChecked'):
        lines.append(f'What the requester already checked: {esc["whatChecked"]}')
    if esc.get('lookFirst'):
        lines.append(f'Suggested first look: {esc["lookFirst"]}')
    votes = esc.get('rungVotes') or []
    if votes:
        bits = '; '.join(
            f"{v.get('rung') or 'an earlier rung'} leaned {v.get('decision')} "
            f"(confidence {v.get('confidence')})"
            for v in votes[-3:] if isinstance(v, dict))
        if bits:
            lines.append(
                f'Prior internal votes on this same escalation: {bits}. '
                'Weigh them, but decide independently -- persistent disagreement '
                'across rungs is itself a reason to leave this for the owner.')
    # Institutional memory (385_rag_institutional): similar past escalations'
    # resolutions and related library/wiki work, retrieved semantically. The
    # rung-vote block above shows what THIS chain thought; these lines show
    # what the TANK already learned about this kind of problem. DB-only and
    # failure-swallowed: a retrieval gap must never block an escalation.
    probe = ' '.join(str(esc.get(k) or '') for k in ('note', 'whatChecked', 'lookFirst'))
    if probe.strip():
        try:
            for hit in _rag_search(probe, k=2, min_score=0.2,
                                   sources=('library', 'deliverable')):
                label = ('prior deliverable' if hit['source'] == 'deliverable'
                         else 'library')
                lines.append(f'Related {label}: "{hit["title"] or hit["ref"]}" -- '
                             f'{hit["snippet"][:180]}')
        except Exception:
            pass
    return lines


def _escalation_admin_attempt(state, esc_id, esc, esc_kind, director_id, roster):
    """One chief-of-staff/admin attempt after the senior director gives up.

    Returns True only when the admin produced a valid, sufficiently confident
    approve/deny. A failed or malformed admin turn is not a decision: the
    escalation then falls through to the player exactly as before.
    """
    admin_id = _admin_agent_id(state)
    if not admin_id:
        return False
    if esc.get('adminAskedAt'):
        return False
    esc['adminAskedAt'] = time.time()
    admin_name = (roster.get(admin_id) or {}).get('name', admin_id)
    instr = _escalation_rung_instructions(
        'admin', admin_name, _review_question(esc),
        state=state, esc=esc, esc_kind=esc_kind)
    criteria = {
        'approve': 'An ordinary, legitimate, in-scope request that should go ahead.',
        'deny': 'Out of scope, unsafe, insufficiently justified, or clearly should not happen.',
    }
    # The chief of staff is the last internal rung before the owner, so this
    # pass uses the high tier rather than the primary JEV model. A different
    # tier also gives the admin an independent read on the director's decline.
    review_model = _high_tier_slug() or _jev_model()
    decision, confidence, _cost = _jev_quorum_choice_sync(
        instr, criteria, model=review_model, kind='escalation_resolve')
    if decision not in ('approve', 'deny'):
        # A null decision is a MODEL failure, not an opinion. The high tier
        # can be down (provider outage, breaker) while the mid tier is
        # healthy; without a retry every full chain dead-ends at the human
        # on a provider hiccup (observed 2026-11-04: the high tier returned
        # null all evening, so every reached-the-top escalation paged the
        # owner). One mid-tier retry, then the normal gates: the composite
        # floor and the judge cross-check below still apply to whatever the
        # retry produces, so this adds availability, not permissiveness.
        fallback_model = _mid_tier_slug() or _jev_model()
        if fallback_model and fallback_model != review_model:
            decision, confidence, _cost = _jev_quorum_choice_sync(
                instr, criteria, model=fallback_model,
                kind='escalation_resolve')
            if decision in ('approve', 'deny'):
                log_action(admin_id, 'escalation_admin_fallback',
                           {'escalationId': esc_id, 'kind': esc_kind,
                            'primary': review_model, 'fallback': fallback_model,
                            'decision': decision, 'confidence': confidence},
                           authorized=False)
    # Same vote record the director rungs keep (see the loop): the admin's
    # read is the last internal opinion, and the escalation record should
    # show it even when the composite gate refuses to act on it.
    if decision in ('approve', 'deny'):
        esc.setdefault('rungVotes', []).append({
            'rung': 'admin', 'decision': decision,
            'confidence': round(float(confidence or 0.0), 3)})
    if decision not in ('approve', 'deny'):
        if decision is None:
            # Both tiers failed to answer: a model outage, not an opinion.
            # Park the record and clear adminAskedAt so the loop's cooldown
            # retry re-fires this rung instead of exhausting the chain into
            # an owner page. After the retry cap, fall through to the old
            # tried-and-notify path (a genuinely undecidable question still
            # reaches the human).
            retries = esc.get('_modelCooldownRetries') or 0
            if retries < ESCALATION_MODEL_COOLDOWN_RETRIES:
                esc['_modelCooldownRetries'] = retries + 1
                esc['_modelCooldownUntil'] = time.time() + ESCALATION_MODEL_COOLDOWN_S
                esc.pop('adminAskedAt', None)
        log_action(admin_id, 'escalation_admin_unsure',
                   {'escalationId': esc_id, 'kind': esc_kind,
                    'decision': decision, 'confidence': confidence,
                    'model': review_model},
                   authorized=False)
        return False
    composite = _jev_directory_score(esc_kind, confidence)
    floor = _escalation_floor(esc_kind)
    if composite < floor or confidence < _effective_safety_confidence():
        log_action(admin_id, 'escalation_admin_unsure',
                   {'escalationId': esc_id, 'kind': esc_kind,
                    'decision': decision, 'confidence': confidence,
                    'composite': round(composite, 3), 'floor': floor,
                    'model': review_model},
                   authorized=False)
        return False
    judge_model = _jev_judge_model()
    if judge_model:
        judge_decision, judge_conf, _judge_cost = _escalation_judge_crosscheck(
            instr, criteria)
        if judge_decision is None or judge_decision != decision:
            log_action(admin_id, 'escalation_admin_judge_refused',
                       {'escalationId': esc_id, 'kind': esc_kind,
                        'decision': decision, 'judge': judge_model,
                        'judge_decision': judge_decision,
                        'confidence': confidence,
                        'judge_confidence': judge_conf},
                       authorized=False)
            return False
    esc['status'] = 'approved' if decision == 'approve' else 'denied'
    esc['resolvedBy'] = f'{admin_name} ({admin_id})'
    esc['resolvedAt'] = time.time()
    if decision == 'approve' and esc_kind in ('allowlist candidate', 'allowlist request') and esc.get('note'):
        _grant_allowlist(esc['note'], actor=admin_id, via='admin escalation')
    log_action(admin_id, 'escalation_admin_' + ('approve' if decision == 'approve' else 'deny'),
               {'escalationId': esc_id, 'kind': esc_kind,
                'question': esc.get('question'), 'confidence': confidence,
                'composite': round(composite, 3), 'floor': floor,
                'model': review_model},
               authorized=False)
    return True


DORMANCY_WINDOW_STALE_GRACE_S = 300
# A pending decision that nobody acted on for this long is stale: deny it
# safely (the action does not run) instead of paging the owner again. The
# agent can re-request if the need is still real. Applies to the routine
# kinds below; explicit security blocks keep waiting for a human.
ESCALATION_STALE_TTL_S = 6 * 60 * 60
_STALE_DENY_KINDS = ('owner safety decision', 'allowlist candidate',
                     'allowlist request', 'dormancy window request')


def _fail_closed_chain_exhausted(esc_id, esc):
    """Owner direction 2026-11-12: the operator does not make the tank's
    safety calls. When the full director chain declines or cannot decide a
    delegable safety question -- rungs exhausted, judge-drift circuit, or an
    admin model that could not decide -- the tank FAILS CLOSED: the request
    is denied, the digest channel sees it, and no player page is sent. The
    stale-TTL deny already worked this way (see _expire_stale_escalation);
    this just removes the 6-hour limbo in the middle."""
    esc['status'] = 'denied'
    esc['resolvedBy'] = ('the full director chain declined or could not '
                         'decide; the tank fails closed (the operator does '
                         'not make tank safety calls)')
    esc['resolvedAt'] = time.time()
    esc['humanNotified'] = True
    log_action(None, 'escalation_fail_closed', {
        'escalationId': esc_id, 'kind': (esc or {}).get('kind'),
        'requester': (esc or {}).get('agentId'),
        'reason': 'director chain exhausted; denied tank-side, no owner page'},
        authorized=False)
    try:
        _push_new_health_alerts([{
            'category': 'coordination', 'severity': 'info',
            'message': (f'Escalation {esc_id} ({(esc or {}).get("kind")}) from '
                        f'{(esc or {}).get("agentId") or "?"} was denied '
                        'tank-side: the director chain could not decide it. '
                        'No operator action needed.')}])
    except Exception:
        pass
    return True


def _dormancy_window_start(esc_id, esc=None):
    try:
        with _db() as conn:
            row = conn.execute(
                "SELECT start_ts FROM dormancy_windows WHERE escalation_id = ? "
                "AND status = 'pending'", (esc_id,)).fetchone()
            if row is None:
                # Fallback for a row whose escalation_id link was never
                # written: create_escalation stores the window id in the
                # escalation's `note`, so the record is still findable by id.
                window_id = (esc or {}).get('note')
                if window_id:
                    row = conn.execute(
                        "SELECT start_ts FROM dormancy_windows WHERE id = ? "
                        "AND status = 'pending'", (window_id,)).fetchone()
    except Exception:
        return None
    return float(row[0]) if row else None


def _expire_stale_escalation(esc_id, esc, now):
    if (esc or {}).get('kind') not in _STALE_DENY_KINDS:
        return False
    created = float((esc or {}).get('ts') or 0)
    if not created or now - created <= ESCALATION_STALE_TTL_S:
        return False
    esc['status'] = 'denied'
    esc['resolvedBy'] = 'expired: no decision within 6 hours'
    esc['resolvedAt'] = now
    log_action(None, 'escalation_expired', {
        'escalationId': esc_id, 'kind': esc.get('kind'),
        'ageS': round(now - created, 1),
        'reason': 'no decision within 6 hours'}, authorized=False)
    # Consultant finding 2026-10-27: expirations were silent -- 5 in 24h with
    # zero owner notification. Push each expiry to the player channels
    # (best-effort, the same no-op-when-unconfigured pusher the health loop
    # uses; expirations are rare enough that per-event push beats the dedup
    # window collapsing them into one standing row).
    try:
        _push_new_health_alerts([{
            'category': 'coordination', 'severity': 'warning',
            'message': (f'Escalation {esc_id} ({esc.get("kind")}) expired: no '
                        f'decision within 6 hours. Requester: '
                        f'{esc.get("agentId") or "unknown"}.')}])
    except Exception:
        pass
    return True


def _expire_stale_dormancy_window(esc_id, esc):
    """A dormancy window whose start time has passed cannot be approved. Deny
    it and cancel the waiting window instead of paging the owner about a slot
    that no longer exists."""
    if (esc or {}).get('kind') != 'dormancy window request':
        return False
    start_ts = _dormancy_window_start(esc_id, esc)
    now = time.time()
    if start_ts is None:
        # The window row is gone (or was never persisted). Approving this
        # escalation would have nothing to schedule. Give a fresh record a
        # short grace while create_escalation -> _window_record completes,
        # then treat an orphan as expired.
        created = float((esc or {}).get('ts') or 0)
        if not created or now - created <= 600:
            return False
    elif start_ts >= now - DORMANCY_WINDOW_STALE_GRACE_S:
        return False
    esc['status'] = 'denied'
    esc['resolvedBy'] = ('expired: the requested window has passed'
                         if start_ts is not None else
                         'expired: the window record no longer exists')
    esc['resolvedAt'] = now
    try:
        _selfedit.resolve_window_escalation(esc_id, False)
    except Exception:
        pass
    log_action(None, 'escalation_expired', {
        'escalationId': esc_id, 'kind': esc.get('kind'),
        'startTs': start_ts,
        'reason': ('dormancy window time passed' if start_ts is not None
                   else 'dormancy window record missing')}, authorized=False)
    return True


def _mark_escalation_rung(esc, rung, reviewer_id=None):
    # Legacy per-rung flags stay written for compatibility with records and
    # tests that read them; the chain walker uses `_chainTried` (reviewer ids),
    # which survives a multi-run reporting chain without collapsing distinct
    # rungs into one boolean.
    if rung == 'immediate':
        esc['_immediateTried'] = True
    elif rung == 'senior':
        esc['_seniorTried'] = True
    elif rung == 'admin':
        esc['_adminTried'] = True
    if reviewer_id:
        esc.setdefault('_chainTried', []).append(reviewer_id)
    esc['askCount'] = 0
    esc['lastAskedAt'] = 0


def _escalation_requester_director(state, esc):
    """The agent's own director, the first rung of the escalation chain."""
    agent_id = (esc or {}).get('agentId')
    if not agent_id:
        return None
    roster = {d.get('id'): d for d in ((state or {}).get('agentRoster') or [])}
    entry = roster.get(agent_id) or {}
    director = entry.get('director')
    if director and director != agent_id:
        return director
    return None


def _resolve_pending_escalations_sync():
    # Runs on the director loop (a thread). No pending escalation, no work.
    escalations = _load_escalations()
    pending = {i: e for i, e in escalations.items() if e.get('status') == 'pending'}
    if not pending:
        return 0
    state = get_state_from_db()
    roster = {d['id']: d for d in (state.get('agentRoster', []) if state else [])}
    # No governance at all -- no senior layer and no chief of staff: nothing
    # to delegate to and nobody to route around, so stay quiet (the old
    # senior-only guard kept these off the human's phone; the chain walker
    # cannot do better).
    if not _senior_directors(state) and not _admin_agent_id(state):
        return 0

    resolved = 0
    now = time.time()
    dirty = False
    for esc_id, esc in pending.items():
        esc_kind = esc.get('kind') or 'unknown'
        # Migration for records written before the admin-as-reviewer fix:
        # the rung was marked tried even though the admin was never asked.
        # Give it its one turn. adminAskedAt is set when it is actually
        # asked, so this cannot loop.
        if esc.get('_adminTried') and not esc.get('adminAskedAt'):
            esc['_adminTried'] = False
            dirty = True
        # The full review chain, in hand-up order (see
        # _escalation_review_chain): the requester's own reporting chain rung
        # by rung, then the senior layer, then the chief of staff. One attempt
        # per reviewer: a non-decision marks that reviewer tried and the NEXT
        # pass asks the NEXT rung, instead of re-asking the same unsure
        # reviewer for hours. Legacy `_immediateTried`/`_seniorTried`/
        # `_adminTried` flags fold into the tried set so pre-chain records
        # keep their place in the walk.
        chain = _escalation_review_chain(state, esc)
        tried = list(esc.get('_chainTried') or [])
        for flag, rung_label in (('_immediateTried', 'immediate'),
                                 ('_seniorTried', 'senior'),
                                 ('_adminTried', 'admin')):
            if esc.get(flag):
                for rid, rg in chain:
                    if rg == rung_label and rid not in tried:
                        tried.append(rid)
                        break
        reviewer_id, rung = None, None
        for rid, rg in chain:
            if rid not in tried:
                reviewer_id, rung = rid, rg
                break
        director_id = reviewer_id
        director_def = roster.get(director_id, {}) if director_id else {}
        director_name = director_def.get('name', director_id or 'the director')
        if _expire_stale_dormancy_window(esc_id, esc):
            dirty = True
            continue
        if _expire_stale_escalation(esc_id, esc, now):
            dirty = True
            continue
        # Escalations with a 1.0 risk floor are "never auto-approve" by design
        # (blocked command / blocked pipeline step) -- the director is not
        # permitted to resolve them, so don't burn a Jev call re-asking. They
        # wait for the human's email link.
        if _escalation_floor(esc_kind) >= 1.0:
            continue
        # A reviewer model that just failed parks the record for a cooldown
        # (see the null-decision branch below); skip it until then.
        if (esc.get('_modelCooldownUntil') or 0) > now:
            continue
        # Heterogeneous-judge drift circuit: a kind whose judge cross-check has
        # repeatedly failed closed is taken out of delegation entirely. Owner
        # direction 2026-11-12: the tank fails closed tank-side -- the player
        # is never asked to make a tank safety call.
        if _escalation_judge_drift(esc_kind) >= ESCALATION_JUDGE_DRIFT_CIRCUIT:
            if not esc.get('humanNotified'):
                _fail_closed_chain_exhausted(esc_id, esc)
                dirty = True
            continue
        if rung is None:
            if not esc.get('humanNotified'):
                _fail_closed_chain_exhausted(esc_id, esc)
                dirty = True
            continue
        if rung == 'admin':
            if _escalation_admin_attempt(state, esc_id, esc, esc_kind,
                                         director_id, roster):
                dirty = True
                resolved += 1
                continue
            if (esc.get('_modelCooldownUntil') or 0) > now:
                # The admin's model failed and set the retry cooldown inside
                # the attempt (cleared adminAskedAt so the retry can re-fire).
                # Do not burn the last internal rung -- and the owner's
                # attention -- on an outage.
                dirty = True
                continue
            esc['_adminTried'] = True
            esc.setdefault('_chainTried', []).append(reviewer_id)
            dirty = True
            if not esc.get('humanNotified'):
                _fail_closed_chain_exhausted(esc_id, esc)
            continue
        esc['lastAskedAt'] = now
        esc['askCount'] = (esc.get('askCount') or 0) + 1
        dirty = True
        instr = _escalation_rung_instructions(
            rung, director_name, _review_question(esc),
            state=state, esc=esc, esc_kind=esc_kind)
        criteria = {
            'approve': 'An ordinary, legitimate, in-scope request that should go ahead.',
            'deny': 'Out of scope, unsafe, insufficiently justified, or clearly should not happen.',
        }
        # _jev_quorum_choice_sync never raises (fails closed to (None, 0.0, 0.0)
        # internally) -- an unreachable/non-binary classifier is caught by the
        # decision-not-in-(approve,deny) check right below, same as before.
        # Senior-director delegation is the middle rung: use the mid tier.
        review_model = (_mid_tier_slug() or _jev_model())
        decision, confidence, _cost = _jev_quorum_choice_sync(
            instr, criteria, model=review_model, kind='escalation_resolve')
        # Record this rung's vote on the escalation record BEFORE the gate
        # decides what to do with it: the next rung's prompt renders prior
        # votes (see _escalation_context_lines), so the chain converges on, or
        # visibly disagrees about, a decision instead of re-deriving the same
        # uncertainty in isolation. Only a real binary vote is recorded; a
        # non-decision or an outage left no vote (the next rung sees none).
        if decision in ('approve', 'deny'):
            esc.setdefault('rungVotes', []).append({
                'rung': rung, 'decision': decision,
                'confidence': round(float(confidence or 0.0), 3)})
        if decision not in ('approve', 'deny'):
            # A non-binary answer is a non-decision: mark this rung tried and
            # move to the next one on the next pass. Never auto-approve on a
            # classifier failure.
            _escalation_jev_errors.bump(esc_kind)
            if decision is None:
                # None = the reviewer call FAILED (unreachable model,
                # unparseable output), not an opinion. On a tier-wide outage
                # this used to burn the whole chain -- one failed rung per
                # 30s pass -- into a human page within minutes (observed
                # 2026-11-04: 752 of 903 rung votes were nulls during a
                # free-pool degradation, and every chain reached the owner).
                # Park the escalation and retry the SAME rung after a
                # cooldown, so an outage waits instead of paging. A rung
                # that stays undecidable after the retry cap falls through
                # to the old tried-and-advance path: a genuinely undecidable
                # question still reaches the human, just slower.
                retries = esc.get('_modelCooldownRetries') or 0
                if retries < ESCALATION_MODEL_COOLDOWN_RETRIES:
                    esc['_modelCooldownRetries'] = retries + 1
                    esc['_modelCooldownUntil'] = now + ESCALATION_MODEL_COOLDOWN_S
                    dirty = True
                    continue
            _mark_escalation_rung(esc, rung, reviewer_id)
            dirty = True
            continue
        # Composite multi-signal trust gate: confidence is just one signal. We
        # (a) blend in the per-kind Jev-error history (a model that's been
        # failing on this kind must be more confident to win the delegation) and
        # (b) require a per-KIND floor that the escalation's risk profile sets --
        # a safety-critical kind ("blocked command"/"blocked pipeline step") is
        # never auto-approved, and a genuinely-uncertain kind ("unsure safety
        # decision") needs a much stronger signal than a routine one.
        _escalation_jev_errors.reset(esc_kind)
        composite = _jev_directory_score(esc_kind, confidence)
        floor = _escalation_floor(esc_kind)
        if composite < floor or confidence < _effective_safety_confidence():
            # The director standing in for the chief of staff is the clearest case for
            # Jev's "escalate when unsure": a low-trust auto-approval here is
            # exactly the risk the delegation exists to avoid, so leave it for
            # the human rather than deciding on weak signal. Composite score and
            # the raw confidence are both logged so the audit shows *why*.
            log_action(director_id, 'escalation_unsure',
                       {'escalationId': esc_id, 'kind': esc_kind, 'question': esc.get('question'),
                        'confidence': confidence, 'composite': round(composite, 3), 'floor': floor,
                        'model': review_model,
                        'reason': 'below-kind-floor' if composite < floor else 'low-confidence'}, authorized=False)
            _mark_escalation_rung(esc, rung, reviewer_id)
            dirty = True
            continue
        # Heterogeneous-judge cross-check: the director's auto-approval now has
        # to survive a SECOND, different decisions model independently agreeing
        # with the primary (self-evolve judges.py). Fail-closed by construction:
        #   - judge unavailable / non-binary / call failed -> human, bump drift;
        #   - judge disagrees with the primary -> human, bump drift (a
        #     confident-but-wrong primary must not win against a real objection);
        #   - both models answer the SAME way at high confidence WHILE this kind
        #     is already drifting -> suspected collusion ("confident but wrong
        #     together"), human, bump drift.
        judge_model = _jev_judge_model()
        if judge_model:
            judge_decision, judge_conf, _judge_cost = _escalation_judge_crosscheck(instr, criteria)
            if judge_decision is None:
                _bump_escalation_judge_drift(esc_kind)
                log_action(director_id, 'escalation_judge_unavailable',
                           {'escalationId': esc_id, 'kind': esc_kind, 'judge': judge_model,
                            'primary': decision, 'primary_confidence': confidence},
                           authorized=False)
                _mark_escalation_rung(esc, rung, reviewer_id)
                dirty = True
                continue
            if judge_decision != decision:
                _bump_escalation_judge_drift(esc_kind)
                log_action(director_id, 'escalation_judge_disagree',
                           {'escalationId': esc_id, 'kind': esc_kind, 'judge': judge_model,
                            'primary': decision, 'judge_decision': judge_decision,
                            'primary_confidence': confidence, 'judge_confidence': judge_conf},
                           authorized=False)
                _mark_escalation_rung(esc, rung, reviewer_id)
                dirty = True
                continue
            if (confidence >= ESCALATION_JUDGE_ALPHA_HIGH
                    and judge_conf >= ESCALATION_JUDGE_ALPHA_HIGH
                    and _escalation_judge_drift(esc_kind) > 0):
                _bump_escalation_judge_drift(esc_kind)
                log_action(director_id, 'escalation_judge_collusion',
                           {'escalationId': esc_id, 'kind': esc_kind, 'judge': judge_model,
                            'decision': decision, 'confidence': confidence, 'judge_confidence': judge_conf},
                           authorized=False)
                _mark_escalation_rung(esc, rung, reviewer_id)
                dirty = True
                continue
        esc['status'] = 'approved' if decision == 'approve' else 'denied'
        esc['resolvedBy'] = f'{director_name} ({director_id})'
        esc['resolvedAt'] = time.time()
        bloom = decision == 'approve'
        # Side-effect for the delegable kinds that carry one: an approved
        # 'allowlist candidate' or 'allowlist request' applies its RUNTIME
        # allowlist grant, mirroring how the human's approve link mutates the
        # record. The note carries the hostname (set by record_browse_success
        # / the request endpoint); on deny nothing is granted.
        # Attribution names the director (_grant_allowlist logs it), so the
        # action log shows the grant came through delegation, not the human.
        if bloom and esc_kind in ('allowlist candidate', 'allowlist request') and esc.get('note'):
            _grant_allowlist(esc['note'], actor=director_id, via='director delegation')
        judge_note = {'judge': judge_model, 'judge_confidence': judge_conf} if judge_model else {}
        log_action(director_id, 'escalation_' + ('approve' if bloom else 'deny'),
                   {'escalationId': esc_id, 'kind': esc_kind, 'question': esc.get('question'),
                    'confidence': confidence, 'composite': round(composite, 3), 'floor': floor,
                    **judge_note}, authorized=False)
        resolved += 1
    if dirty:
        _save_escalations(escalations)
    return resolved


async def _director_approval_loop():
    while True:
        await asyncio.sleep(DIRECTOR_APPROVAL_INTERVAL_S)
        try:
            await asyncio.to_thread(_resolve_pending_escalations_sync)
        except Exception as e:
            print(f'[director] loop error: {e}', flush=True)


# --- autonomous peer help signals (issue #5, redesigned 2026-10-06) ---------
# Peers DO notice when a worker is out of line -- but the machine never writes
# a NEGATIVE review about a worker's productivity. The old design ranked
# workers by real-work counts and probabilistically filed "Underperforming"
# reports against whoever did the least, which would ding a legitimate
# bug-hunter who spent the window deep in one investigation. That conflated
# two different signals that never share a ledger:
#   underload/overload = a HELP signal ("get this person help or more work")
#   misconduct          = a REPORT (firing evidence)
# This pass watches the REAL action_log (real work vs. silence) on a cadence,
# and when the evidence supports it raises a HELP SIGNAL to the worker's
# DIRECTOR: a mailbox note + action_log entry + state['helpSignals'] record
# telling them to check in (quiet worker) or offer help/reallocation (standout
# carrying the load). No report is ever filed, no firing evidence is
# fabricated, and the reports ledger holds only genuine agent/player-written
# reviews. Nothing is deterministic: which worker is noticed, and whether a
# given watch raises a signal, are weighted probabilities, so the village reads
# naturally instead of firing the same fixed note on a fixed clock. Idempotent:
# a worker already signaled in this window isn't re-signaled until the next
# review.
PEER_REVIEW_INTERVAL_S = 90
PEER_REVIEW_MIN_LOOKBACK_S = 3600  # judge an hour of real activity, not 90 stray seconds
# Chance a peer watch that finds genuine divergence actually raises a signal.
# Evidence gates (below) decide WHO is worth signaling; this decides whether a
# given cadence raises anything at all, so signals arrive organically rather
# than every PEER_REVIEW_INTERVAL_S like clockwork.
PEER_REVIEW_FILE_PROBABILITY = 0.4
# A worker already signaled WITHIN this window is not re-signaled: the pass's
# job is to spread coverage across the roster, not hammer one worker.
# Signals are not reports (they don't feed firing review); a worker only
# re-enters the pool after this window elapses.
PEER_REVIEW_SIGNAL_STALE_S = 6 * 3600


def _peer_review_pass(state, now):
    """Peer help-signal writer, run on the caller's in-hand `state` object
    (mutated in place, no separate get/save of the whole blob). Returns the
    number of signals raised. This is the CORE of the loop -- see
    _peer_review_loop_pass (DB wrapper) and _peer_review_tick (cadence +
    single-writer driver).

    Redesigned 2026-10-06: the pass NEVER writes a report. A worker's
    productivity is already tracked structurally (approvedCount, droppedCount,
    morale, the firing drop-off signal) and needs no report to act on. All the
    pass does is watch the real action_log and, when the evidence shows a
    worker genuinely out of line (an underperformer or a standout), raise a
    HELP SIGNAL to that worker's DIRECTOR so help or reallocation can follow.
    A quiet worker under a real investigation (a bug-hunt, a long synthesis)
    is exactly the case the director should be told to CHECK IN on -- never to
    ding. No Jev, no senior director always authoring every signal."""
    roster = state.get('agentRoster', [])
    live = state.get('agents', {})
    reports = state.get('reports', [])
    if not isinstance(reports, list):
        reports = state['reports'] = []
    # Gather real activity from the action_log for every NON-director worker.
    cutoff = now - PEER_REVIEW_MIN_LOOKBACK_S  # action_log.ts is seconds (time.time())
    # A worker counts as "already covered" only if a help signal was raised for
    # them within the staleness window -- an old signal (or none) stops
    # blocking a fresh one.
    fresh_cutoff_ms = (now - PEER_REVIEW_SIGNAL_STALE_S) * 1000
    existing_signals = {s.get('aboutId') for s in state.get('helpSignals', [])
                        if s.get('ts', 0) >= fresh_cutoff_ms}
    # One query for ALL workers, not one connection/query per worker. The
    # old loop paid a full _db() checkout + SAVEPOINT + SELECT + RELEASE for
    # every non-director worker (30+ round trips on a 60ms link, against a
    # 7k-row/hour action_log) INSIDE the tick, which is why the peer_review
    # phase looked wedged while it was only doing serial I/O (2026-12-02).
    # `details` was never read; projecting agent_id/action/ts keeps the
    # result small. Grouping in arrival order preserves the old per-worker
    # rows[0] = most recent action timestamp.
    worker_ids = []
    for d in roster:
        aid = d.get('id')
        if not aid:
            continue
        if d.get('isAdmin') or d.get('isDirector') or _direct_reports(state, aid):
            continue
        if aid not in live:
            continue
        worker_ids.append(aid)
    if not worker_ids:
        return 0
    by_agent = {aid: [] for aid in worker_ids}
    placeholders = ','.join('?' for _ in worker_ids)
    with _db() as conn:
        all_rows = conn.execute(
            f'SELECT agent_id, action, ts FROM action_log '
            f'WHERE ts >= ? AND agent_id IN ({placeholders}) ORDER BY ts DESC',
            (cutoff, *worker_ids),
        ).fetchall()
    for agent_id, action, ts in all_rows:
        bucket = by_agent.get(agent_id)
        if bucket is not None:
            bucket.append((action, None, ts))
    candidates = []
    for d in roster:
        aid = d.get('id')
        if aid not in by_agent:
            continue
        rows = by_agent[aid]
        total = len(rows)
        real = 0
        for action, _details, _ts in rows:
            if action in ('task_completed', 'handoff', 'library_promote', 'library_write', 'execute', 'browse', 'curl', 'report_received'):
                real += 1
        candidates.append({
            'id': aid, 'name': d.get('name', aid), 'role': d.get('role', ''),
            'actions': total, 'real': real, 'last': rows[0][2] if rows else None,
            'already': aid in existing_signals, 'director': d.get('director'),
            # 2026-11-20 audit (26.5h window): 91 of the quiet signals hit
            # workers who were HOLDING a live task -- the pass counts only
            # terminal/execute actions, so a worker deep in a long
            # investigation (browsing, waiting on a sandbox run) reads as
            # "quiet" and the director's channel drowned in check-ins about
            # people who were actively working. A held task is recorded
            # here so the quiet gate below can exempt them; the overloaded
            # direction is untouched (a busy standout still deserves help).
            'task_held': bool((live.get(aid) or {}).get('task')),
        })
    if not candidates:
        return 0
    # EVIDENCE GATE (village): a help signal is a consequential claim about
    # another worker's load, so it must rest on solid evidence -- not a quiet
    # baseline. If NO ONE in the think tank has done any real work in the
    # lookback window, the whole village is simply idle: nobody is
    # underperforming (everyone is equally quiet) and nobody is a standout, so
    # there is nothing legitimate to signal. Raising a help signal against a
    # village where every worker is at zero fabricates evidence. So: no real
    # work anywhere => raise nothing.
    group_activity = max((c['real'] for c in candidates), default=0)
    if group_activity < 2:
        return 0
    # Dedup, not fallback: candidates already covered within the staleness
    # window are excluded, and an ALL-covered pool raises nothing.
    cand_pool = [c for c in candidates if not c['already']]
    if not cand_pool:
        return 0
    # EVIDENCE GATE (target): only a worker backed by a genuine, evidence-based
    # divergence qualifies -- either a clear underperformer (well behind while
    # the rest of the village demonstrably worked) or a clear standout (doing
    # far more real work than peers). A nominal "everyone performed about the
    # same" worker is NOT a signal: group_activity >= 2 is already guaranteed
    # by the village gate above, so this reduces to: the target is genuinely
    # behind (real < 2) or genuinely ahead (real >= 5, the group max).
    # The quiet direction additionally requires NO held task (2026-11-20):
    # a worker assigned to a live card is working by definition; flagging
    # them was the 91-false-positive spam the audit measured.
    report_worthy = [
        c for c in cand_pool
        if (c['real'] < 2 and not c['task_held'])
        or (c['real'] >= 5 and c['real'] >= group_activity)
    ]
    if not report_worthy:
        return 0
    # PROBABILITY GATE: evidence says someone IS worth a signal, but a real
    # village doesn't raise one on a fixed clock -- a peer happens to notice,
    # or doesn't. This roll is what makes signals arrive organically instead of
    # every cadence like clockwork.
    if random.random() > PEER_REVIEW_FILE_PROBABILITY:
        return 0
    # Weighted random pick: the further out of line a worker is, the more
    # likely they are to be noticed -- but never a guaranteed pick, so the
    # village keeps some natural variance. Underperformers weight by how far
    # below the floor they are; standouts weight by how far above the pack.
    median_real = sorted(c['real'] for c in cand_pool)[len(cand_pool) // 2]
    weights = []
    for c in report_worthy:
        if c['real'] < 2:
            weights.append(max(1, 2 - c['real']))
        else:
            weights.append(max(1, c['real'] - median_real))
    target = random.choices(report_worthy, weights=weights, k=1)[0]
    # A help signal needs a DIRECTOR to act on it. A worker with no director on
    # record can't be helped by this pass -- skip (no admin stand-in: a senior
    # director flagging everyone is exactly the old single-author churn).
    director_id = target.get('director')
    if not director_id or director_id not in live:
        return 0
    direction = 'overloaded' if target['real'] >= 5 else 'quiet'
    if direction == 'overloaded':
        text = (f'Help signal: {target["name"]} ({target["role"]}) is carrying the load this '
                f'period -- {target["real"]} real actions. Check whether they need help or work '
                f'reallocation before they burn out.')
    else:
        text = (f'Help signal: {target["name"]} ({target["role"]}) has done little real work this '
                f'period ({target["real"]} real actions). Could be idle, or deep in a long '
                f'investigation -- check in before assuming anything.')
    signal = {
        'id': f'help-{int(now * 1000)}-{target["id"]}',
        'aboutId': target['id'], 'directorId': director_id,
        'direction': direction, 'real': target['real'], 'actions': target['actions'],
        'ts': int(now * 1000), 'text': text,
    }
    state.setdefault('helpSignals', []).append(signal)
    # In-world: the director is told, not a random peer. Best-effort -- a
    # mailbox failure must never block the signal itself.
    try:
        import sim as _sim
        _sim._deliver_mail(state, director_id, 'help_signal',
                           {'text': text, 'about': target['id']})
    except Exception:
        pass
    log_action(director_id, 'help_signal', {
        'about': target['id'], 'direction': direction,
        'real': target['real'], 'actions': target['actions'],
    }, authorized=False)
    return 1


def _peer_review_loop_pass(state=None, now=None):
    """DB-backed wrapper around _peer_review_pass: load the whole state, run
    the pass on it, persist. Kept for the peer-review tests (which drive it as
    a standalone read-modify-write). The LIVE path never calls this with
    state=None -- the sim loop owns the single read-modify-write and calls
    _peer_review_pass directly through _peer_review_tick, so no second thread
    ever does its own get/save of the whole blob (that race clobbered freshly
    filed reports before the staleness dedup could see them, re-filing the same
    worker every PEER_REVIEW_INTERVAL_S forever)."""
    if state is None:
        try:
            state = _state_begin()
            if not state:
                return 0
            n = _peer_review_pass(state, time.time() if now is None else now)
            save_state_to_db(state)
            return n
        finally:
            _state_abort()
    return _peer_review_pass(state, time.time() if now is None else now)


def _peer_review_tick(state):
    """Cadence + single-writer driver for the LIVE path. Called from inside the
    sim loop's one read-modify-write (see _sim_loop_pass in sim.py) on the same
    `state` object that is about to be saved, so the signal it raises can never
    be clobbered by a concurrent whole-blob save -- the exact race that made
    reports vanish and the loop re-file forever. Gated to the same cadence the
    old standalone thread used, so it fires ~once per PEER_REVIEW_INTERVAL_S,
    not on every 2s sim tick."""
    now = time.time()
    if now - (state.get('lastPeerReviewAt') or 0) < PEER_REVIEW_INTERVAL_S:
        return 0
    state['lastPeerReviewAt'] = now
    # Prune stale reports on the LIVE path so the report list can't accumulate
    # unbounded and drag every worker's firing signal down (stale reports never
    # decay out of the review pile otherwise). The 14-day strike window
    # (2026-10-06) means serious/severe EVIDENCE must survive long enough to
    # count as a strike -- pruning a serious report at 6h could silently erase
    # the first of two strikes spaced days apart. So: serious/severe reports
    # are retained for the full strike window; minor/major reports (which never
    # count as strikes) decay at the old staleness window. The pass's own
    # list contract (see the peer-review tests) is untouched -- this runs in
    # the single-writer driver, not in _peer_review_pass.
    stale_cutoff_ms = (now - PEER_REVIEW_SIGNAL_STALE_S) * 1000
    reports = state.get('reports')
    if isinstance(reports, list):
        import sim as _sim
        strike_cutoff_ms = (now * 1000) - _sim.REPORT_STRIKE_WINDOW_MS
        pruned = []
        for r in reports:
            ts = r.get('ts') or 0
            if r.get('severity') in ('serious', 'severe'):
                keep = ts >= strike_cutoff_ms
            else:
                keep = ts >= stale_cutoff_ms
            if keep:
                pruned.append(r)
        if len(pruned) != len(reports):
            state['reports'] = pruned
    return _peer_review_pass(state, now)



def _seed_watchlist_topics(state):
    """Seed researchTopics from the operator-edited world/watchlist.json on
    boot. Idempotent and additive: a topic already in state (by topic +
    startUrl) is never duplicated, so a topic the player deleted is not
    silently re-created (same policy as the long-horizon seed). Runs only in
    the real boot path (lifespan), never in tests. Entries that fail
    add_research_topic's own fail-closed validation (empty topic, non-absolute
    URL) are skipped. Returns the number of topics newly seeded."""
    import core.config as _config
    if not _config.RESEARCH_WATCHLIST:
        return 0
    import sim as _sim
    existing = {(t.get('topic'), t.get('startUrl')) for t in (state.get('researchTopics') or [])}
    seeded = 0
    for t in _config.RESEARCH_WATCHLIST:
        key = (t.get('topic'), t.get('startUrl'))
        if key in existing:
            continue
        record = _sim.add_research_topic(
            state, t.get('topic'), t.get('startUrl'), t.get('cadenceMs') or 0,
            link_keyword=t.get('linkKeyword'), page_keyword=t.get('pageKeyword'))
        if record is not None:
            existing.add(key)
            seeded += 1
    if seeded:
        log_action(None, 'watchlist_seeded', {'count': seeded, 'source': 'watchlist.json'})
    return seeded


# Sim-loop watchdog thresholds (seconds). Env SIM_WATCHDOG_*_S still
# overrides operator_policy.json when set (one escape hatch for operators who
# live in .env); otherwise the operator JSON / rebind hooks own these.
_SimWatchdogIntervalSEnv = _load_env().get('SIM_WATCHDOG_INTERVAL_S')
_SimWatchdogStaleSEnv = _load_env().get('SIM_WATCHDOG_STALE_S')
_SIM_WATCHDOG_INTERVAL_S = float(_SimWatchdogIntervalSEnv) if _SimWatchdogIntervalSEnv else 30.0
_SIM_WATCHDOG_STALE_S = float(_SimWatchdogStaleSEnv) if _SimWatchdogStaleSEnv else 180.0
# Hard-exit escalation (operator, 2026-12-30): a wedged pass thread cannot be
# cancelled from the watchdog -- asyncio.to_thread has no kill, and the
# pile-up guard keeps every new pass out while the old one blocks (live
# 2026-12-30 19:15-19:32: a MainThread writer wedged on the DB link after a
# network blip, 14 minutes of stale ticks, a recycle every 30s, tank dark the
# whole time). systemd runs this service with Restart=always, so a hard exit
# IS the recovery: fresh process, cleared threads, warm boot. The exit fires
# only when the stale episode has survived HARD_EXIT_S of staleness AND at
# least _SIM_WATCHDOG_HARD_EXIT_RESTARTS recycle attempts -- never for a
# single slow save, and never while dormant (dormancy legitimately runs no
# ticks, and a fired change window keeps the whole tank dormant by design).
_HardExitSEnv = _load_env().get('SIM_WATCHDOG_HARD_EXIT_S')
_SIM_WATCHDOG_HARD_EXIT_S = float(_HardExitSEnv) if _HardExitSEnv else 900.0
_SIM_WATCHDOG_HARD_EXIT_RESTARTS = 3


# Operator policy rebind (world/operator_policy.json -> serve-owned scalars).
# Declared once here via config.bind_policy; applied at import and re-applied
# on every config.reload_policy_config() run. The two watchdog knobs keep
# their env fallbacks through overrides, which re-read serve's live globals
# so a patched/env-derived capture stays honored at each rebind.
def _watchdog_interval_s(policy):
    env = globals().get('_SimWatchdogIntervalSEnv')
    return float(env) if env else float(policy['simWatchdogIntervalS'])


def _watchdog_stale_s(policy):
    env = globals().get('_SimWatchdogStaleSEnv')
    return float(env) if env else float(policy['simWatchdogStaleS'])


def _agent_dir_sync_interval_s(policy):
    env = globals().get('_AGENT_DIR_SYNC_ENV_S')
    return float(env) if env else float(policy['agentDirSyncIntervalS'])


bind_policy(__name__, [
    ('SUCCESS_GRADE_FLOOR', 'successGradeFloor'),
    ('PEER_REVIEW_INTERVAL_S', 'peerReviewIntervalS'),
    ('PEER_REVIEW_FILE_PROBABILITY', 'peerReviewFileProbability'),
    # Phase 3 externalization (2026-10-18): the remaining serve statics
    # moved into operator_policy.json. Every loop that consumes an interval
    # reads it per iteration, so a reload takes effect on the next sleep.
    ('DB_BACKUP_KEEP', 'dbBackupKeep'),
    ('DB_BACKUP_INTERVAL_S', 'dbBackupIntervalS'),
    ('LOG_RETENTION_DAYS_DEFAULT', 'logRetentionDaysDefault'),
    ('LOG_PRUNE_INTERVAL_S', 'logPruneIntervalS'),
    ('LOG_PRUNE_MAX_ROWS', 'logPruneMaxRows'),
    ('MODEL_TIER_REFRESH_INTERVAL_S', 'modelTierRefreshIntervalS'),
    ('TIER_PRICE_WATCH_INTERVAL_S', 'tierPriceWatchIntervalS'),
    ('TIER_RECHECK_COOLDOWN_S', 'tierRecheckCooldownS'),
    ('TIER_GATE_MIN_CONFIDENCE', 'tierGateMinConfidence'),
    ('FAILURE_MAX_RECORDS', 'failureMaxRecords'),
    ('SUCCESS_MAX_RECORDS', 'successMaxRecords'),
    ('RULE_PROPOSALS_MAX', 'ruleProposalsMax'),
    ('SUCCESS_PROPOSALS_MAX', 'successProposalsMax'),
    ('RULE_MIN_RECURRENCE', 'ruleMinRecurrence'),
    ('SUCCESS_MIN_RECURRENCE', 'successMinRecurrence'),
    ('MEMORY_MAX_AGE_DAYS', 'memoryMaxAgeDays'),
    ('MEMORY_DECAY_FACTOR', 'memoryDecayFactor'),
    ('MEMORY_KEEP_COUNT', 'memoryKeepCount'),
    ('MAX_DOWNLOAD_BYTES', 'maxDownloadBytes'),
    ('YOUTUBE_TRANSCRIPT_MAX_CHARS', 'youtubeTranscriptMaxChars'),
    ('YOUTUBE_TRANSCRIPT_MAX_SEGMENTS', 'youtubeTranscriptMaxSegments'),
    ('AGENT_DIR_SYNC_INTERVAL_S', 'agentDirSyncIntervalS'),
    ('PEER_REVIEW_MIN_LOOKBACK_S', 'peerReviewMinLookbackS'),
    ('PEER_REVIEW_SIGNAL_STALE_S', 'peerReviewSignalStaleS'),
    ('DIRECTOR_ESCALATION_REASK_COOLDOWN_S',
     'directorEscalationReaskCooldownS'),
    ('DIRECTOR_ESCALATION_MAX_ASKS', 'directorEscalationMaxAsks'),
    ('DELEGATE_MAX_OPEN', 'delegateMaxOpen'),
    ('DELEGATE_BUDGET_CAP_USD', 'delegateBudgetCapUsd'),
    ('SUPERVISOR_BUDGET_CAP_USD', 'supervisorBudgetCapUsd'),
    ('_SIM_WATCHDOG_INTERVAL_S', 'simWatchdogIntervalS'),
    ('_SIM_WATCHDOG_STALE_S', 'simWatchdogStaleS'),
    ('CHAT_MAX_TOKENS_CAP', 'chatMaxTokensCap'),
    ('SMS_TTL_DEFAULT_S', 'smsTtlDefaultS'),
    ('SMS_TTL_MIN_S', 'smsTtlMinS'),
    ('SMS_TTL_MAX_S', 'smsTtlMaxS'),
    ('DECIDE_BURST_ALLOW', 'decideBurstAllow'),
    ('DECIDE_BURST_WINDOW_S', 'decideBurstWindowS'),
    ('DECIDE_MIN_INTERVAL_S', 'decideMinIntervalS'),
    ('HEALTH_CHECK_INTERVAL_S', 'healthCheckIntervalS'),
    ('HEALTH_ALERT_DEDUP_WINDOW_S', 'healthAlertDedupWindowS'),
    ('HEALTH_DIGEST_INTERVAL_S', 'healthDigestIntervalS'),
    ('AVATAR_TASK_INTERVAL_S', 'avatarTaskIntervalS'),
    ('AVATAR_TASK_BATCH_MAX', 'avatarTaskBatchMax'),
    ('AVATAR_TASK_RETRY_COOLDOWN_S', 'avatarTaskRetryCooldownS'),
    ('AVATAR_GENERATION_MIN_CREDITS_USD', 'avatarGenerationMinCreditsUsd'),
], overrides={
    '_SIM_WATCHDOG_INTERVAL_S': _watchdog_interval_s,
    '_SIM_WATCHDOG_STALE_S': _watchdog_stale_s,
    'AGENT_DIR_SYNC_INTERVAL_S': _agent_dir_sync_interval_s,
})


# Sim-loop failure escalation ladder (R6). Counts consecutive watchdog failure
# events since the last healthy tick. The in-tank ladder (senior director, then
# the chief of staff once restarts >= 2) runs in sim._deliver_watchdog_event; the PLAYER
# is told only when nothing in the think tank can resolve the outage -- i.e.
# a restart attempt itself failed, or the streak reaches
# _SIM_WATCHDOG_PLAYER_ALERT_AFTER (repeated restarts that never restore a
# healthy tick). One Telegram per streak.
_SIM_WATCHDOG_RESTARTS = 0
_SIM_WATCHDOG_PLAYER_ALERTED = False
_SIM_WATCHDOG_LAST_EVENT_AT = 0.0
_SIM_WATCHDOG_PLAYER_ALERT_AFTER = 3


def _sim_watchdog_note_failure(kind, detail, restarted):
    """Record one watchdog failure on the escalation ladder.

    Stamps sim._SIM_WATCHDOG_EVENT -- the side channel _sim_loop_pass consumes
    inside its single read-modify-write; this function runs on the watchdog
    thread and must NEVER touch the DB. Bumps the streak counter, then decides
    the player alert: immediate when the restart attempt itself failed, else at
    _SIM_WATCHDOG_PLAYER_ALERT_AFTER consecutive failures (best-effort
    Telegram, one per streak). Synchronous and side-effect-light so tests can
    drive it directly. Returns the streak count."""
    global _SIM_WATCHDOG_RESTARTS, _SIM_WATCHDOG_PLAYER_ALERTED
    global _SIM_WATCHDOG_LAST_EVENT_AT
    _SIM_WATCHDOG_RESTARTS += 1
    _SIM_WATCHDOG_LAST_EVENT_AT = time.time()
    evt_kind = kind if restarted else f'{kind}_restart_failed'
    evt = {
        'kind': evt_kind,
        'detail': detail,
        'restarts': _SIM_WATCHDOG_RESTARTS,
        'at': _SIM_WATCHDOG_LAST_EVENT_AT,
        'player_alert': False,
    }
    try:
        import sim as _sim_module
        _sim_module._SIM_WATCHDOG_EVENT = evt
    except Exception as e:
        print(f'[sim-watchdog] failed to stamp sim event: {e}', flush=True)
    should_alert = ((not restarted)
                    or _SIM_WATCHDOG_RESTARTS >= _SIM_WATCHDOG_PLAYER_ALERT_AFTER)
    if should_alert and not _SIM_WATCHDOG_PLAYER_ALERTED:
        _SIM_WATCHDOG_PLAYER_ALERTED = True
        evt['player_alert'] = True  # same dict reference as the stamp above
        body = (f'The simulation loop is down ({evt_kind}: {detail}) after '
                f'{_SIM_WATCHDOG_RESTARTS} consecutive failure(s). Nothing in '
                f'the think tank can resolve this -- check the server logs.')
        print(f'[sim-watchdog] player alert: {body}', flush=True)
        try:
            from integrations.notify import send_player_telegram_sync
            send_player_telegram_sync('[AI Think Tank] sim loop down', body)
        except Exception as e:
            print(f'[sim-watchdog] player alert send failed: {e}', flush=True)
    return _SIM_WATCHDOG_RESTARTS


def _sim_watchdog_note_healthy(last_tick_epoch):
    """Reset the escalation ladder once a successful tick lands at/after the
    last stamped failure event (wall-clock seconds, same clock as
    sim._LAST_TICK_WALL_EPOCH). A tick older than the failure keeps the
    streak."""
    global _SIM_WATCHDOG_RESTARTS, _SIM_WATCHDOG_PLAYER_ALERTED
    if (last_tick_epoch >= _SIM_WATCHDOG_LAST_EVENT_AT
            and (_SIM_WATCHDOG_RESTARTS or _SIM_WATCHDOG_PLAYER_ALERTED)):
        _SIM_WATCHDOG_RESTARTS = 0
        _SIM_WATCHDOG_PLAYER_ALERTED = False


async def _sim_watchdog_loop(sim_holder, interval_s=None, stale_s=None):
    """Supervise the sim loop task; recreate it if it dies or its tick freezes.

    2026-10-13: the live village froze mid-sprint with every executor worker
    idle, CPU ~1%, and NO error logged. The sim task had died silently --
    `except Exception` in _sim_loop missed whatever BaseException escaped, and
    the lifespan (the only holder of the task reference) never awaits it, so
    Python's "Task exception was never retrieved" warning never fired. The
    loop itself now catches BaseException; this watchdog is the second layer:
    if the task object is done, or a successful tick has not landed for
    `stale_s` wall-clock seconds while the sim is not dormant (dormancy
    intentionally runs no ticks), cancel/recycle the task and log loudly.

    `sim_holder` is the lifespan-owned dict  {'task': Task|None,
    'shutting_down': bool}  so restarts are visible to teardown and shutdown
    stops the recycle loop before cancelling the final task.
    """
    interval_s = _SIM_WATCHDOG_INTERVAL_S if interval_s is None else interval_s
    stale_s = _SIM_WATCHDOG_STALE_S if stale_s is None else stale_s
    while True:
        await asyncio.sleep(interval_s)
        try:
            if sim_holder.get('shutting_down'):
                return
            task = sim_holder.get('task')
            if task is None or task.done():
                detail = 'missing'
                if task is not None:
                    if task.cancelled():
                        detail = 'cancelled'
                    else:
                        try:
                            detail = f'exception {task.exception()!r}'
                        except BaseException as e:
                            detail = f'exception lookup failed {e!r}'
                print(f'[sim-watchdog] sim loop dead ({detail}); restarting', flush=True)
                restarted = False
                try:
                    import sim as _sim_module
                    sim_holder['task'] = asyncio.create_task(_sim_module._sim_loop())
                    restarted = True
                except Exception as e:
                    print(f'[sim-watchdog] restart failed: {e}', flush=True)
                try:
                    _sim_watchdog_note_failure('dead', detail, restarted)
                except Exception as e:
                    print(f'[sim-watchdog] note failure error: {e}', flush=True)
                continue
            # Alive: check tick staleness via the pass's wall-clock stamp.
            # Skip while dormant -- _sim_loop_pass is intentionally idle then.
            try:
                import sim as _sim_module
                last = float(getattr(_sim_module, '_LAST_TICK_WALL_EPOCH', 0.0) or 0.0)
            except Exception:
                last = 0.0
            # A tick at/after the last failure means the loop recovered: reset
            # the escalation ladder (consecutive-failure count + alert latch).
            try:
                _sim_watchdog_note_healthy(last)
            except Exception as e:
                print(f'[sim-watchdog] healthy reset error: {e}', flush=True)
            # Held-pass override (2026-11-02): dormancy legitimately pauses
            # ticks, so the stamp check above is skipped while dormant -- but
            # a pass that is still HOLDING _PASS_LOCK is never legitimate
            # idleness: a dormant pass acquires and releases in milliseconds.
            # A wedge inside a pass (live: two same-day freezes, 38 and 13+
            # minutes, phase breadcrumb 'done' -- inside the save tail) used
            # to be invisible whenever an idle window flipped _DORMANT on
            # mid-wedge. Treat a lock held past stale_s as stale regardless
            # of dormancy; the task.cancel + recreate below still recycles.
            held_wedge = False
            try:
                held_since = float(getattr(_sim_module, '_PASS_HELD_SINCE', 0.0) or 0.0)
                if (_sim_module._PASS_LOCK.locked() and held_since
                        and time.time() - held_since > stale_s):
                    held_wedge = True
                    holder = ''
                    try:
                        owner = getattr(_sim_module, '_STATE_LOCK_OWNER', None)
                        if isinstance(owner, dict) and owner.get('name'):
                            holder = (f'; _STATE_LOCK held by {owner["name"]!r} '
                                      f'for {time.time() - float(owner.get("at") or 0):.0f}s')
                    except Exception:
                        holder = ''
                    print(f'[sim-watchdog] pass lock held {time.time() - held_since:.0f}s '
                          f'(> {stale_s:.0f}s); wedged pass -- recycling sim loop '
                          f'(dormancy does not mask a held pass){holder}', flush=True)
            except AttributeError:
                pass
            # Error-storm signal (2026-12-26 overnight postmortem): a wedge
            # that fails EVERY pass (the _pr_mint_review_card lock leak froze
            # the tank 02:59-06:43 with this watchdog silent) produces no
            # successful tick, so `last` above goes stale -- but the
            # dormancy skip hides a stale tick exactly when the tank is
            # idle, which is when a silent wedge is most likely. A streak of
            # consecutive failed passes is never legitimate, awake or
            # dormant. The streak resets in the sim loop on any clean pass
            # and is cleared here after each recycle so the escalation
            # ladder counts recycles, not raw repeats.
            _streak = 0
            try:
                _streak = int(getattr(_sim_module, '_SIM_LOOP_HEALTH', {})
                              .get('error_streak') or 0)
            except Exception:
                _streak = 0
            if _streak >= 5:
                print(f'[sim-watchdog] pass error streak {_streak} (loop failing '
                      f'every cycle); recycling sim loop', flush=True)
                task.cancel()
                try:
                    await asyncio.wait_for(task, timeout=5.0)
                except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                    pass
                restarted = False
                try:
                    sim_holder['task'] = asyncio.create_task(_sim_module._sim_loop())
                    restarted = True
                    _sim_module._SIM_LOOP_HEALTH['error_streak'] = 0
                except Exception as e:
                    print(f'[sim-watchdog] restart failed: {e}', flush=True)
                try:
                    _sim_watchdog_note_failure(
                        'error-storm', f'{_streak} consecutive failed passes',
                        restarted)
                except Exception as e:
                    print(f'[sim-watchdog] note failure error: {e}', flush=True)
                _sim_watchdog_maybe_hard_exit('error-storm')
                continue
            if held_wedge or (last and not _dormant()):
                gap = time.time() - (held_since if held_wedge else last)
                if gap > stale_s:
                    print(f'[sim-watchdog] tick stale {gap:.0f}s (> {stale_s:.0f}s); recycling sim loop', flush=True)
                    task.cancel()
                    try:
                        await asyncio.wait_for(task, timeout=5.0)
                    except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                        pass
                    restarted = False
                    try:
                        sim_holder['task'] = asyncio.create_task(_sim_module._sim_loop())
                        restarted = True
                    except Exception as e:
                        print(f'[sim-watchdog] restart failed: {e}', flush=True)
                    try:
                        _sim_watchdog_note_failure(
                            'stale', f'no successful tick for {gap:.0f}s', restarted)
                    except Exception as e:
                        print(f'[sim-watchdog] note failure error: {e}', flush=True)
                    _sim_watchdog_maybe_hard_exit('stale', gap_s=gap)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f'[sim-watchdog] error: {e}', flush=True)


def _sim_watchdog_exit(code=70):
    """The actual process exit, one seam so tests can observe the escalation
    without killing the pytest runner."""
    os._exit(code)


def _sim_watchdog_maybe_hard_exit(kind, gap_s=None):
    """Last rung of the escalation ladder (operator, 2026-12-30): when a
    stale episode has survived the hard-exit staleness cap AND at least
    _SIM_WATCHDOG_HARD_EXIT_RESTARTS recycle attempts, the in-process
    watchdog cannot fix it -- a to_thread pass wedged on a DB link is
    uncancellable, and the pile-up guard keeps every fresh pass out while
    the old one blocks. systemd restarts this service with Restart=always,
    so the honest escalation is a hard exit: fresh process, cleared threads,
    warm boot in ~5s. Never called while dormant, and never before the
    restart counter (reset on the next healthy tick) crosses the threshold."""
    restarts = 0
    try:
        restarts = int(_SIM_WATCHDOG_RESTARTS)
    except Exception:
        pass
    if restarts < _SIM_WATCHDOG_HARD_EXIT_RESTARTS:
        return False
    if gap_s is not None and gap_s < _SIM_WATCHDOG_HARD_EXIT_S:
        return False
    # Under pytest the watchdog records the escalation but never kills the
    # runner (the suite drives real stale episodes with tiny intervals and
    # simulated gaps; exit code 70 would end the CI job, live 2026-12-30).
    test_mode = globals().get('_state_io_test_mode')
    if callable(test_mode) and test_mode():
        print(f'[sim-watchdog] hard-exit escalation SURPRESSED under the '
              f'test sandbox ({kind}, restarts={restarts}, gap={gap_s})',
              flush=True)
        return True
    body = (f'{kind} episode survived {restarts} recycles'
            + (f' and {gap_s:.0f}s of staleness' if gap_s is not None else '')
            + ' -- exiting so systemd restarts the process with clean '
              'threads. (Nothing in-process can cancel a wedged pass.)')
    print(f'[sim-watchdog] HARD EXIT: {body}', flush=True)
    try:
        from integrations.notify import send_player_telegram_sync
        send_player_telegram_sync('[AI Think Tank] sim loop hard-exit', body)
    except Exception as e:
        print(f'[sim-watchdog] hard-exit notify failed: {e}', flush=True)
    _sim_watchdog_exit(70)  # systemd Restart=always brings the tank back in seconds
    return True  # reached only when the exit seam is mocked in tests


def _ensure_runtime_schemas():
    """Create module-owned tables on every boot path. init_db() only runs under
    the __main__ path, not `uvicorn serve:app`."""
    with _db() as conn:
        tank_accounts.ensure_schema(conn)
        captcha.ensure_schema(conn)
        import server.migrations as _migrations
        _migrations.apply(conn)
