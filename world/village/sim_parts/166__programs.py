"""Programs engine (2026-11-07): the roll-up + owner cards.

Counterpart to serve_parts/430_programs.py, which stores state['programs'].
Each sim pass this engine:
  * derives per-piece status (unminted / queued / live status) from the
    workQueue + tasks by title match, and persists it onto the program;
  * mints the owner's PLANNING card once (confer with the senior directors,
    create teams under the right senior directors, break the pieces into
    sprints; overlapping pieces may be pulled from the shared backlog by
    teams already working the overlap; peer approvals apply);
  * when every piece has landed done/validated, stamps the program and
    mints the owner's CHANGE-REQUEST card (create the selfedit push
    window(s): one CR, or several given the scale).

Directors own sprint/team creation -- the engine never mints piece cards
itself, so the program cannot bypass the org's authority layers.
"""
import time

_PROGRAM_DONE_STATUSES = {'done'}
_PROGRAM_OPEN_STATUSES = {
    'queued', 'waiting', 'walking', 'working', 'assigned', 'needs_review',
    'blocked', 'failed', 'repairing',
}


def _program_piece_states(program, state):
    """Match each piece spec to its live/queued card by title. Returns
    (states, all_done) where states maps title -> (state, taskId)."""
    tasks = state.get('tasks') or {}
    queue = state.get('workQueue') or []
    _OPEN = ('working', 'walking', 'queued', 'repairing',
             'needs_review', 'investigating', 'recovery_planned')
    by_title = {}
    for t in tasks.values():
        if not (isinstance(t, dict) and t.get('title')):
            continue
        # Repair chains carry 'Fix: '/'Review: ' prefixes over the root
        # card's title; a piece completed inside its fix chain must roll up
        # to that piece (PROG-1D's fix card completed while the piece still
        # read 'failed').
        root = _fix_title_root(t['title']) or t['title']
        prior = by_title.get(root)
        if prior is None:
            by_title[root] = t
            continue
        # An open card outranks anything; among the rest, newest wins --
        # the roll-up must not report a piece from its FIRST stale card
        # while a live retry runs under the same title.
        p_open = prior.get('status') in _OPEN
        t_open = t.get('status') in _OPEN
        if t_open and not p_open:
            by_title[root] = t
        elif t_open == p_open:
            if int(t.get('createdAt') or 0) > int(prior.get('createdAt') or 0):
                by_title[root] = t
    states = {}
    all_done = True
    for piece in (program.get('pieces') or []):
        title = piece.get('title')
        t = by_title.get(_fix_title_root(title) or title)
        if t is None:
            if any(q.get('title') == title for q in queue):
                states[title] = ('queued', None)
            else:
                states[title] = ('unminted', None)
            all_done = False
            continue
        st = t.get('status')
        if st in _PROGRAM_DONE_STATUSES:
            # A done card stamps its piece done only when it actually
            # delivered something (prog-2, 2026-11-08: cards closed with an
            # empty reportPath and no artifact, the piece roll-up read them
            # as landed, and an honest agent then refused to file the change
            # request on a false premise). reportPath / writtenPy /
            # artifactExists are the completion gate's own evidence fields.
            delivered = (bool(t.get('reportPath'))
                         or bool(t.get('writtenPy'))
                         or t.get('artifactExists') is True)
            if delivered:
                states[title] = ('done', t.get('id'))
            else:
                states[title] = ('unverified', t.get('id'))
                all_done = False
        elif st in _PROGRAM_OPEN_STATUSES:
            states[title] = (st, t.get('id'))
            all_done = False
        else:  # cancelled / abandoned: needs the owner's attention
            states[title] = (st or 'unknown', t.get('id'))
            all_done = False
    return states, all_done


def _program_card_item(program, kind, instructions, now_ms):
    if kind == 'PLAN':
        title = f"[{kind}] Program {program.get('id')}: {program.get('title')}"
    elif kind == 'EXECUTE':
        title = (f"[{kind}] Program {program.get('id')}: "
                 f"{program.get('title')}")
    else:
        title = f"[CHANGE-REQUEST] Program {program.get('id')}: {program.get('title')}"
    return {
        'title': title,
        'room': None,
        'instructions': instructions,
        'taskType': 'report',
        'deliverable': 'report',
        'assignedTo': program.get('ownerAgentId'),
        # directedTo is the FLAG for "named owner, wait for her" only when a
        # real agent id rides along. A bare True with assignedTo=None made
        # _assign_due_item return _ASSIGN_WAIT forever (2026-11-17: the
        # [PROG-1D] card jammed the whole queue head for 19h that way).
        'directedTo': bool(program.get('ownerAgentId')),
        'priority': 'high',
        'feature': f"program:{program.get('id')}:{kind.lower()}",
    }


def _program_cr_card_state(program, state):
    """The program's CHANGE-REQUEST card lifecycle: 'working' (live or
    queued), 'done' (completed), or 'dead' (cancelled/failed/abandoned:
    the CR card died and must be re-minted -- the status guard alone made
    a dead CR card strand the program in ready-for-cr forever)."""
    title = (f"[CHANGE-REQUEST] Program {program.get('id')}: "
             f"{program.get('title')}")
    tasks = state.get('tasks') or {}
    seen = False
    for t in tasks.values():
        if isinstance(t, dict) and t.get('title') == title:
            seen = True
            if t.get('status') == 'done':
                return 'done'
            if t.get('status') in ('working', 'queued', 'assigned',
                                   'walking', 'needs_review'):
                return 'working'
    return 'dead' if seen else 'unminted'


def _program_meeting_state(program, state):
    """The kickoff meeting card's lifecycle: 'working' (live or queued),
    'done' (completed -- pieces may mint), or 'dead' (cancelled/failed:
    nothing was ratified, the meeting must be convened again)."""
    title = f"[MEETING] {program.get('id')} kickoff: ownership and sequencing"
    tasks = state.get('tasks') or {}
    for t in tasks.values():
        if isinstance(t, dict) and t.get('title') == title:
            if t.get('status') == 'done':
                return 'done'
            if t.get('status') in ('failed', 'cancelled'):
                return 'dead'
            return 'working'
    return 'working'


def _program_stamp_piece_deps(program, state, states):
    """Piece-level dependsOn (a program-spec field) must reach the DEP GATE,
    which resolves TASK ids and issue keys only: a raw piece TITLE on a
    minted card reads absent forever, so the dependent either strands or
    runs before its prerequisite landed (live prog-4, 2026-12-30: the
    token-mint piece was minted and assigned while its console dependency
    had already died). The roll-up knows each piece's minted task id one
    pass after the mint, so it stamps the piece's still-QUEUED work entry
    (where the assignment gate runs) and its live task record with the
    resolved ids, once, and only when every named dependency is already
    landed or has a known id. A dep naming a piece this program does not
    hold contributes no edge (fail-open, like the DAG's unknown ids); a
    cycle in the spec stamps nothing."""
    for piece in (program.get('pieces') or []):
        dep_titles = [str(d) for d in (piece.get('dependsOn') or []) if d]
        if not dep_titles:
            continue
        title = piece.get('title')
        own = states.get(title) or (None, None)
        dep_ids, waiting = [], False
        for dep in dep_titles:
            st = states.get(dep)
            if st is None:
                continue      # unknown piece: no edge, fail-open
            if st[0] == 'done':
                continue      # already landed: no edge needed
            if st[1]:
                dep_ids.append(st[1])
            else:
                waiting = True  # not minted yet: stamp on a later pass
                break
        if waiting or not dep_ids:
            continue
        if own[1] and _dependency_would_cycle(state, own[1], dep_ids):
            continue
        for q in (state.get('workQueue') or []):
            if isinstance(q, dict) and q.get('title') == title \
                    and not q.get('dependsOn'):
                q['dependsOn'] = list(dep_ids)
        if own[1]:
            t = (state.get('tasks') or {}).get(own[1])
            if isinstance(t, dict) and not t.get('dependsOn'):
                t['dependsOn'] = list(dep_ids)


def _programs_pass(state, now_ms=None):
    """Roll every program up and mint the owner cards at the two lifecycle
    edges (planning, change request). Returns the number of cards minted."""
    now_ms = int(now_ms or time.time() * 1000)
    programs = state.get('programs') or []
    if not isinstance(programs, list):
        return 0
    minted = 0
    for program in programs:
        if not isinstance(program, dict) or program.get('status') == 'closed':
            continue
        states, all_done = _program_piece_states(program, state)
        _program_stamp_piece_deps(program, state, states)
        program['pieceStatus'] = {t: s[0] for t, s in states.items()}
        program['rolledUpAtMs'] = now_ms
        owner = program.get('ownerAgentId')
        if not owner:
            continue
        directors = {t.get('id'): t.get('directorId')
                     for t in (state.get('teams') or [])
                     if isinstance(t, dict)}
        by_title = {p.get('title'): p for p in (program.get('pieces') or [])}
        piece_lines = '\n'.join(
            '- ' + t + ' (team: '
            + ((by_title.get(t) or {}).get('teamId') or 'unassigned') + ')'
            for t in states)
        if not program.get('planningCardMinted'):
            instructions = (
                "You own this program -- and you are the CHIEF OF STAFF: your "
                "job is to convene and delegate, not to do the analysis "
                "yourself. The senior directors decide the how:\n"
                "1. File a MEETING card for the senior directors with the "
                "pieces below and the goal: each senior director reviews the "
                "pieces, claims the ones in their lane, and proposes how "
                "their piece should be incorporated/integrated (tests, "
                "approvals, sequencing) -- then you consolidate their "
                "responses into the plan.\n"
                "2. Write the consolidated plan as a Library report with "
                "write_report (meeting notes, sprint breakdown, sequencing, "
                "per-piece acceptance). NEVER overwrite a report you already "
                "wrote: one file per artifact, and re-read it after writing "
                "to verify what landed. Plans do NOT need self_edit or any "
                "state surgery -- team and sprint creation happens through "
                "normal governance (refinement, issues, director-authored "
                "sprint cards).\n"
                "3. Teams and sprints are created by the owning senior "
                "directors under you, not by you alone; where pieces "
                "overlap, teams pull from the shared backlog.\n"
                "4. Sequencing: pieces with dependencies must wait for them.\n"
                "5. Every code piece needs peer approvals and must land as a "
                "staged, gated change; the change request(s) come only after "
                "everything is done and validated, and a change request is "
                "only successful when CI is green.\n\n"
                f"Pieces:\n{piece_lines}\n\n"
                + (('Goal: ' + (program.get('goal') or '') + '\n') if program.get('goal') else '')
                + (('Context files: ' + ', '.join('library/' + f for f in program.get('contextFiles') or [])
                    + '\n') if program.get('contextFiles') else ''))
            minted += queue_work(state, [
                _program_card_item(program, 'PLAN', instructions, now_ms)])
            program['planningCardMinted'] = True
            program['status'] = 'planning-card-minted'
            _log_governance(state, None, 'program_planning_card_minted',
                            {'id': program.get('id'), 'owner': owner})
        elif program.get('status') == 'planning-card-minted' \
                and not program.get('meetingCardMinted'):
            # The plan landed. The owner CANNOT file the meeting card
            # herself (worker/director lanes refuse commit-tier api_call;
            # verified in prog-2's EXECUTE report) and the engine is the
            # only card-minting lane left -- so the engine convenes the
            # senior-director meeting on the owner's behalf, exactly as the
            # plan specifies. Governance stays real: the meeting ratifies
            # ownership; the engine only performs the mechanical mint.
            attendees = []
            for rid in governance.village_chief_ids(state):
                if rid not in attendees:
                    attendees.append(rid)
            for tid in governance.team_director_ids(state):
                if tid and tid not in attendees:
                    attendees.append(tid)
            if owner not in attendees:
                attendees.append(owner)
            instructions = (
                "Program kickoff meeting for " + program.get('id') + " ("
                + (program.get('title') or '') + "):\n"
                "1. Review the pieces below against the program goal and its "
                "context files.\n"
                "2. RATIFY per-piece ownership: each senior director claims "
                "the pieces in their lane; where no one claims a piece it "
                "returns to the shared backlog.\n"
                "3. Confirm the teams needed under each owning director.\n"
                "4. Write the minutes into this card's note: the ownership "
                "table and the sequencing decisions. The engine mints the "
                "piece cards to the owning directors once this meeting "
                "completes.\n\n"
                f"Pieces:\n{piece_lines}\n\n"
                + (('Goal: ' + (program.get('goal') or '') + '\n') if program.get('goal') else '')
                + (('Context files: ' + ', '.join('library/' + f for f in program.get('contextFiles') or [])
                    + '\n') if program.get('contextFiles') else ''))
            # Scheduler rules (collaboration layer, 2026-12-10): a deferred
            # kickoff (solo ceremony-busy attendee) returns None -- the card
            # is NOT minted this pass; the flag stays False so the next pass
            # retries the convene.
            kickoff_card = queue_meeting(
                state,
                title=f"[MEETING] {program.get('id')} kickoff: ownership "
                      f"and sequencing",
                room='pressoffice',
                instructions=instructions,
                # Slice 3.5: the kickoff meeting request carries a
                # description (the why) distinct from the agenda above.
                description=(
                    f"Kickoff of MOONSHOT program {program.get('id')} ("
                    + (program.get('title') or '') + "). The planning card "
                    "landed; this meeting ratifies per-piece ownership and "
                    "sequencing before the engine mints the piece cards."),
                goal=program.get('goal'),
                attendees=attendees,
                facilitator_id=owner,
                assigned_to=owner)
            if kickoff_card is not None:
                minted += 1
            # Only a MINTED card flips the flag; a deferred convene retries
            # on the next pass (the flag gate at :218 requires it False).
            program['meetingCardMinted'] = kickoff_card is not None
            _log_governance(state, None, 'program_meeting_card_minted',
                            {'id': program.get('id'), 'owner': owner,
                             'attendees': len(attendees)})
        elif program.get('status') == 'planning-card-minted' \
                and program.get('meetingCardMinted') \
                and not program.get('piecesMinted'):
            meeting = _program_meeting_state(program, state)
            if meeting == 'dead':
                # The kickoff died (cancel/failed) without ratifying
                # anything: convene it again rather than minting pieces
                # into an unratified org (prog-2's first meeting was
                # walk-cancelled and the pieces minted on that cancel).
                program['meetingCardMinted'] = False
                continue
            if meeting != 'done':
                continue
            # The kickoff meeting completed: mint each piece card, directed
            # to the owning team's director (the meeting's ratified owner;
            # unclaimed pieces go to the shared backlog unassigned).
            items = []
            for piece in (program.get('pieces') or []):
                title = piece.get('title')
                if not title:
                    continue
                assignee = directors.get(piece.get('teamId'))
                items.append({
                    'title': title,
                    'room': None,
                    'instructions': (
                        "Program piece for " + program.get('id') + ". Your "
                        "team owns this piece (ratified at the kickoff "
                        "meeting). Author your sprint for it, then do the "
                        "work; peer approvals and a staged, gated change "
                        "apply to code pieces."),
                    'goal': program.get('goal'),
                    'projectLabel': f"program:{program.get('id')}",
                    'priority': WORK_PRIORITY['high'],
                    'taskType': piece.get('taskType') or 'code',
                    'deliverable': piece.get('deliverable') or 'code',
                    'assignedTo': assignee,
                    'directedTo': bool(assignee),
                })
            if items:
                minted += queue_work(state, items)
                program['piecesMinted'] = True
                _log_governance(state, None, 'program_pieces_minted',
                                {'id': program.get('id'),
                                 'pieces': len(items)})
        elif program.get('piecesMinted') and program.get('meetingCardMinted') \
                and not all_done:
            # A piece whose card died (blocked/failed/cancelled) gets ONE
            # re-mint per cooldown window. The pattern-suppression gate
            # (070__fire_decision) still stops genuine contract-failure
            # loops; this covers infrastructure deaths (restart churn,
            # provider timeouts) that left the program stranded.
            reissues = program.setdefault('pieceReissues', {})
            cooldown_ms = 30 * 60 * 1000
            items = []
            for piece in (program.get('pieces') or []):
                title = piece.get('title')
                if not title:
                    continue
                st_, _tid = states.get(title, ('unminted', None))
                if st_ not in ('blocked', 'failed', 'cancelled', 'abandoned'):
                    continue
                last = int(reissues.get(title) or 0)
                if last and now_ms - last < cooldown_ms:
                    continue
                reissues[title] = now_ms
                # Artifact handover (operator, 2026-12-29, prog-3): a
                # "pick the work up" instruction with no pointer to the
                # dead attempt's artifacts re-failed identically on every
                # cooldown (live: the webhook fix ran in a sandbox without
                # the module, and every review seat graded repo docs).
                # Hand the next worker what the previous card recorded:
                # workspace checkpoints, the .py files it wrote, the saved
                # report path, and the sandbox id it ran in. Machine
                # identifiers only -- no free-text notes cross over.
                prev = (state.get('tasks') or {}).get(_tid) or {}
                _handover = []
                for _hf in ('stagedWorkspace', 'lastFailedWorkspace',
                            'sandboxId', 'reportPath', 'libraryPath'):
                    _hv = prev.get(_hf)
                    if _hv:
                        _handover.append(f'{_hf}={_hv}')
                if prev.get('writtenPy'):
                    _handover.append('written files: '
                                     + ', '.join(str(w) for w in
                                                 prev['writtenPy'][:8]))
                if _handover:
                    instructions = (
                        "Re-issue of a program piece for "
                        + program.get('id') + "; the previous card ("
                        + str(_tid or '') + ") died " + st_
                        + " without completing. RESUME, don't restart: "
                        "known artifacts from that attempt: "
                        + '; '.join(_handover)
                        + ". Copy named files into your sandbox before "
                        "editing, and save the deliverable (reportPath) "
                        "so the completion gate and reviewers can see "
                        "it. Then author your sprint and do the piece; "
                        "peer approvals and a staged, gated change "
                        "apply to code pieces.")
                else:
                    instructions = (
                        "Re-issue of a program piece for "
                        + program.get('id') + "; the previous card ("
                        + str(_tid or '') + ") died " + st_
                        + " without completing and left no recorded "
                        "artifacts. Start from the piece spec, and save "
                        "the deliverable (reportPath) so the completion "
                        "gate and reviewers can see it. Then author "
                        "your sprint and do the piece; peer approvals "
                        "and a staged, gated change apply to code "
                        "pieces.")
                items.append({
                    'title': title,
                    'room': None,
                    'instructions': instructions,
                    'goal': program.get('goal'),
                    'projectLabel': f"program:{program.get('id')}",
                    'priority': WORK_PRIORITY['high'],
                    'taskType': piece.get('taskType') or 'code',
                    'deliverable': piece.get('deliverable') or 'code',
                    'assignedTo': directors.get(piece.get('teamId')),
                    # Same rule as _program_card_item: the flag only when the
                    # named owner resolved; a teamless piece must round-robin
                    # instead of waiting forever on a null pin.
                    'directedTo': bool(directors.get(piece.get('teamId'))),
                    # reissueOf marks the SAME work continuing (operator,
                    # 2026-12-29, prog-3): without it the card-dedup twin
                    # check counts the dead card itself as an open twin and
                    # swallows every re-mint -- a blocked piece card held its
                    # title and starved the program until the 2h blocked-dedup
                    # grace expired. Same contract as the stale sweep and the
                    # park promotion: the twin check must never strand a
                    # re-issue of a card this roll-up itself declared dead.
                    'reissueOf': _tid,
                })
            if items:
                minted += queue_work(state, items)
                _log_governance(state, None, 'program_pieces_reissued',
                                {'id': program.get('id'),
                                 'pieces': [i['title'][:40] for i in items]})
        elif program.get('status') != 'ready-for-cr' and all_done \
                and (program.get('pieces')):
            instructions = (
                "Every program piece has landed done/validated. Create the "
                "change request(s) now: stage the validated work and run the "
                "selfedit push window(s) with an independent validator -- one "
                "CR, or several given the scale. CI must be green after the "
                "push. When the push lands, close this program.")
            minted += queue_work(state, [
                _program_card_item(program, 'CHANGE-REQUEST', instructions, now_ms)])
            program['status'] = 'ready-for-cr'
            program['crRequested'] = True
            _log_governance(state, None, 'program_ready_for_cr',
                            {'id': program.get('id'), 'owner': owner})
        elif program.get('status') == 'ready-for-cr' and all_done \
                and program.get('crRequested'):
            # The CR card itself can die (cancel/failed) after ready-for-cr
            # was set; the one-shot status guard above would then strand the
            # program forever. Re-mint with the same 30-minute cooldown the
            # piece re-issue branch uses.
            cr_state = _program_cr_card_state(program, state)
            if cr_state in ('dead', 'unminted'):
                reissues = program.setdefault('pieceReissues', {})
                last = int(reissues.get('__change_request__') or 0)
                if not last or now_ms - last >= 30 * 60 * 1000:
                    reissues['__change_request__'] = now_ms
                    instructions = (
                        "Every program piece has landed done/validated. Create the "
                        "change request(s) now: stage the validated work and run the "
                        "selfedit push window(s) with an independent validator -- one "
                        "CR, or several given the scale. CI must be green after the "
                        "push. When the push lands, close this program.")
                    minted += queue_work(state, [
                        _program_card_item(program, 'CHANGE-REQUEST', instructions, now_ms)])
                    _log_governance(state, None, 'program_cr_card_reminted',
                                    {'id': program.get('id'), 'owner': owner,
                                     'state': cr_state})
    return minted
