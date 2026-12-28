"""Operator discussion queue (2026-12-09): a standing queue of documents the
operator wants the tank to convene a meeting about, worked through in the
tank's own time. The operator drops a document (Telegram document with a
caption starting 'discuss', or a 'discuss <file> <notes>' text) and optional
notes; a background pass picks the facilitator + attendees from the roster
with a Jev quorum decision per seat, queues the meeting through the existing
meeting lane (queue_meeting -> minutes close the card), and removes the item
from the queue once the minutes are done. One meeting scheduled per pass, so
the tank works through the queue gradually. Nothing here bypasses the audit
trail: the meeting card, its minutes, and the queue file are all readable.

State lives in library/discussion-queue/queue.json (operator-editable, same
convention as watchlist.json) with the document copies under docs/ -- copies,
because telegram-media trims to the newest 50 files and could silently delete
a queued document. Text stays canonical everywhere; this queue is scheduling
plumbing, not a latent channel.
"""

import asyncio
import datetime
import json
import os
import secrets
import threading

DISCUSSION_QUEUE_DIR = os.path.join(LIBRARY_DIR, 'discussion-queue')
DISCUSSION_QUEUE_DOCS_DIR = os.path.join(DISCUSSION_QUEUE_DIR, 'docs')
DISCUSSION_QUEUE_PATH = os.path.join(DISCUSSION_QUEUE_DIR, 'queue.json')
DISCUSSION_QUEUE_COMMENT = (
    'Operator discussion queue: documents the tank should convene a meeting '
    'about. Add items by sending a Telegram document with a caption starting '
    "'discuss' (the rest of the caption is your notes), or by texting "
    "'discuss <file> <notes>' referencing a file the tank already saved. The "
    'tank works through the queue in its own time (one meeting scheduled per '
    'pass); when the minutes land the item is removed. You may edit this '
    'file directly.')
# Sweep cadence (operator, 2026-12-27: meetings should be quick, and many
# can convene at once -- the conflict check trims busy agents per meeting
# instead of serializing meetings, so a fast sweep drains the queue into
# parallel meeting cards rather than one-per-six-hours). At most ONE queued
# item is scheduled per pass; the removal check runs every pass so a finished
# meeting clears its item promptly.
DISCUSSION_QUEUE_INTERVAL_S = 5 * 60
DISCUSSION_QUEUE_FIRST_PASS_S = 15
# A scheduled meeting that failed/cancelled is requeued this many times
# before the item is parked as 'blocked' for the operator to see.
_DISCUSSION_MAX_RETRIES = 2
# A 'done' meeting TASK is not automatically a successful meeting: the
# meeting lane fail-closes a broken panel as a DONE task whose note says no
# minutes were written (2026-12-28: both DeepSeek retries were silently
# dropped that way -- removal keyed on task status, not on minutes landing).
# A done task carrying one of these markers counts as 'dead' so the item
# requeues; only a real minutes-landing removes it.
_DISCUSSION_NO_MINUTES_MARKERS = (
    'no minutes were written',
    'no model tier is configured yet',
    'was paused before it started',
)
# Meeting spend ceiling of record for the meeting lane (the groomer prices
# meeting cards the same way -- 020_work_request_room_thin.py).
_DISCUSSION_MEETING_BUDGET_USD = 0.10
_QUEUE_LOCK = threading.Lock()


def _discussion_queue_item_id(now_ms=None):
    stamp = datetime.datetime.now().strftime('%Y%m%d')
    return 'dq-%s-%s' % (stamp, secrets.token_hex(3))


def _discussion_queue_intake_from_saved(saved_reply, file_name, caption):
    """Turn a Telegram media-save reply into a queue enqueue. `saved_reply`
    is the text _telegram_save_media_sync returned (it names where the file
    landed, e.g. 'Image saved to telegram-media/tg-....jpg'). A document
    lands as a file reference; extract the telegram-media relative path and
    enqueue it with the caption-minus-'discuss' as the notes. Never raises."""
    try:
        import re as _re
        m = _re.search(r'saved to (telegram-media/[^\s)]+)', saved_reply or '')
        if not m:
            return (saved_reply or 'Could not save the document.') + \
                ' Not added to the discussion queue; reference it by name with "discuss <file>".'
        relpath = m.group(1)
        notes = _re.sub(r'^discuss\b\s*', '', caption or '', 1, flags=_re.I).strip()
        title = os.path.splitext(os.path.basename(relpath))[0]
        ok, reply = _discussion_queue_enqueue(title, relpath, notes)
        prefix = f'{file_name}: ' if file_name else ''
        return prefix + reply
    except Exception as e:
        print(f'[discussion-queue] telegram intake failed: {e}', flush=True)
        return 'The document was received but queueing it failed; try "discuss <file>" by name.'


def _discussion_queue_intake_text(media_ref, notes):
    """The text form: "discuss <media-file> <notes>". Resolves <media-file>
    against telegram-media/ and library/ (a repo-relative path also works,
    e.g. 'discuss library/analysis/2026-12-01-martllm-fee-verdict.md ...')."""
    import re as _re
    ref = (media_ref or '').strip().strip('`')
    notes = (notes or '').strip()
    candidates = [
        ref,
        os.path.join(THINK_TANK_DIR, ref),
        os.path.join(THINK_TANK_DIR, 'telegram-media', ref),
        os.path.join(config.ROOT, 'telegram-media', ref),
    ]
    for cand in candidates:
        try:
            real = os.path.realpath(cand)
        except OSError:
            continue
        if os.path.isfile(real):
            # Copy into the queue's own docs/ dir: telegram-media trims to
            # the newest 50 files and could silently delete the queued doc.
            os.makedirs(DISCUSSION_QUEUE_DOCS_DIR, exist_ok=True)
            stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
            safe_name = _re.sub(r'[^A-Za-z0-9._-]', '_', os.path.basename(real))[:80] or 'doc'
            dest = os.path.join(DISCUSSION_QUEUE_DOCS_DIR, f'{stamp}-{safe_name}')
            try:
                with open(real, 'rb') as src, open(dest, 'wb') as out:
                    out.write(src.read(20 * 1024 * 1024 + 1))
            except OSError as e:
                print(f'[discussion-queue] doc copy failed: {e}', flush=True)
                return f'Could not copy {ref} into the discussion queue ({e}).'
            if os.path.getsize(dest) > 20 * 1024 * 1024:
                os.unlink(dest)
                return f'{ref} exceeds the 20 MiB intake cap; not queued.'
            rel = os.path.relpath(dest, THINK_TANK_DIR)
            title = os.path.splitext(safe_name)[0]
            ok, reply = _discussion_queue_enqueue(title, rel, notes)
            return reply
    return (f'Could not find a file for "{ref}". Send the document with a '
            'caption starting "discuss", or name a file under telegram-media/ '
            'or library/.')


def _discussion_queue_load():
    """Read the queue file. Missing file -> empty queue (the queue is born
    on first enqueue). Corrupt file -> empty queue with the corrupt copy
    preserved beside it, so an operator edit can never wedge the sweep."""
    try:
        with open(DISCUSSION_QUEUE_PATH, encoding='utf-8') as f:
            data = json.load(f)
        items = data.get('items')
        if not isinstance(items, list):
            return []
        return [it for it in items if isinstance(it, dict) and it.get('id')]
    except FileNotFoundError:
        return []
    except Exception as e:
        try:
            os.replace(DISCUSSION_QUEUE_PATH,
                       DISCUSSION_QUEUE_PATH + '.corrupt-%s' % _discussion_queue_item_id())
        except OSError:
            pass
        print(f'[discussion-queue] corrupt queue file quarantined: {e}', flush=True)
        return []


def _discussion_queue_save(items):
    os.makedirs(DISCUSSION_QUEUE_DIR, exist_ok=True)
    tmp = DISCUSSION_QUEUE_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump({'comment': DISCUSSION_QUEUE_COMMENT, 'items': items},
                  f, indent=2, ensure_ascii=False)
    os.replace(tmp, DISCUSSION_QUEUE_PATH)


def _discussion_queue_enqueue(title, relpath, notes=''):
    """Append one item. Returns (ok, reply_text). The file path is recorded as
    given (relative to the repo root) and NOT validated here -- the sweep
    refuses items whose file is missing, so a bad path parks visibly."""
    with _QUEUE_LOCK:
        items = _discussion_queue_load()
        # Idempotent on file path: re-sending the same document does not
        # duplicate the meeting.
        if any((it.get('file') or '') == relpath and it.get('status') in
               ('queued', 'scheduled') for it in items):
            return False, (f'{relpath} is already in the discussion queue '
                           '(open item); not adding it twice.')
        item = {
            'id': _discussion_queue_item_id(),
            'title': (title or '').strip()[:200] or os.path.basename(relpath),
            'file': relpath,
            'notes': (notes or '').strip()[:4000],
            'status': 'queued',
            'queuedAt': datetime.datetime.now().timestamp() * 1000,
            'scheduledAt': None,
            'taskTitle': None,
            'retries': 0,
        }
        items.append(item)
        _discussion_queue_save(items)
        position = sum(1 for it in items if it.get('status') == 'queued')
    return True, (f"Added to the discussion queue as {item['id']} "
                  f'(position {position}). The tank will convene a meeting '
                  'about it in its own time and remove it once the minutes '
                  'are written.')


def _discussion_queue_roster_candidates(state):
    """(id, description) candidates for the Jev picks: every real roster
    agent that is not an admin and whose agent record exists (the same
    ghost filter the peer-review picker uses). Description = name, role,
    and director so a content-driven pick has something to match against."""
    agents = state.get('agents') or {}
    out = []
    for d in (state.get('agentRoster') or []):
        aid = d.get('id')
        if not aid or d.get('isAdmin') or aid not in agents:
            continue
        bits = [d.get('name') or aid]
        if d.get('role'):
            bits.append(str(d['role']))
        if d.get('director'):
            bits.append(f"on {d['director']}'s team")
        out.append((aid, ' — '.join(bits)))
    return out


def _discussion_queue_pick_attendees(state, item):
    """Jev quorum pick: one call per seat. Seat 0 is the facilitator (who
    convenes the meeting and writes the minutes); seats 1-3 are attendees.
    Any failed pick is simply not included; if even the facilitator pick
    fails the sweep defers the item to the next pass (never schedules a
    meeting with a made-up facilitator). Returns (facilitator_id, [ids])
    or (None, [])."""
    candidates = _discussion_queue_roster_candidates(state)
    if len(candidates) < 2:
        return None, []
    subject = (item.get('title') or '')[:200]
    notes = (item.get('notes') or '')[:800]

    def _pick(seat_instructions, pool):
        if not pool:
            return None
        choice, _conf, _cost = _jev_quorum_choice_sync(
            seat_instructions,
            {cid: desc for cid, desc in pool},
            kind='discussion_queue_pick')
        return next((cid for cid, _d in pool if cid == choice), None)

    facilitator = _pick(
        f'Pick the FACILITATOR for a think tank discussion meeting about: '
        f'"{subject}". Notes from the operator: {notes or "(none)"}. The '
        f'facilitator convenes the attendees and writes the minutes, so pick '
        f'the agent whose role and skills fit the subject matter best.',
        candidates)
    if not facilitator:
        return None, []
    picked = [facilitator]
    pool = [(cid, d) for cid, d in candidates if cid != facilitator]
    for _seat in range(3):
        if len(picked) >= 4 or len(pool) < 1:
            break
        member = _pick(
            f'Pick ONE more ATTENDEE for the think tank discussion meeting '
            f'about: "{subject}". Operator notes: {notes or "(none)"}. '
            f'Already picked: {", ".join(picked)}. Choose the agent whose '
            f'perspective would add the most to THIS discussion.',
            pool)
        if not member:
            break
        picked.append(member)
        pool = [(cid, d) for cid, d in pool if cid != member]
    return facilitator, picked[1:]


_DISCUSS_TITLE_PREFIX = '[DISCUSS] '


def _discussion_task_title(item):
    """The queued meeting card's title of record: deterministic, includes the
    item id so two same-named documents never collide on the task lookup."""
    return f"{_DISCUSS_TITLE_PREFIX}{item.get('id')}: {(item.get('title') or '')[:160]}"


def _discussion_meeting_state(item, state):
    """'working' (live/queued), 'done' (minutes landed), or 'dead' -- same
    lookup shape as _program_meeting_state, keyed by the item's deterministic
    task title. A done task whose note carries a fail-closed marker is
    'dead', not 'done' (see _DISCUSSION_NO_MINUTES_MARKERS)."""
    title = item.get('taskTitle') or _discussion_task_title(item)
    for t in (state.get('tasks') or {}).values():
        if isinstance(t, dict) and t.get('title') == title:
            if t.get('status') == 'done':
                note = str(t.get('note') or '')
                if any(m in note for m in _DISCUSSION_NO_MINUTES_MARKERS):
                    return 'dead'
                return 'done'
            if t.get('status') in ('failed', 'cancelled'):
                return 'dead'
            return 'working'
    return 'working'


def _discussion_queue_pass(state, now_ms=None):
    """One sweep pass on a HELD state (caller owns _state_begin/save/abort).
    Returns a summary dict for the log line. (a) Removal: every 'scheduled'
    item whose meeting finished is removed from the queue (that is the
    'once they have discussed, the items would be removed' contract); a dead
    meeting is requeued up to the retry cap, then parked 'blocked'. (b) Work:
    at most ONE 'queued' item per pass is scheduled into a real meeting card
    -- Jev picks facilitator + attendees, the document rides the agenda as a
    READ: directive (the meeting executor expands it to inline source
    material), and the item flips to 'scheduled'."""
    now_ms = int(now_ms or __import__('time').time() * 1000)
    summary = {'removed': 0, 'requeued': 0, 'blocked': 0, 'scheduled': None,
               'deferred': None}
    items = _discussion_queue_load()
    if not items:
        return summary
    changed = False
    # (a) Removal + retry bookkeeping for scheduled items.
    kept = []
    for it in items:
        if it.get('status') != 'scheduled':
            kept.append(it)
            continue
        state_ = _discussion_meeting_state(it, state)
        if state_ == 'done':
            summary['removed'] += 1
            changed = True
            continue  # discussed -> removed from the queue
        if state_ == 'dead':
            it['retries'] = int(it.get('retries') or 0) + 1
            if it['retries'] > _DISCUSSION_MAX_RETRIES:
                it['status'] = 'blocked'
                summary['blocked'] += 1
            else:
                it['status'] = 'queued'
                summary['requeued'] += 1
            changed = True
            kept.append(it)
            continue
        kept.append(it)
    items = kept
    # (b) Schedule at most one queued item per pass.
    for it in items:
        if it.get('status') != 'queued':
            continue
        relpath = it.get('file') or ''
        abs_path = os.path.realpath(os.path.join(THINK_TANK_DIR, relpath))
        if not os.path.isfile(abs_path):
            it['status'] = 'blocked'
            summary['blocked'] += 1
            changed = True
            continue
        import sim as _sim
        facilitator, attendees = _discussion_queue_pick_attendees(state, it)
        if not facilitator:
            summary['deferred'] = it.get('id')
            continue  # Jev outage this pass -- item stays queued, no meeting
        title = _discussion_task_title(it)
        # Slice 3.5: meeting requests carry a subject (title) and a
        # description (the why/context). The operator notes ARE the why; the
        # facilitator's instructions stay the execution agenda (read the doc).
        description = (
            f"Operator-requested discussion (discussion queue item "
            f"{it.get('id')}). Operator notes: "
            f"{(it.get('notes') or '(none given)')}")
        agenda = f"READ: {relpath}"
        scheduled = _sim.queue_meeting(
            state,
            title=title,
            room='pressoffice',
            facilitator_id=facilitator,
            # The meeting executor reads task['attendees'] as a LIST of
            # roster ids (queue_meeting stores it verbatim; scope strings
            # are only resolved at refinement grooming, which this direct
            # queue path skips) -- so a scope string would land in the
            # minutes as garbage. Concretely: Jev picked ids, or just the
            # facilitator alone convenes.
            attendees=attendees or [facilitator],
            now_ms=now_ms,
            instructions=agenda,
            description=description,
            # Slice 3.6: the source document IS the shared screen -- every
            # attendee is looking at the same file during the discussion,
            # and the executor grounds the minutes on its content.
            screen=relpath,
            assigned_to=facilitator,
            player_authored=True,
            budget_usd=_DISCUSSION_MEETING_BUDGET_USD)
        if scheduled is None:
            # Slice 3 scheduler rules: a solo ceremony-busy attendee deferred
            # the meeting, so no card was minted. The item stays queued and a
            # later pass re-attempts -- marking it scheduled here would leave
            # it stranded with no task behind it.
            summary['deferred'] = it.get('id')
            continue
        it['status'] = 'scheduled'
        it['scheduledAt'] = now_ms
        it['taskTitle'] = title
        summary['scheduled'] = {'id': it.get('id'), 'title': title,
                                'facilitator': facilitator,
                                'attendees': attendees}
        changed = True
        break  # one per pass
    if changed:
        with _QUEUE_LOCK:
            _discussion_queue_save(items)
    return summary


async def _discussion_queue_loop():
    """Background sweep: runs in the parent process only (Telegram is the
    intake path, which is already org-level). Every pass holds the state lock
    once, does the removal check and at most one scheduling, saves, and
    sleeps. Never raises out: a bad pass is a log line, not a dead loop."""
    await asyncio.sleep(DISCUSSION_QUEUE_FIRST_PASS_S)
    while True:
        try:
            def _pass():
                state = _state_begin()
                try:
                    summary = _discussion_queue_pass(state)
                    if (summary['removed'] or summary['requeued']
                            or summary['blocked']
                            or summary.get('scheduled')):
                        save_state_to_db(state)
                    else:
                        _state_abort()
                    return summary
                except Exception:
                    try:
                        _state_abort()
                    except Exception:
                        pass
                    raise
            summary = await asyncio.to_thread(_pass)
            if summary.get('scheduled'):
                s = summary['scheduled']
                log_action(None, 'discussion_queue_scheduled',
                           {'id': s['id'], 'title': s['title'][:120],
                            'facilitator': s['facilitator'],
                            'attendees': s['attendees']},
                           authorized=False)
                print(f"[discussion-queue] scheduled {s['id']} -> {s['title']}",
                      flush=True)
            if summary.get('removed'):
                print(f"[discussion-queue] removed {summary['removed']} "
                      'discussed item(s)', flush=True)
            if summary.get('blocked'):
                print(f"[discussion-queue] {summary['blocked']} item(s) "
                      'parked as blocked (repeated meeting failure or '
                      'missing file) -- operator attention', flush=True)
        except Exception as e:
            print(f'[discussion-queue] pass error: {e}', flush=True)
        await asyncio.sleep(DISCUSSION_QUEUE_INTERVAL_S)
