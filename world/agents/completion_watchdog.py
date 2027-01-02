"""Keep unfinished delivery connected to work, review, or an explicit blocker."""
import time

ACTIVE = ('walking', 'working', 'needs_review')
TERMINAL = ('done', 'cancelled', 'abandoned')
# A blocked story that never receives human input cannot sit open forever.
# After this long (or after the retry budget), the watchdog closes it as
# cancelled so the board converges instead of collecting permanent blockers.
RECOVERY_BLOCK_TTL_MS = 24 * 60 * 60 * 1000


def budget_only_stops(control):
    return control.get('approvalPreset') == 'always' and control.get('budgetOnlyStops') is True


def build_relation_index(state):
    """One O(n) grouping of review/investigation relations, built once per
    step() pass. The 2026-11-05 freeze: with 1,100+ live tasks the old
    per-task full scans made each tick O(n^2) -- the sim thread spun at 100%
    CPU inside related() and the tick went stale. The index holds OBJECT
    references only; callers still read live fields (status, libraryPath,
    createdAt) at use time, so mid-pass mutations stay visible."""
    children, queued, done_replacements = {}, {}, {}
    for t in (state.get('tasks') or {}).values():
        if not isinstance(t, dict):
            continue
        for field in ('reviewOf', 'investigationOf'):
            parent = t.get(field)
            if parent:
                children.setdefault(parent, []).append(t)
        if t.get('investigationOf') and t.get('libraryPath'):
            done_replacements.setdefault(t['investigationOf'], []).append(t)
    for q in state.get('workQueue') or []:
        if not isinstance(q, dict):
            continue
        for field in ('reviewOf', 'investigationOf'):
            parent = q.get(field)
            if parent:
                queued.setdefault(parent, []).append(q)
    return {'children': children, 'queued': queued,
            'done_replacements': done_replacements}


def related(state, task, index=None):
    tid = task['id']
    if index is not None:
        return (index['children'].get(tid, []),
                index['queued'].get(tid, []))
    # Direct callers (tests, one-off probes): the original full scan.
    children = [t for t in (state.get('tasks') or {}).values()
                if t.get('reviewOf') == tid or t.get('investigationOf') == tid]
    queued = [q for q in state.get('workQueue') or []
              if q.get('reviewOf') == tid or q.get('investigationOf') == tid]
    return children, queued


def block(task, reason, now_ms=None):
    task.update(status='blocked', manualAttention=True, blockedReason='completion_recovery',
                failNote=reason, nextAction=reason,
                blockedAt=now_ms or int(time.time() * 1000))
    task.setdefault('_peerGate', {})['escalated'] = True


def terminalize(task, reason, now_ms):
    """Close a story that exhausted automatic recovery. Terminal, not blocked:
    the board must converge to zero instead of accumulating permanent blockers."""
    task.update(status='cancelled', closedAt=now_ms,
                statusReason='recovery_exhausted', manualAttention=False,
                deliveryState='cancelled', note=reason,
                nextAction='Closed after recovery attempts were exhausted.')
    task.pop('_peerRepairPending', None)
    task.pop('_peerGate', None)


def sweep_stale_repair_flags(state):
    """A terminal task keeps _peerRepairPending only while a repair or
    investigation child is actually live. The flag gates the
    failed->repairing flip, which already requires a running or queued child,
    so a flag with nothing in flight is stale: nothing ever clears it, and
    the archive split must not drop a recovering parent, so the dead card
    sits in the live blob forever (probe finding F-C, 2026-10-28: 156 dead
    tasks carried the flag from recoveries that ended days earlier). Popping
    it changes no live behavior: a NEW repair re-sets the flag when queued."""
    tasks = state.get('tasks') or {}
    live_parents = set()
    for child in tasks.values():
        if not isinstance(child, dict) or child.get('status') not in ('walking', 'working', 'needs_review'):
            continue
        for field in ('reviewOf', 'investigationOf'):
            parent = child.get(field)
            if parent:
                live_parents.add(parent)
    for item in state.get('workQueue') or []:
        if not isinstance(item, dict) or item.get('taskType') in ('review', 'qa'):
            continue
        for field in ('reviewOf', 'investigationOf'):
            parent = item.get(field)
            if parent:
                live_parents.add(parent)
    for task in tasks.values():
        if (isinstance(task, dict) and task.get('_peerRepairPending')
                and task.get('status') in ('failed', 'cancelled', 'quarantined', 'abandoned', 'done')
                and task.get('id') not in live_parents):
            task.pop('_peerRepairPending', None)


def step(state, now_ms=None, observe_only=True):
    import sim
    if not any(t.get('status') not in TERMINAL for t in (state.get('tasks') or {}).values()):
        return
    if not observe_only:
        sweep_stale_repair_flags(state)
    now = int(time.time() * 1000) if now_ms is None else now_ms
    control = state.setdefault('completionControl', {})
    control.setdefault('enabled', False if observe_only else True)
    control.setdefault('maxConcurrentStories', 5)
    control.setdefault('maxRecoveryAttempts', 3)
    control.setdefault('retryBaseMs', 30000)
    control.setdefault('maxRecoveriesPerTick', 2)
    index = build_relation_index(state)
    recovered = 0
    for task in list((state.get('tasks') or {}).values()):
        status = task.get('status')
        if status in TERMINAL:
            continue
        if status == 'blocked' and task.get('blockedReason') == 'completion_recovery':
            record = task.get('completionRecovery') or {}
            attempts = int(record.get('attempts') or 0)
            blocked_at = int(task.get('blockedAt') or 0)
            if (attempts >= int(control.get('maxRecoveryAttempts') or 3)
                    or (blocked_at and now - blocked_at > RECOVERY_BLOCK_TTL_MS)):
                terminalize(task, 'Automatic recovery exhausted after the retry limit.', now)
                continue
        children, queued = related(state, task, index=index)
        active = [t for t in children if t.get('status') in ACTIVE]
        repair_running = any(t.get('taskType') not in ('review', 'qa')
                             and t.get('status') in ('walking', 'working') for t in children)
        repair_queued = any(q.get('taskType') not in ('review', 'qa') for q in queued)
        if (not observe_only and status == 'failed' and task.get('_peerRepairPending')
                and (repair_running or repair_queued)
                and not task.get('manualAttention') and not task.get('budgetExhausted')
                and not (task.get('_peerGate') or {}).get('escalated')):
            task['status'] = status = 'repairing'
        if (not observe_only and task.get('investigationOf')
                and status in ('repairing', 'investigating') and not active and not queued
                # A code-class story's approval gate (requiredApprovals) must
                # never be bypassed by a recovered report: DEV-150's v14 story
                # closed 'done' with 0/2 approvals while its reviews were
                # send-backing on real defects (2026-11-03). Only stories
                # without an approval requirement may complete this way.
                and not int((task.get('_peerGate') or {}).get('requiredApprovals') or 0)):
            completed_repairs = [t for t in children if (t.get('reviewOf') == task['id'] or t.get('investigationOf') == task['id'])
                                 and t.get('status') == 'done' and t.get('libraryPath')
                                 and t.get('taskType') not in ('review', 'qa')]
            if completed_repairs:
                latest = max(completed_repairs, key=lambda t: t.get('createdAt') or 0)
                task.update(status='done', libraryPath=latest['libraryPath'],
                            deliveryState='completed', manualAttention=False,
                            note='Investigation follow-up completed; saved report still does not approve the original deliverable.')
                continue
            replacements = [t for t in index['done_replacements'].get(task.get('investigationOf'), [])
                            if t.get('status') == 'done'
                            and (t.get('createdAt') or 0) > (task.get('createdAt') or 0)]
            if replacements:
                latest = max(replacements, key=lambda t: t.get('createdAt') or 0)
                task.update(status='cancelled', supersededBy=latest['id'],
                            deliveryState='superseded', manualAttention=False,
                            note='Superseded by completed investigation ' + latest['id'] + '; original story still requires review.')
                continue
        signature = (status, task.get('libraryPath'), tuple((t['id'], t.get('status')) for t in children), len(queued))
        stamp = repr(signature)
        if task.get('_completionSignature') != stamp:
            task.update(_completionSignature=stamp, lastProgressAt=now)
        try:
            import code_director
            validation = code_director.validation_progress(state, task)
        except ImportError:
            validation = None
        if validation:
            task['deliveryState'], task['nextAction'] = validation
            continue
        # A card the recovery machinery parked ITSELF (block() stamps
        # manualAttention + escalated) must stay retryable: the retry branch
        # below is the only actor that consumes nextAttemptAt, so the frozen
        # guard would otherwise skip every recovery block forever -- the card
        # neither retries nor (before the 24h TTL) terminalizes. Dead state,
        # the 2027-01-02 dispatch-wedge core (issue #174): staffed fix cards
        # froze for hours while new waves ran. Budget decisions, missing
        # inputs, and formatting storms are re-checked INSIDE the retry
        # branch, and attempts/TTL terminalize above, so re-admitting a
        # self-parked card cannot loop unbounded.
        self_parked = (status == 'blocked'
                       and task.get('blockedReason') == 'completion_recovery')
        frozen = (task.get('manualAttention')
                  or (task.get('_peerGate') or {}).get('escalated')
                  or status == 'blocked') and not self_parked
        task['deliveryState'] = ('blocked' if frozen else 'awaiting_review' if status == 'needs_review'
                                 else 'actively_working' if status in ('walking','working') or active
                                 else 'queued' if queued else 'stalled')
        task['nextAction'] = ('Resolve the recorded blocker using story guidance.' if frozen else
                              'Finish the current work and run its acceptance checks.' if active or status in ('walking','working') else
                              'Dispatch the queued follow-up.' if queued else
                              'Obtain independent reviewer decisions.' if status == 'needs_review' else
                              'Recover the missing follow-up for this story.')
        if observe_only:
            continue
        if not control.get('recoverHistorical'):
            created = task.get('createdAt') or 0
            if created and created < control.get('recoverySince', 0):
                continue
        if not control['enabled'] or frozen or task.get('reviewOf') or task.get('investigationOf') or queued or active:
            continue
        if status not in ('investigating', 'recovery_planned', 'repairing') \
                and not (status == 'failed' and task.get('_peerRepairPending')) \
                and not self_parked:
            if status == 'failed' and not task.get('boardClearedAt'):
                block(task, 'Choose a recovery action for the failed story. ' + str(task.get('failNote') or 'Inspect its execution evidence.'))
            continue
        record = task.setdefault('completionRecovery', {'attempts': 0})
        if task.get('budgetExhausted') or any(t.get('budgetExhausted') for t in children):
            block(task, 'Recovery needs a budget decision; automatic retries cannot increase the task budget.')
            continue
        if record['attempts'] >= control['maxRecoveryAttempts'] and not budget_only_stops(control):
            terminalize(task, 'Automatic recovery made no completion after the retry limit.', now)
            continue
        if record.get('nextAttemptAt', 0) > now or recovered >= control['maxRecoveriesPerTick']:
            task['nextAction'] = 'Retry recovery after the scheduled backoff.'
            continue
        kind = task.get('reviewFailureKind')
        failure = str(task.get('failNote') or '').lower()
        if (kind == 'missing_inputs' or any(w in failure for w in ('credentials', 'not configured', 'missing human decision'))) and not budget_only_stops(control):
            block(task, 'Supply the missing inputs before this story can continue. ' + str(task.get('failNote') or ''))
            continue
        if status == 'investigating':
            investigations = [t for t in children if t.get('investigationOf') == task['id']]
            latest = max(investigations, key=lambda t: t.get('createdAt') or 0) if investigations else None
            if latest and latest.get('status') == 'done':
                task.update(status='recovery_planned', investigationReport=latest.get('libraryPath'))
            else:
                task.pop('recoveryStaffed', None)
                import village.recovery_staffing as recovery_staffing
                recovery_staffing.step(state)
                # Fresh scan, not the pass-start index: staffing may have
                # queued the repair item seconds ago, inside this very pass.
                queued_now = [q for q in state.get('workQueue') or []
                              if q.get('reviewOf') == task['id']
                              or q.get('investigationOf') == task['id']]
                if not queued_now:
                    block(task, 'Assign an available recovery owner and worker to investigate this story.')
                record.update(attempts=record['attempts'] + 1, nextAttemptAt=now + min(900000, control['retryBaseMs'] * 2 ** min(record['attempts'], 6)))
                recovered += 1
                continue
        owner = task.get('originalAssignedTo') or task.get('assignedTo')
        if owner not in (state.get('agents') or {}):
            block(task, 'Assign an existing worker to recover this story.')
            continue
        task['assignedTo'] = owner
        if not task.get('_peerGate'):
            task['_peerGate'] = {'escalated': False}
        if kind in ('invalid_response', 'service_unavailable') or 'review validation failed' in failure:
            gate = task.setdefault('_peerGate', {})
            if gate.get('formatFailures', 0) >= 3 and not budget_only_stops(control):
                block(task, 'Review response formatting failed three times. Fix the review service and explicitly retry review; another investigation is not new validation evidence.')
                continue
            gate.update(formatFailures=0, serviceFailures=0, inputFailures=0)
            task.update(status='needs_review', reviewFailureKind=kind or 'invalid_response')
            sim._enter_peer_review(state, task, now)
        else:
            rationale = str(task.get('failNote') or 'Complete the original acceptance criteria.')
            if task.get('investigationReport'):
                rationale += '\nRead the recovery diagnosis: ' + task['investigationReport']
            if not can_start(state, {'reviewOf': task['id'],
                                     'budgetUsd': task.get('budgetUsd')}):
                block(task, 'Story spend reached its cap; clear or raise the budget before retrying.')
                continue
            sim._queue_peer_repair(state, task, rationale)
            task['status'] = 'repairing'
        # Fresh queued scan: _queue_peer_repair may have added the item
        # seconds ago, inside this same pass; the pass-start index cannot
        # see it and would falsely block the story.
        children = index['children'].get(task['id'], [])
        queued = [q for q in state.get('workQueue') or []
                  if q.get('reviewOf') == task['id']
                  or q.get('investigationOf') == task['id']]
        delay = min(900000, control['retryBaseMs'] * 2 ** min(record['attempts'], 6))
        for item in queued:
            item['notBefore'] = max(item.get('notBefore') or 0, now + delay)
            item['taskMasterWork'] = True
        record.update(attempts=record['attempts'] + 1, nextAttemptAt=now + delay)
        recovered += 1
        if not queued and not any(t.get('status') in ACTIVE for t in children):
            block(task, 'Recovery could not queue work; assign an available worker or reviewer.')
        else:
            task.update(deliveryState='queued', nextAction='Run the linked recovery and submit the original story for review.')
    control.update(lastCheckedAt=now, recoveredThisTick=recovered)


def can_start(state, item):
    """Recovery/review can finish admitted stories even when the WIP cap is full."""
    parent = __import__('agents.story_tracking', fromlist=['*']).root(state, item)
    cap = parent.get('budgetUsd')
    if parent.get('budgetExhausted') or (isinstance(cap, (int, float)) and cap > 0
            and float(parent.get('storySpendUsd') or 0) >= cap):
        return False
    request_id = parent.get('requestId') or parent.get('workOrderId')
    request = next((r for r in state.get('backlogRequests', []) if r.get('id') == request_id), {})
    request_cap = request.get('requestBudgetUsd')
    used = (state.get('storyCostTracking') or {}).get('requests', {}).get(request_id, {}).get('used', 0)
    if request_cap is not None and used >= request_cap:
        return False
    if item.get('reviewOf') or item.get('investigationOf'):
        return True
    if not (state.get('completionControl') or {}).get('enabled'):
        return True
    limit = (state.get('completionControl') or {}).get('maxConcurrentStories', 5)
    count = sum(t.get('status') in ('walking', 'working', 'needs_review', 'repairing', 'investigating')
                and not t.get('reviewOf') and not t.get('investigationOf') and not t.get('manualAttention')
                for t in (state.get('tasks') or {}).values())
    return count < limit


def complete_spike_repair(parent, result, now_ms):
    """Spikes finish with saved findings; delivery stories still require review."""
    if (parent.get('taskType') != 'spike' or not result.get('ok', True)
            or not result.get('libraryPath') or not str(result.get('note') or '').strip()
            or parent.get('manualAttention') or (parent.get('_peerGate') or {}).get('escalated')):
        return False
    parent.update(status='done', completedAt=now_ms, failNote=None,
                  libraryPath=result['libraryPath'], note=result['note'])
    parent.pop('_peerRepairPending', None)
    return True


def observe(state, now_ms=None):
    """Pass 1: compute delivery state and story visibility only.

    No status changes, no repair/investigation queueing, no blocking, no email.
    """
    return step(state, now_ms=now_ms, observe_only=True)
