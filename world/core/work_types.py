"""The single task-type table for the think tank.

Task types used to be defined by scattered literals: CODE_TASK_TYPES here,
_DELIVERABLE_TASK_TYPES there, NON_GATED_LANES in the fire-decision step, and
hand-written allowed-value tuples in three HTTP endpoints. They described the
same underlying taxonomy, drifted independently, and silently disagreed about
which types exist. This module is the one table: every consumer derives its
set from TASK_TYPES or a named SUBSETS entry, and the module refuses to load
if a subset names a type the table does not know.

Pure data and pure helpers: no state, DB, model call, or sim import, so both
serve and sim can read it without cycles.
"""
from __future__ import annotations

TASK_TYPES = {
    'code':      {'deliverable': True,  'code': True,  'peer_gated': True,
                  'context': 'build or fix code in a sandbox'},
    'bug':       {'deliverable': True,  'code': True,  'peer_gated': False,
                  'context': 'incident response on a live product'},
    'qa':        {'deliverable': True,  'code': True,  'peer_gated': True,
                  'context': 'quality-assurance test of a built deliverable'},
    'review':    {'deliverable': False, 'code': False, 'peer_gated': True,
                  'context': 'peer review of another worker\'s deliverable'},
    'spike':     {'deliverable': True,  'code': False, 'peer_gated': False,
                  'context': 'time-boxed investigation with a findings note'},
    'research':  {'deliverable': True,  'code': False, 'peer_gated': False,
                  'context': 'open-ended research question'},
    'report':    {'deliverable': True,  'code': False, 'peer_gated': False,
                  'context': 'written report from named sources'},
    'meeting':   {'deliverable': False, 'code': False, 'peer_gated': False,
                  'context': 'deliberate conversation whose minutes land on the card'},
    # Forum lane (2026-12-27): a standing thread card, room-agnostic like a
    # meeting. The executor reads the requesting agent's village forum, then
    # opens or answers a thread through the server-authoritative write helper.
    # The thread rows ARE the deliverable; the note on the card closes it.
    'forum':     {'deliverable': False, 'code': False, 'peer_gated': False,
                  'context': 'open or answer a durable forum thread in the agent forum'},
    'supervise': {'deliverable': False, 'code': False, 'peer_gated': False,
                  'context': 'supervisor oversight, no hands-on work'},
    'task':      {'deliverable': False, 'code': False, 'peer_gated': False,
                  'context': 'generic issue or task'},
    'story':     {'deliverable': False, 'code': False, 'peer_gated': False,
                  'context': 'user story in the shared backlog'},
    'govern':    {'deliverable': False, 'code': False, 'peer_gated': False,
                  'context': 'standing governance sweep'},
    'ask':       {'deliverable': False, 'code': False, 'peer_gated': False,
                  'context': 'agent ask, not a work card'},
}

SUBSETS = {
    'code_like': frozenset({'code', 'bug', 'qa'}),
    'deliverable': frozenset({'code', 'bug', 'research', 'spike', 'report'}),
    'non_gated': frozenset({'spike', 'bug', 'research', 'meeting', 'forum',
                            'supervise', 'report'}),
    'peer_gated': frozenset({'code', 'qa', 'review'}),
    'breakdown_allowed': frozenset({'code', 'review', 'qa', 'spike', 'research'}),
    'issue_allowed': frozenset({'task', 'story', 'spike', 'bug'}),
    'directive_allowed': frozenset({'spike', 'research', 'code'}),
}

for _name, _members in SUBSETS.items():
    _unknown = _members - TASK_TYPES.keys()
    if _unknown:
        raise RuntimeError(
            f'task-type subset {_name!r} names unknown types: '
            f'{", ".join(sorted(_unknown))}')


def normalize(value, default='code'):
    """Canonical lowercase name, or `default` when absent or unknown."""
    name = str(value or '').strip().lower()
    return name if name in TASK_TYPES else default


def is_known(value):
    return str(value or '').strip().lower() in TASK_TYPES


def subset(name):
    """A cached frozenset for a named subset of the task-type table."""
    try:
        return SUBSETS[name]
    except KeyError as exc:
        raise KeyError(f'unknown task-type subset: {name}') from exc


def allowed(value, names):
    """True when `value` is one of the named subset's types."""
    return str(value or '').strip().lower() in subset(names)


def choices(names):
    """Sorted, quoted choices for an HTTP validation message."""
    return ', '.join(f'"{name}"' for name in sorted(subset(names)))
