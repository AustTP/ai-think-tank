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
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_HEARTBEAT = '/tmp/think-tank-sim-heartbeat.json'
DEFAULT_PAUSE_FILE = '/tmp/think-tank-sim-watchdog-pause'
DEFAULT_MAX_AGE_S = 300
# Boot grace (2026-12-02): a slow boot -- archive load, first saves over a
# DB link -- can keep the heartbeat past the staleness limit for minutes.
# Without grace the watchdog restarted the half-booted service every timer
# fire (the 2026-12-02 morning kill-loop). 15 minutes covers the slowest
# observed boot (4 min) with margin; 0 disables.
DEFAULT_BOOT_GRACE_S = 900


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


def service_age_s(service):
    """Seconds since the service last entered the active state, or None when
    systemd cannot say (unit absent, systemctl missing, inactive unit, no
    permission). None means 'no grace information': the caller falls back to
    the plain stale check. systemd's ActiveEnterTimestampMonotonic and
    Python's CLOCK_MONOTONIC share one clock, so the subtraction is exact."""
    try:
        out = subprocess.run(
            ['systemctl', 'show', service,
             '-p', 'ActiveEnterTimestampMonotonic', '--value'],
            capture_output=True, text=True, timeout=10)
        if out.returncode != 0:
            return None
        val = (out.stdout or '').strip()
        if not val or val == '0':
            return None
        entered_us = float(val)
    except Exception:
        # The grace probe is best-effort: any failure (no systemd, odd
        # output, a stubbed subprocess) falls back to the plain stale check.
        return None
    now_us = time.clock_gettime(time.CLOCK_MONOTONIC) * 1_000_000
    return max(0.0, (now_us - entered_us) / 1_000_000)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--heartbeat', default=DEFAULT_HEARTBEAT)
    parser.add_argument('--max-age-s', type=int, default=DEFAULT_MAX_AGE_S)
    parser.add_argument('--pause-file', default=DEFAULT_PAUSE_FILE,
                        help='touch this file to suppress restarts for maintenance')
    parser.add_argument('--service', default='think-tank.service')
    parser.add_argument('--missing-ok', action='store_true',
                        help='a MISSING heartbeat file is idle, not wedged '
                             '(village workers before their first team '
                             'move-in: the sim idles on an empty DB and '
                             'writes nothing). An existing-but-stale file '
                             'still restarts.')
    parser.add_argument('--boot-grace-s', type=int, default=DEFAULT_BOOT_GRACE_S,
                        help='skip the restart when the service started less '
                             'than this many seconds ago (0 disables)')
    parser.add_argument('--restart', action='store_true',
                        help='restart the service when the tick is stale')
    args = parser.parse_args(argv)

    if args.pause_file and Path(args.pause_file).exists():
        print(f'sim liveness check paused by {args.pause_file}')
        return 0
    if args.missing_ok and not Path(args.heartbeat).exists():
        print(f'sim heartbeat: no file yet at {args.heartbeat} (missing-ok: '
              'idle before first tick)')
        return 0
    fresh, detail = heartbeat_is_fresh(args.heartbeat, args.max_age_s)
    if fresh:
        print(f'sim heartbeat: {detail}')
        return 0
    print(f'sim watchdog: {detail}', file=sys.stderr)
    if not args.restart:
        return 2
    if args.boot_grace_s > 0:
        age = service_age_s(args.service)
        if age is not None and age < args.boot_grace_s:
            print(f'sim watchdog: stale tick, but {args.service} booted '
                  f'{age:.0f}s ago (< {args.boot_grace_s}s boot grace); '
                  'not restarting')
            return 0
    try:
        subprocess.run(['systemctl', 'restart', args.service], check=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f'sim watchdog: restart failed: {exc}', file=sys.stderr)
        return 1
    print(f'sim watchdog: restarted {args.service}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
