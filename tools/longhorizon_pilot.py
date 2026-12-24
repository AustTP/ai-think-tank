#!/usr/bin/env python3
"""Seed the long-horizon work pilot (operator, 2026-12-24).

A THREE-DAY demonstration that agents can carry a piece of work across
a long period: a daily scheduled item whose card each day reads the
previous day's artifact from the Library and extends it, ending with a
wrap-up on day 3. The continuity signal the operator wants to see:
day N's card names day N-1's findings, the artifact grows monotonically,
and governance logs show one mint per day (no duplicates, no resets).

Usage (host):
  docker exec -w /home/ubuntu/think-tank ai-think-tank-server \
      python3 tools/longhorizon_pilot.py [--remove]
"""
import json
import os
import sys

_BASE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_BASE)
for _p in (_ROOT, os.path.join(_ROOT, 'world')):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.environ.setdefault('THINK_TANK_DB', '')
_wsp = os.path.join(_ROOT, 'world', 'server', 'serve_parts')
if _wsp not in sys.path:
    sys.path.insert(0, _wsp)

for _fn in sorted(f for f in os.listdir(_wsp) if f.endswith('.py')):
    _target = os.path.join(_wsp, _fn)
    with open(_target, encoding='utf-8') as _fh:
        exec(compile(_fh.read(), _target, 'exec'))

ITEM_ID = 'sch-longhorizon-pilot'

INSTRUCTIONS = (
    'LONG-HORIZON PILOT, day {day} of 3 (operator, 2026-12-24). This '
    'card is one day of a multi-day engagement; the work must SURVIVE '
    'across days. Read the artifact from the previous day in the Library '
    'at longhorizon/pilot-log.md (day 1 starts a fresh file). Then: (1) '
    'append a section titled "Day {day}" with today\'s date, what you '
    'did today, and what tomorrow\'s day should pick up; (2) if day 3, '
    'finish with a "Wrap-up" section summarizing all three days and '
    'what the tank learned about carrying work across days; (3) keep '
    'the file growing -- never overwrite previous days\' sections. Your '
    'card instructions name the specific focus for today. Complete the '
    'card only after the file is saved.')


def _item(day_hint=None):
    focus = {
        1: "Focus: establish the log and record the pilot's premise "
           '(what multi-day work is and why it matters).',
        2: "Focus: extend the log with a mid-point review -- reread day "
           "1's section and note what held up and what drifted.",
        3: "Focus: finish the engagement and write the wrap-up.",
    }
    return {
        'id': ITEM_ID,
        'title': '[PILOT] Long-horizon engagement: day-by-day research log',
        'ownerRole': 'worker',
        'agentId': 'sam',
        'cadence': 'daily',
        'deliverable': 'report',
        'taskType': 'report',
        'instructions':
            INSTRUCTIONS.format(day='N') + '\n\nDaily focus:\n' +
            '\n'.join(f'Day {d}: {focus[d]}' for d in (1, 2, 3)) +
            '\n\nThe scheduled-item engine re-mints this card daily; the '
            'twin dedup keeps only one open card at a time. After day 3 '
            'the operator retires the item.',
        'enabled': True,
        'lastRunAtMs': 0,
    }


def main():
    remove = '--remove' in sys.argv
    state = _state_begin()  # noqa: F821 -- injected by the parts exec
    if not state:
        print('state unavailable', file=sys.stderr)
        return 1
    try:
        items = state.setdefault('scheduledItems', [])
        if not isinstance(items, list):
            print('scheduledItems is not a list', file=sys.stderr)
            return 1
        existing = next((i for i in items
                         if isinstance(i, dict) and i.get('id') == ITEM_ID),
                        None)
        if remove:
            if existing:
                items.remove(existing)
                save_state_to_db(state)  # noqa: F821
                log_action('player', 'scheduled_item_removed',  # noqa: F821
                           {'id': ITEM_ID}, authorized=True)
                print('removed')
            else:
                print('not present')
            return 0
        if existing:
            existing.update(_item())
            action = 'updated'
        else:
            items.append(_item())
            action = 'seeded'
        save_state_to_db(state)  # noqa: F821
        log_action('player', 'scheduled_item_edited',  # noqa: F821
                   {'id': ITEM_ID, 'action': action}, authorized=True)
        print(f'{action}: {ITEM_ID}')
        return 0
    finally:
        _state_abort()  # noqa: F821


if __name__ == '__main__':
    sys.exit(main())
