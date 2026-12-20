# Convention ledger (operator, 2026-12-20, "deterministically close the
# convention-learning gap"): per-failure-class rules mined MECHANICALLY from
# gate rejections and lane blocks, stored durably, and injected into every
# coding task's prompt. The band re-failed the same conventions today
# (dropped `# nosec B310`, invented subprocess import, prose instead of one
# shell command) because nothing fed the lesson back. The ledger does: every
# quality-gate reject or lane block distills to a short rule, deduped by
# fingerprint, bumped on repeat, and the top rules render into the coding
# prompt before the model runs. Deterministic: no model call reads or
# writes the ledger.
import os
import re
import time

# Signature -> canned rule. Keys match normalized note prefixes; the most
# frequent failure classes get a crisp imperative instead of verbatim prose.
_CONVENTION_RULES = (
    ('no deliverable was published',
     'Publish a real deliverable from the workspace before completing the '
     'card; note-only or empty deliveries fail the gate.'),
    ('the model did not return an executable shell command',
     'Respond with exactly ONE shell command (heredoc or structured edit); '
     'never prose, never a markdown block, never a plan.'),
    ('deliverable contract: requested file(s) missing',
     'Every file named in a [deliverable-contract] must exist in the diff; '
     'check the requested list before publishing.'),
    ('sha256 mismatch', 'sha256 mismatch means you retyped or altered a '
     'contracted file; restore the exact bytes from the named Library '
     'source and publish again.'),
    ('snapshot-rooted workspace',
     'Deliver work through the story workspace the card points at; an '
     'empty or wrong-workspace lift is skipped by the lane.'),
    ('local tests failed', 'Run the affected pytest slice inside the '
     'workspace BEFORE publishing; a red slice never reaches CI.'),
)

# Error-code -> canned rule, keyed by (tool, code) extracted from notes.
_CODE_RULES = {
    ('bandit', 'B310'):
        'Never call urllib urlopen without a scheme check; bandit B310 '
        'fails the pipeline without a scheme allowlist or `# nosec B310` '
        'on the exact line.',
    ('bandit', 'B404'):
        'Do not import subprocess unless the task explicitly requires it; '
        'bandit B404 fails the pipeline.',
    ('bandit', 'B602'): 'Do not shell out via subprocess with shell=True; '
        'prefer direct file operations.',
    ('bandit', 'B603'): 'Avoid subprocess calls without explicit argument '
        'lists; prefer direct file operations.',
    ('flake8', 'E501'): 'Keep lines within the flake8 length limit; wrap '
        'long strings and comments.',
    ('flake8', 'F401'): 'Remove unused imports before publishing.',
    ('flake8', 'F821'): 'Only reference names that exist; undefined names '
        '(F821) fail the pipeline.',
    ('mypy', 'no-untyped-def'): 'Type your function signatures; mypy '
        'strict mode requires annotations on new code.',
}

_CODE_RE = re.compile(r'\b(bandit|flake8|mypy|pytest)\b[^\n]{0,60}?\b'
                      r'([A-Z]\d{3}|[EWF]\d{3}|no-untyped-def)\b', re.I)
_INFRA_RE = re.compile(r'infrastructure error|model call failed|'
                       r'pool down|rate limit|transport', re.I)
_TASK_ID_RE = re.compile(r'task-\d+|[0-9a-f]{40}')
_WS_RE = re.compile(r'\s+')


def _convention_fingerprint(note):
    """Stable dedup key. Tool+code failures (bandit B404, flake8 E501...)
    collapse to ONE class fingerprint regardless of which file tripped
    them; signature-shaped notes fingerprint by their canned-rule class
    key (all 'no deliverable was published: ...' variants share one row),
    and anything else by its normalized leading text."""
    m = _CODE_RE.search(note or '')
    if m:
        return (m.group(1).lower() + ':' + m.group(2).lower())[:72]
    for i, (signature, _rule) in enumerate(_CONVENTION_RULES):
        if signature in _WS_RE.sub(' ', (note or '').lower()):
            return f'sig:{i}'
    text = _TASK_ID_RE.sub(' ', _WS_RE.sub(' ', (note or '').lower())).strip()
    return text[:72]


def _convention_rule_for(note):
    """Maps a rejection note to its rule text: canned signature rules first,
    then tool+code rules, else the normalized note itself."""
    text = _WS_RE.sub(' ', (note or '').lower())
    for signature, rule in _CONVENTION_RULES:
        if signature in text:
            return rule
    m = _CODE_RE.search(note or '')
    if m:
        tool = m.group(1).lower()
        code = m.group(2)
        canned = _CODE_RULES.get((tool, code))
        if canned:
            return canned
        return f'{tool} {code}: fix before publishing; the pipeline rejects it.'
    norm = _convention_fingerprint(note)
    return norm[:160] or None


def _ensure_convention_ledger_table():
    # No readiness cache: tests redirect DB_PATH mid-session, and a cached
    # flag would skip table creation in the new store. CREATE IF NOT
    # EXISTS is idempotent and cheap enough at ledger write rates.
    with _db() as conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS convention_ledger (
            fingerprint TEXT PRIMARY KEY,
            rule TEXT NOT NULL,
            count INTEGER NOT NULL DEFAULT 1,
            authors TEXT NOT NULL DEFAULT '',
            first_seen REAL NOT NULL,
            last_seen REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'active'
        )''')


def convention_ledger_record(note, author=None):
    """Records one rejection as (or a bump of) a ledger rule. Infra-shaped
    notes (transport outages, rate limits) are deliberately NOT recorded:
    they are not conventions. Returns the fingerprint or None."""
    try:
        if _INFRA_RE.search(note or ''):
            return None
        rule = _convention_rule_for(note)
        fp = _convention_fingerprint(note)
        if not rule or not fp:
            return None
        _ensure_convention_ledger_table()
        now = time.time()
        author = str(author or 'unknown')[:40]
        with _db() as conn:
            row = conn.execute(
                'SELECT rule, count, authors FROM convention_ledger '
                'WHERE fingerprint = ?', (fp,)).fetchone()
            if row:
                authors = set((row[2] or '').split(',')) - {''}
                authors.add(author)
                conn.execute(
                    'UPDATE convention_ledger SET rule = ?, count = count + 1,'
                    ' authors = ?, last_seen = ? WHERE fingerprint = ?',
                    (rule, ','.join(sorted(authors))[:300], now, fp))
            else:
                conn.execute(
                    'INSERT INTO convention_ledger (fingerprint, rule, count,'
                    ' authors, first_seen, last_seen, status) VALUES '
                    '(?, ?, 1, ?, ?, ?, ?)',
                    (fp, rule, author, now, now, 'active'))
        return fp
    except Exception:
        return None


def convention_ledger_context(max_rules=10, max_chars=900):
    """Renders the active rules for a coding prompt, most-frequent first.
    Empty string when nothing has been learned yet."""
    try:
        _ensure_convention_ledger_table()
        with _db() as conn:
            rows = conn.execute(
                'SELECT rule, count FROM convention_ledger '
                "WHERE status = 'active' ORDER BY count DESC, last_seen DESC "
                'LIMIT ?', (max_rules,)).fetchall()
    except Exception:
        return ''
    if not rows:
        return ''
    lines, used, seen_rules = [], 0, set()
    for rule, _count in rows:
        if rule in seen_rules:
            continue   # several fingerprints can render the same canned rule
        seen_rules.add(rule)
        line = '- ' + rule
        if used + len(line) + 1 > max_chars:
            break
        lines.append(line)
        used += len(line) + 1
    if not lines:
        return ''
    return ('CONVENTIONS LEDGER (learned from past gate rejections; obey '
            'mechanically):\n' + '\n'.join(lines))


def convention_ledger_backfill(days=7):
    """One-time seed from action_log: mines gate rejects and lane blocks
    into the ledger. Returns the number of fingerprints written."""
    written = 0
    try:
        _ensure_convention_ledger_table()
        cutoff = time.time() - days * 86400
        with _db() as conn:
            rows = conn.execute(
                "SELECT details, ts FROM action_log WHERE ts >= ? AND "
                "action IN ('quality_gate_reject', 'change_lane_manifest_gap',"
                " 'change_lane_digest_mismatch',"
                " 'change_lane_blocked_local_tests') ORDER BY ts",
                (cutoff,)).fetchall()
        for details, _ts in rows:
            note = author = None
            if isinstance(details, str) and details.strip().startswith('{'):
                try:
                    payload = json.loads(details)
                    note = payload.get('note') or payload.get('reason')
                    author = payload.get('author')
                except Exception:
                    note = details
            else:
                note = details
            if note and convention_ledger_record(note, author):
                written += 1
    except Exception:
        pass
    return written
