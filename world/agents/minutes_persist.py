"""Full meeting-minutes persistence (ELI-38/39, operator 2026-12-14).

The meeting card's note is the only place minutes previously lived, and
downstream digests truncate it -- agents could never re-read a discussion's
full text (the truncated single-line findings JSONL was the only trace).
persist_meeting_minutes writes the COMPLETE minutes to
library/minutes/<meeting-id>.json and returns the path; the meeting close
points its note at that file. Fail-open by contract: a Library write
failure returns '' and must never fail a meeting close.
"""
import datetime
import json
import os
import re

_MINUTES_DIR_NAME = 'minutes'


def _library_dir():
    try:
        import serve
        return serve.LIBRARY_DIR
    except Exception:
        return os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            'library')


def minutes_path(meeting_id, scope=None):
    """The minutes file for one meeting. A client-scoped meeting keeps its
    minutes INSIDE the engagement's namespace (clients/<scope>/minutes/) so
    the Library read guard protects them like any other client file;
    internal meetings stay in the legacy minutes/ tree."""
    slug = re.sub(r'[^A-Za-z0-9_.-]', '_', str(meeting_id or 'unknown'))
    slug = slug.strip('._')[:120] or 'unknown'
    base = _library_dir()
    if scope:
        base = os.path.join(base, 'clients', str(scope).lower())
    return os.path.join(base, _MINUTES_DIR_NAME, slug + '.json')


def persist_meeting_minutes(meeting_id, minutes, findings=None, scope=None):
    """Write the full minutes payload for one meeting and return its path,
    or '' when the write fails (fail-open: the meeting still closes with
    its card note). scope: the engagement name from the meeting task's own
    client-namespace references; None = internal meeting."""
    try:
        out = minutes_path(meeting_id, scope)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        payload = {
            'meetingId': str(meeting_id or 'unknown'),
            'savedAt': datetime.datetime.now(
                datetime.timezone.utc).isoformat(),
            'minutes': str(minutes or ''),
        }
        if findings:
            payload['findings'] = findings
        with open(out, 'w', encoding='utf-8') as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        return out
    except Exception:
        return ''
