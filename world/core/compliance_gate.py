"""Compliance gate: nothing ships until every declared requirement is met.

The review checklist already grades work -- 'code' entries against the live
quality pipeline, 'jev' entries through a focused confidence-gated call,
'human' entries to the operator. But a grade list is advice to the reviewer;
nothing in the tank converts it into a SHIPPING decision. This module is
that conversion, as a deploy gate: a release's requirements, grades, and
human sign-offs go in, and a fail-closed verdict comes out.

The model is core/resale_check.py: a deterministic checklist run BEFORE
client-bound action lands, fail-closed by contract (the caller treats an
EXCEPTION from this module as a refusal, never as a pass), pure decision
plus a thin durable store.

Rules:
  * a 'code'/'jev' requirement is satisfied only by a grade whose verdict
    is meets_requirement (the grader's constants, 30_body_04.py:1555);
  * a 'human' requirement is satisfied only by a recorded sign-off with a
    named signer -- the operator decides, the store remembers;
  * failed / insufficient-evidence / ungraded requirements block the gate
    and are listed with the reason, so the caller can show what remains;
  * an EMPTY checklist blocks unless the caller explicitly allows it --
    nothing checked off means nothing checked;
  * requirement matching is by explicit id when present, else by
    (section, question) -- the grader emits both fields on every grade
    (30_body_04.py:69-71), so grades key without id changes.

This module records sign-offs (who, when, note) in its own SQLite table.
It never deploys anything and never executes a confirmation; it only says
whether the gate is open.
"""
from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Verdict strings mirror the review grader exactly (world/agents/
# content_parts/20_body_03.py:1555-1557). A grade is a fact only when its
# verdict is one of these; anything else is malformed and is IGNORED, not
# guessed into a pass.
GRADE_MEETS = 'meets_requirement'
GRADE_FAILS = 'fails_requirement'
GRADE_UNSURE = 'insufficient_evidence'

# Requirement types mirror the checklist sanitizer (sim_parts/
# 130__start_breakdown.py _sanitize_checklist).
REQ_TYPES = ('code', 'jev', 'human')

_MAX_RELEASE = 120
_MAX_KEY = 320
_MAX_BY = 80
_MAX_NOTE = 500

_LOCK = threading.Lock()


def requirement_key(req) -> str:
    """The stable key one checklist requirement is matched, graded, and
    signed off under: its explicit id when it has one, else
    'section||question'. Raises ValueError on a non-dict or empty key so a
    malformed requirement fails closed instead of colliding with everything."""
    if not isinstance(req, dict):
        raise ValueError('checklist entry is not an object')
    rid = req.get('id')
    if isinstance(rid, str) and rid.strip():
        return rid.strip()[:_MAX_KEY]
    section = req.get('section') if isinstance(req.get('section'), str) else ''
    question = req.get('question') if isinstance(req.get('question'), str) else ''
    if not question.strip():
        raise ValueError('checklist entry has no question')
    return f'{section.strip()[:80]}||{question.strip()[:200]}'[:_MAX_KEY]


def _grade_index(grades):
    """Grade dicts keyed by requirement key. A grade carries section and
    question verbatim from the requirement (30_body_04.py:69-71), so the
    fallback key resolves without the grader knowing ids. Duplicate keys
    keep the WORST verdict (fails beats insufficient beats meets) -- a
    contradicting later grade cannot overwrite a failure with a pass."""
    if grades is None:
        grades = []
    if not isinstance(grades, list):
        raise ValueError('grades is not a list')
    rank = {GRADE_MEETS: 0, GRADE_UNSURE: 1, GRADE_FAILS: 2}
    best = {}
    for grade in grades:
        if not isinstance(grade, dict):
            raise ValueError('grade is not an object')
        verdict = grade.get('verdict')
        if verdict not in rank:
            continue  # malformed verdict: not evidence either way
        key = requirement_key({'id': grade.get('id'),
                               'section': grade.get('section'),
                               'question': grade.get('question')})
        current = best.get(key)
        if current is None or rank[verdict] > rank[current['verdict']]:
            best[key] = grade
    return best


def _signoff_keys(signoffs):
    if signoffs is None:
        signoffs = []
    if not isinstance(signoffs, list):
        raise ValueError('sign-offs are not a list')
    signed = set()
    for entry in signoffs:
        if not isinstance(entry, dict):
            raise ValueError('sign-off is not an object')
        key = entry.get('requirementKey') or entry.get('requirementId') or ''
        by = entry.get('by') or entry.get('byId') or ''
        if not isinstance(key, str) or not key.strip():
            raise ValueError('sign-off has no requirement key')
        if not isinstance(by, str) or not by.strip():
            raise ValueError('sign-off has no signer')
        signed.add(key.strip()[:_MAX_KEY])
    return signed


def evaluate(checklist, grades, signoffs, allow_empty=False):
    """The gate decision. Returns {ok, verdict, open, total, signedOff}
    where 'open' lists every unsatisfied requirement with its reason and
    'signedOff' lists the human requirements that were signed off. Raises
    ValueError on malformed inputs; the CALLER treats any exception as a
    refusal (fail-closed, same contract as resale_check)."""
    if checklist is None:
        checklist = []
    if not isinstance(checklist, list):
        raise ValueError('checklist is not a list')
    graded = _grade_index(grades)
    signed = _signoff_keys(signoffs)
    open_items = []
    signed_off = []
    for req in checklist:
        if not isinstance(req, dict):
            raise ValueError('checklist entry is not an object')
        rtype = req.get('type')
        if rtype not in REQ_TYPES:
            raise ValueError(f"unknown requirement type {rtype!r}")
        key = requirement_key(req)
        question = req.get('question') if isinstance(req.get('question'), str) \
            else ''
        section = req.get('section') if isinstance(req.get('section'), str) \
            else ''
        if rtype == 'human':
            if key in signed:
                signed_off.append(key)
            else:
                open_items.append({'key': key, 'section': section[:80],
                                   'question': question[:200], 'type': rtype,
                                   'reason': 'operator sign-off required'})
            continue
        grade = graded.get(key)
        if grade is None:
            open_items.append({'key': key, 'section': section[:80],
                               'question': question[:200], 'type': rtype,
                               'reason': 'not graded'})
        elif grade.get('verdict') == GRADE_MEETS:
            continue
        elif grade.get('verdict') == GRADE_FAILS:
            open_items.append({'key': key, 'section': section[:80],
                               'question': question[:200], 'type': rtype,
                               'reason': 'failed'})
        else:
            open_items.append({'key': key, 'section': section[:80],
                               'question': question[:200], 'type': rtype,
                               'reason': 'insufficient evidence'})
    if not checklist and not allow_empty:
        return {'ok': False, 'verdict': 'blocked',
                'open': [{'key': '', 'section': '', 'question': '',
                          'type': None,
                          'reason': 'no requirements declared'}],
                'total': 0, 'signedOff': []}
    return {'ok': not open_items,
            'verdict': 'pass' if not open_items else 'blocked',
            'open': open_items, 'total': len(checklist),
            'signedOff': signed_off}


# ---------------------------------------------------------------- store

def _db_path() -> str:
    return (os.environ.get('COMPLIANCE_DB')
            or os.environ.get('THINK_TANK_DB')
            or str(ROOT / 'think_tank.db'))


def signoff(release_id, requirement_key_value, by, note=''):
    """Record one human sign-off for (release, requirement). The store is
    latest-wins: re-signing replaces the previous entry and its timestamp,
    so the gate always reads the CURRENT decision, not an append-only
    history. Returns the stored row. Raises ValueError on missing fields
    (a sign-off without a release, a requirement, or a signer is not one)."""
    release_id = str(release_id or '').strip()
    key = str(requirement_key_value or '').strip()
    signer = str(by or '').strip()
    note = str(note or '').strip()
    if not release_id or not key or not signer:
        raise ValueError('release, requirement key, and signer are required')
    row = {'releaseId': release_id[:_MAX_RELEASE],
           'requirementKey': key[:_MAX_KEY],
           'by': signer[:_MAX_BY], 'note': note[:_MAX_NOTE],
           'at': time.time()}
    with _LOCK, _connect() as conn:
        _ensure_table(conn)
        conn.execute('DELETE FROM compliance_signoffs '
                     'WHERE release_id = ? AND requirement_key = ?',
                     (row['releaseId'], row['requirementKey']))
        conn.execute(
            'INSERT INTO compliance_signoffs '
            '(release_id, requirement_key, by, note, created_at) '
            'VALUES (?, ?, ?, ?, ?)',
            (row['releaseId'], row['requirementKey'], row['by'],
             row['note'], row['at']))
    return row


def forget(release_id, requirement_key_value):
    """Withdraw one sign-off. A missing row is not an error -- the end
    state (no sign-off) is the goal, not the write."""
    release_id = str(release_id or '').strip()[:_MAX_RELEASE]
    key = str(requirement_key_value or '').strip()[:_MAX_KEY]
    with _LOCK, _connect() as conn:
        _ensure_table(conn)
        conn.execute('DELETE FROM compliance_signoffs '
                     'WHERE release_id = ? AND requirement_key = ?',
                     (release_id, key))


def signoffs_for(release_id):
    """Every recorded sign-off for one release, shaped like the in-memory
    sign-off entries evaluate() consumes, newest first."""
    release_id = str(release_id or '').strip()[:_MAX_RELEASE]
    with _connect() as conn:
        _ensure_table(conn)
        rows = conn.execute(
            'SELECT requirement_key, by, note, created_at '
            'FROM compliance_signoffs WHERE release_id = ? '
            'ORDER BY created_at DESC', (release_id,)).fetchall()
    return [{'requirementKey': r[0], 'by': r[1], 'note': r[2], 'at': r[3]}
            for r in rows]


_TABLE_DDL = '''CREATE TABLE IF NOT EXISTS compliance_signoffs (
     release_id TEXT NOT NULL,
     requirement_key TEXT NOT NULL,
     by TEXT NOT NULL,
     note TEXT NOT NULL,
     created_at REAL NOT NULL,
     PRIMARY KEY (release_id, requirement_key))'''


def _ensure_table(conn):
    conn.execute(_TABLE_DDL)


def _connect():
    # Same db-routing rule as core/confirmations.py: an explicit file
    # override (COMPLIANCE_DB / THINK_TANK_DB) always stays SQLite; only an
    # unset override with THINK_TANK_DB_URL set routes through the Postgres
    # adapter. Every statement used here (CREATE TABLE IF NOT EXISTS,
    # SELECT, DELETE, INSERT) is portable across both. The context manager
    # commits on success, rolls back on error, and ALWAYS closes.
    explicit = os.environ.get('COMPLIANCE_DB') \
        or os.environ.get('THINK_TANK_DB')
    try:
        import db_backend
    except ModuleNotFoundError:
        db_backend = None
    if explicit or not (db_backend and db_backend.is_postgres()):
        conn = sqlite3.connect(explicit or _db_path())
    else:
        conn = db_backend.connect(_db_path())

    @contextlib.contextmanager
    def _session():
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    return _session()
