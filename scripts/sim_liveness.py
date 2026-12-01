"""External liveness check for the think tank sim loop.

The in-process sim watchdog can only recycle a task inside the same event
loop; when the writer is wedged on a DB link it keeps logging 'recycling'
without making progress. This check reads the atomic heartbeat the sim writes
at every tick phase and can restart the service from OUTSIDE that process.

Installed as a systemd oneshot + timer (see library/projects/systemd/).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_HEARTBEAT = '/tmp/think-tank-sim-heartbeat.json'
DEFAULT_PAUSE_FILE = '/tmp/think-tank-sim-watchdog-pause'
DEFAULT_MAX_AGE_S = 300


def heartbeat_is_fresh(path, max_age_s=DEFAULT_MAX_AGE_S, now=None):
    """Return (fresh, detail). Missing, unreadable, malformed, future-dated
    and stale files are all 'not fresh' rather than errors: the watchdog
    should act on them, not crash."""
    now = time.time() if now is None else now
    try:
        with open(path, encoding='utf-8') as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        return False, f'unreadable heartbeat: {exc}'
    if not isinstance(data, dict):
        return False, 'heartbeat is not an object'
    stamp = data.get('heartbeat')
    if not isinstance(stamp, (int, float)) or isinstance(stamp, bool):
        return False, 'heartbeat has no numeric timestamp'
    if stamp > now + 5:
        return False, 'heartbeat is dated in the future'
    age = now - stamp
    if age > max_age_s:
        return False, f'stale by {age:.0f}s (limit {max_age_s}s)'
    return True, (f'fresh ({age:.1f}s), tick {data.get("tick", "?")}, '
                  f'phase {data.get("phase", "?")}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--heartbeat', default=DEFAULT_HEARTBEAT)
    parser.add_argument('--max-age-s', type=int, default=DEFAULT_MAX_AGE_S)
    parser.add_argument('--pause-file', default=DEFAULT_PAUSE_FILE,
                        help='touch this file to suppress restarts for maintenance')
    parser.add_argument('--service', default='think-tank.service')
    parser.add_argument('--restart', action='store_true',
                        help='restart the service when the tick is stale')
    args = parser.parse_args(argv)

    if args.pause_file and Path(args.pause_file).exists():
        print(f'sim liveness check paused by {args.pause_file}')
        return 0
    fresh, detail = heartbeat_is_fresh(args.heartbeat, args.max_age_s)
    if fresh:
        print(f'sim heartbeat: {detail}')
        return 0
    print(f'sim watchdog: {detail}', file=sys.stderr)
    if not args.restart:
        return 2
    try:
        subprocess.run(['systemctl', 'restart', args.service], check=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f'sim watchdog: restart failed: {exc}', file=sys.stderr)
        return 1
    print(f'sim watchdog: restarted {args.service}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
