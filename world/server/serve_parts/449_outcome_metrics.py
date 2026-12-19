# ---------------------------------------------------------------------------
# Outcome metrics (2026-11-18, Priority 5 of the coherence review): does the
# tank produce validated knowledge at reasonable cost, or merely activity?
# Everything here is computed from data the tank already records -- no new
# logging. Where a metric is NOT yet derivable (task reopen rate, duplicate
# work rate, human acceptance) it is reported under 'unavailable' with the
# reason, per the review's honesty bar: a missing metric stays missing, it
# is not approximated.
#
# operator/admin gated, read-only.
# ---------------------------------------------------------------------------
import statistics


def _knowledge_metrics(ledger, now_ms):
    import core.epistemics as epistemics
    items = ledger.get('items') or {}
    established = [it for it in items.values()
                   if it.get('status') == 'validated']
    corrob2 = [it for it in established
               if epistemics.independent_source_count(it) >= 2]
    hours = []
    for it in established:
        created = it.get('created_ts')
        if not created:
            continue
        for h in (it.get('history') or []):
            if h.get('to') == 'validated' and h.get('ts'):
                hours.append((h['ts'] - created) / 3600.0)
                break
    stale = [it for it in items.values()
             if epistemics.effective_status(it, now_ms) == 'stale']
    return {
        'itemsTotal': len(items),
        'establishedCount': len(established),
        'establishedWith2PlusSources': len(corrob2),
        'establishedCorroborationRate': round(len(corrob2) / len(established), 3)
            if established else None,
        'medianHoursUnknownToEstablished': round(statistics.median(hours), 2)
            if len(hours) >= 3 else None,
        'staleCount': len(stale),
    }


def _validation_metrics(ledger):
    validations = ledger.get('validations') or {}
    by_status = {}
    for v in validations.values():
        s = v.get('status') or 'unknown'
        by_status[s] = by_status.get(s, 0) + 1
    reviewed = by_status.get('reviewed', 0)
    rejected = by_status.get('rejected', 0)
    completed = by_status.get('completed', 0)
    decided = reviewed + rejected
    return {
        'validationsTotal': len(validations),
        'byStatus': by_status,
        'reviewGateRate': round(reviewed / decided, 3) if decided else None,
        'rejectionRate': round(rejected / decided, 3) if decided else None,
        'awaitingReview': completed,
    }


def _contradiction_metrics(ledger):
    contradictions = ledger.get('contradictions') or {}
    by_status = {}
    for c in contradictions.values():
        s = c.get('status') or 'unknown'
        by_status[s] = by_status.get(s, 0) + 1
    return {'contradictionsTotal': len(contradictions), 'byStatus': by_status}


def _routing_shadow_metrics():
    """The foundry pilot's agreement rate: how often the tiny net matches
    the live Jev lane. This is the promotion signal for fast-path routing."""
    try:
        with _db() as conn:
            rows = conn.execute(
                'SELECT details FROM action_log '
                "WHERE action = 'route_shadow_classified' "
                'ORDER BY ts DESC LIMIT 2000').fetchall()
    except Exception as e:  # noqa: BLE001 -- report, never blank the readout
        return {'error': str(e)}
    total = agree = 0
    for (details,) in rows:
        try:
            import json as _json
            d = _json.loads(details) if isinstance(details, str) else details
        except Exception:
            continue
        if isinstance(d, dict) and 'agree' in d:
            total += 1
            agree += 1 if d.get('agree') else 0
    if not total:
        return {'shadowRows': 0, 'agreeRate': None}
    return {'shadowRows': total, 'agree': agree,
            'agreeRate': round(agree / total, 3)}


def _spend_metrics():
    try:
        ledger = _spend_ledger_read() or {}
        used = 0.0
        calls = 0
        for bucket in ledger.values():
            if isinstance(bucket, dict):
                used += float(bucket.get('used', 0) or 0)
                calls += int(bucket.get('calls', 0) or 0)
        return ({'trackedSpendUsd': round(used, 4), 'pricedCalls': calls},
                None)
    except Exception as e:  # noqa: BLE001
        return None, str(e)


# ---------------------------------------------------------------------------
# Production trust map (2026-11-29, operator software-factory directive:
# "A real software factory ... knows what it can reliably produce, what an
# acceptable result costs, and when to stop"). Per change CLASS over a
# window: attempts, accept (done) rate, spend, cost per accepted result,
# and same-root reissue count. Computed ONLY from data the tank already
# records (task_archive blobs + kv_spend per-task entries) -- no new
# logging. Roots reduce 'Fix: X'/'fix-of-review' wrappers so a repair chain
# counts as ONE work item attempted N times.
_PROD_WINDOW_MS = 7 * 24 * 3600 * 1000
_PROD_MAX_ROWS = 600


def _prod_root(title):
    """Reduce a lifecycle title to the work item it is really about, so a
    repair chain ('Fix: Fix: X', fix-of-review wrappers) counts once."""
    text = str(title or '').strip()
    for _ in range(3):
        if text.startswith('Fix: '):
            text = text[5:].strip()
        elif text.startswith('Fix '):
            text = text[4:].strip()
        else:
            break
    lowered = text.lower()
    marker = 'fix issues found in review testing of'
    if marker in lowered:
        text = text[lowered.index(marker) + len(marker):]
        if text.startswith('"'):
            text = text[1:]
        if text.endswith('"'):
            text = text[:-1]
        text = text.strip()
        if text.startswith('Review: '):
            text = text[len('Review: '):]
    return text or (str(title or '').strip() or 'untitled')


def _prod_class(task):
    task_type = (task.get('taskType') or '').strip()
    title = task.get('title') or ''
    if task_type in ('review', 'qa') or title.startswith('Review:'):
        return 'review'
    if task_type in ('supervise', 'govern'):
        return task_type
    if (task_type == 'spike' or '[SPIKE]' in title or '[AUDIT]' in title
            or 'village scan' in title.lower()):
        return 'spike'
    if task_type == 'bug' or '[BUG]' in title:
        return 'bug'
    if title.startswith(('Fix:', 'Fix ')) \
            or 'Fix issues found in' in title:
        return 'repair'
    if task_type == 'report' or (task.get('deliverable') or '') == 'report':
        return 'report'
    return task_type or 'other'


def _production_metrics(archived, ledger, now_ms):
    cutoff = now_ms - _PROD_WINDOW_MS
    rows = []
    for task in archived.values():
        if not isinstance(task, dict):
            continue
        created = task.get('createdAt')
        if not created or int(created) < cutoff:
            continue
        rows.append(task)
    rows.sort(key=lambda t: int(t.get('createdAt') or 0), reverse=True)
    rows = rows[:_PROD_MAX_ROWS]
    by_class = {}
    root_seen = {}
    for task in rows:
        status = task.get('status') or 'unknown'
        if status == 'cancelled':
            continue
        cls = _prod_class(task)
        entry = by_class.setdefault(cls, {
            'attempts': 0, 'done': 0, 'spendUsd': 0.0, 'reissueExtras': 0})
        entry['attempts'] += 1
        if status == 'done':
            entry['done'] += 1
        bucket = ledger.get('__task__/' + str(task.get('id')))
        if isinstance(bucket, dict):
            entry['spendUsd'] += float(bucket.get('used') or 0)
        root = _prod_root(task.get('title'))
        key = (cls, root)
        root_seen[key] = root_seen.get(key, 0) + 1
    for (cls, _root), count in root_seen.items():
        if count > 1:
            by_class[cls]['reissueExtras'] += count - 1
    out = {}
    for cls, entry in sorted(by_class.items()):
        attempts = entry['attempts']
        done = entry['done']
        spend = round(entry['spendUsd'], 4)
        out[cls] = {
            'attempts': attempts,
            'accepted': done,
            'acceptRate': round(done / attempts, 3) if attempts else None,
            'spendUsd': spend,
            'spendPerAcceptedUsd': round(spend / done, 4) if done else None,
            'spendPerAttemptUsd': round(spend / attempts, 4)
                if attempts else None,
            'reissueExtras': entry['reissueExtras'],
        }
    return {
        'windowDays': _PROD_WINDOW_MS // 86400000,
        'sampledRows': len(rows),
        'classes': out,
        'limitations': [
            'accepted = archived status done; a done card that a reviewer '
            'or operator would still reject is not detectable here yet',
            'spend covers priced model calls only (kv_spend __task__ rows)',
            'cancelled cards are excluded from attempts entirely',
        ],
    }


_VERIFIER_WINDOW_MS = 7 * 24 * 3600 * 1000


def _verifier_metrics(archived, now_ms):
    """Reviewer-ensemble outcome split from archive review cards' notes, the
    gate's hard stops, and the change lane's verdicts. This measures the
    VERIFIER, not the producer: what it approved vs sent back, and what the
    lane shipped vs escalated."""
    cutoff = now_ms - _VERIFIER_WINDOW_MS
    reviews = {'clean': 0, 'sentBack': 0}
    for task in archived.values():
        if not isinstance(task, dict):
            continue
        if (task.get('taskType') or '') not in ('review', 'qa'):
            continue
        created = task.get('createdAt')
        if not created or int(created) < cutoff:
            continue
        note = str(task.get('note') or '')
        if 'nothing actionable found' in note:
            reviews['clean'] += 1
        elif 'queued a fix' in note:
            reviews['sentBack'] += 1
    decided = reviews['clean'] + reviews['sentBack']
    frozen = 0
    for task in archived.values():
        if not isinstance(task, dict):
            continue
        created = task.get('createdAt')
        if not created or int(created) < cutoff:
            continue
        if (task.get('status') or '') == 'failed' \
                and 'frozen after' in str(task.get('failNote') or ''):
            frozen += 1
    try:
        with _db() as conn:
            rows = conn.execute(
                'SELECT action, COUNT(*) FROM action_log '
                'WHERE ts >= ? AND action LIKE \'change_lane%\' '
                'GROUP BY action', (int((now_ms - _VERIFIER_WINDOW_MS) / 1000),)
            ).fetchall()
    except Exception:
        rows = []
    lane = {}
    for row in (rows or []):
        if not isinstance(row, (tuple, list)) or len(row) != 2:
            continue
        action, count = row
        try:
            lane[str(action)] = int(count)
        except (TypeError, ValueError):
            continue
    return {
        'windowDays': _VERIFIER_WINDOW_MS // 86400000,
        'reviews': {**reviews, 'decided': decided,
                    'sentBackRate': round(reviews['sentBack'] / decided, 3)
                    if decided else None},
        'gatesFrozen': frozen,
        'changeLaneByAction': lane,
        'limitations': [
            'clean/sentBack reads the review note text, not the verdict '
            'channel -- a review that neither phrasing matches is uncounted',
            'falseAcceptRate / falseRejectRate are not derivable yet: a '
            'merged change followed by a red CI run, or a refusal later '
            'proved unnecessary, would need outcome-labeled pairs',
        ],
    }


def _outcome_metrics():
    import core.epistemics as epistemics
    import serve as _serve_mod
    now_ms = int(time.time() * 1000)
    ledger = epistemics._ensure_shape(epistemics._ledger_read())
    errors = {}
    spend, spend_err = _spend_metrics()
    if spend_err:
        errors['spend'] = spend_err
    shadow = _routing_shadow_metrics()
    try:
        archived = dict(_serve_mod._archived_tasks() or {})
    except Exception as e:  # noqa: BLE001
        archived = {}
        errors['taskArchive'] = str(e)[:200]
    task_ledger = _spend_ledger_read() or {}
    metrics = {
        'knowledge': _knowledge_metrics(ledger, now_ms),
        'validation': _validation_metrics(ledger),
        'contradictions': _contradiction_metrics(ledger),
        'routingShadow': shadow,
        'spend': spend,
        'production': _production_metrics(archived, task_ledger, now_ms),
        'verifier': _verifier_metrics(archived, now_ms),
        'unavailable': [
            {'metric': 'taskReopenRate',
             'reason': 'reopen events are not logged as a distinct '
                       'action kind yet'},
            {'metric': 'duplicateWorkRate',
             'reason': 'needs cross-task semantic comparison, not yet '
                       'recorded'},
            {'metric': 'humanAcceptanceRate',
             'reason': 'player corrections are not tagged on decisions yet'},
        ],
    }
    return {'metrics': metrics, 'errors': errors,
            'generatedAtMs': now_ms}


@app.get('/api/outcome-metrics')
async def api_outcome_metrics(request: Request):
    """The 'is the system getting smarter or just busier' readout:
    knowledge quality, review-gate rates, contradiction flow, route-shadow
    agreement, and tracked spend. Operator/admin only."""
    if not _require_player_or_admin(request):
        return JSONResponse({'error': 'Unauthorized -- operator only'},
                            status_code=401)
    return JSONResponse(await asyncio.to_thread(_outcome_metrics))
