"""Enable, use, and disable the operator's iPhone as this VM's exit node.

Registered in cli_tools.json as `tailscale_exit_status` (read-only),
`tailscale_exit_on` and `tailscale_exit_off` (both commit-tier).

Two halves:

* The Tailscale cloud API (api.tailscale.com) approves/unapproves the
  phone's exit-node routes (0.0.0.0/0, ::/0). Authenticated with
  TAILSCALE_API_KEY from the repo .env (same file and parse rules as the
  server's own _load_env). Route approval is what makes the phone usable
  as an exit node at the tailnet level.
* The local tailscaled control socket selects/deselects the phone as THIS
  node's exit node (`tailscale set --exit-node=...`). The server container
  bind-mounts /var/run/tailscale and the tailscale CLI, so the same script
  runs unchanged on the host and inside the container; uid 1001 may mutate
  because the operator ran `tailscale set --operator=ubuntu`.

The phone must have "Run as Exit Node" enabled in its Tailscale app; no API
can flip that device-side toggle. `on` refuses when the phone is offline
instead of blackholing the VM's traffic. While the exit node is active,
every outbound connection (model calls, scrapes, everything) rides the
phone -- call `off` when the task is done.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

WORLD_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO_DIR = os.path.dirname(WORLD_DIR)
ENV_PATH = os.path.join(REPO_DIR, '.env')

API_BASE = 'https://api.tailscale.com/api/v2'
EXIT_ROUTES = ['0.0.0.0/0', '::/0']
API_TIMEOUT_S = 20
TS_SOCKET = os.environ.get('TS_SOCKET') or '/var/run/tailscale/tailscaled.sock'


def _load_env():
    env = {}
    try:
        with open(ENV_PATH, encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    k, v = line.split('=', 1)
                    if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
                        v = v[1:-1]
                    env[k.strip()] = v
    except OSError:
        pass
    return env


def _cfg(name, default=''):
    env = _load_env()
    return os.environ.get(name) or env.get(name) or default


def _api_key():
    key = _cfg('TAILSCALE_API_KEY').strip()
    if not key:
        print('error: TAILSCALE_API_KEY is not set (add it to the repo .env)',
              file=sys.stderr)
    return key


def _api(method, path, key, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API_BASE + path, data=data, method=method)
    req.add_header('Authorization', 'Basic ' +
                   base64.b64encode((key + ':').encode()).decode())
    if data:
        req.add_header('Content-Type', 'application/json')
    try:
        with urllib.request.urlopen(req, timeout=API_TIMEOUT_S) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode())
        except (ValueError, OSError):
            return exc.code, {}
    except (urllib.error.URLError, OSError) as exc:
        raise SystemExit(f'error: tailscale API unreachable: {exc}')


def _ts_bin():
    for cand in (shutil.which('tailscale'),
                 '/usr/local/bin/tailscale', '/usr/bin/tailscale'):
        if cand and os.path.exists(cand):
            return cand
    raise SystemExit('error: tailscale CLI not found')


def _ts_json(*args):
    proc = subprocess.run(
        [_ts_bin(), *args], capture_output=True, text=True, timeout=30,
        env={**os.environ, 'TS_SOCKET': TS_SOCKET})
    if proc.returncode != 0:
        raise SystemExit(f'error: tailscale {" ".join(args)} failed: '
                         f'{proc.stderr.strip() or proc.stdout.strip()}')
    return json.loads(proc.stdout)


def _find_peer(target):
    status = _ts_json('status', '--json')
    for peer in (status.get('Peer') or {}).values():
        names = [peer.get('HostName') or '',
                 (peer.get('DNSName') or '').rstrip('.')]
        ips = peer.get('TailscaleIPs') or []
        if target in names or target in [n.split('.')[0] for n in names] \
                or target in ips:
            return peer
    return None


def _exit_state():
    prefs = _ts_json('debug', 'prefs')
    return (prefs.get('ExitNodeID') or '',
            prefs.get('ExitNodeIP') or '')


def _exit_label(state):
    node_id, node_ip = state
    return f'{node_id or "(none)"} via {node_ip or "(none)"}'


def _api_device(key, target):
    _, data = _api('GET', '/tailnet/-/devices', key)
    for dev in data.get('devices') or []:
        name = (dev.get('name') or '').rstrip('.')
        if target in [name, dev.get('hostname') or '',
                      name.split('.')[0]] \
                or target in (dev.get('ips') or []):
            return dev
    return None


def _api_device_id(key, target, peer):
    """Numeric cloud-API device id for the route endpoints. The local
    status JSON's Peer.ID is a node-key id (e.g. nnHRWhgV5211CNTRL), never
    numeric, so resolve through /tailnet/-/devices when needed."""
    cand = (peer or {}).get('ID') or ''
    if cand.isdigit():
        return cand
    if not key:
        return None
    dev = _api_device(key, target)
    did = str((dev or {}).get('id') or '')
    return did or None


def cmd_status(args):
    target = args.target
    peer = _find_peer(target)
    state = _exit_state()
    using = bool(state[0]) and (peer is None or state[0] == peer.get('ID')
                                or state[1] in
                                (peer.get('TailscaleIPs') or [None]))
    print(f'exit node target: {target}')
    print(f'phone online: {peer["Online"] if peer else "NOT FOUND on tailnet"}')
    if peer:
        print(f'phone tailaddr: {", ".join(peer.get("TailscaleIPs") or [])}')
        print(f'usable as exit node: {bool(peer.get("ExitNodeOption"))}')
    print(f'this VM routing through phone: {using}')
    print(f'current exit node: {_exit_label(state)}')
    key = _api_key()
    if key and peer:
        dev_id = _api_device_id(key, target, peer)
        if dev_id:
            code, routes = _api('GET', f'/device/{dev_id}/routes', key)
            if code == 200:
                advertised = routes.get('advertisedRoutes') or []
                approved = (routes.get('approvedRoutes')
                            or routes.get('enabledRoutes') or [])
                print(f'API advertised routes: {advertised}')
                print(f'API approved routes: {approved}')
            else:
                print(f'API route check skipped (status {code})')
        else:
            print('API route check skipped (device not found in tailnet API)')
    return 0


def cmd_on(args):
    target = args.target
    peer = _find_peer(target)
    if peer is None:
        raise SystemExit(f'error: peer {target!r} not found on the tailnet')
    if not peer.get('Online'):
        raise SystemExit(f'error: {target} is offline; not switching the '
                         'exit node (VM traffic would blackhole).')
    key = _api_key()
    dev_id = _api_device_id(key, target, peer)
    if key and dev_id:
        code, body = _api('POST', f'/device/{dev_id}/routes', key,
                          {'routes': EXIT_ROUTES})
        if code != 200:
            print(f'warning: route approval failed ({code}): {body}',
                  file=sys.stderr)
            print('usual cause: "Run as Exit Node" is not enabled in the '
                  'phone\'s Tailscale app.', file=sys.stderr)
        else:
            # approval must propagate into the local netmap before the
            # phone shows up as an ExitNodeOption; usually < 2s
            deadline = time.time() + 15
            while time.time() < deadline:
                peer = _find_peer(target)
                if peer and peer.get('ExitNodeOption'):
                    break
                time.sleep(2)
            else:
                peer = _find_peer(target)
    if not peer.get('ExitNodeOption'):
        raise SystemExit(f'error: {target} is not available as an exit node '
                         '(enable "Run as Exit Node" on the phone, or fix '
                         'route approval above) and refuses to switch.')
    ip = (peer.get('TailscaleIPs') or [None])[0]
    proc = subprocess.run(
        [_ts_bin(), 'set', '--exit-node=' + ip], capture_output=True,
        text=True, timeout=30, env={**os.environ, 'TS_SOCKET': TS_SOCKET})
    if proc.returncode != 0:
        raise SystemExit(f'error: tailscale set failed: '
                         f'{proc.stderr.strip() or proc.stdout.strip()}')
    state = _exit_state()
    print(f'exit node ON: routing this VM through {target} ({ip})')
    print(f'current exit node: {_exit_label(state)}')
    print('every outbound connection now rides the phone; call '
          'tailscale_exit_off when done.')
    return 0


def cmd_off(args):
    proc = subprocess.run(
        [_ts_bin(), 'set', '--exit-node='], capture_output=True, text=True,
        timeout=30, env={**os.environ, 'TS_SOCKET': TS_SOCKET})
    if proc.returncode != 0:
        raise SystemExit(f'error: tailscale set failed: '
                         f'{proc.stderr.strip() or proc.stdout.strip()}')
    print(f'exit node OFF: {_exit_label(_exit_state())}')
    print('routes stay approved; run `revoke` (operator CLI) to unapprove '
          'them via the API.')
    return 0


def cmd_revoke(args):
    key = _api_key()
    if not key:
        raise SystemExit(1)
    target = args.target
    dev = _api_device(key, target)
    if dev is None:
        raise SystemExit(f'error: device {target!r} not found via the API')
    code, body = _api('POST', f'/device/{dev["id"]}/routes', key,
                      {'routes': []})
    if code != 200:
        raise SystemExit(f'error: revoke failed ({code}): {body}')
    print(f'revoked exit-node route approval for {target} '
          f'(device {dev["id"]})')
    return 0


def cmd_approve(args):
    key = _api_key()
    if not key:
        raise SystemExit(1)
    target = args.target
    dev = _api_device(key, target)
    if dev is None:
        raise SystemExit(f'error: device {target!r} not found via the API')
    code, body = _api('POST', f'/device/{dev["id"]}/routes', key,
                      {'routes': EXIT_ROUTES})
    if code != 200:
        raise SystemExit(f'error: approve failed ({code}): {body} '
                         '(usual cause: "Run as Exit Node" not enabled on '
                         'the phone)')
    print(f'approved exit-node routes for {target} (device {dev["id"]}): '
          f'{", ".join(EXIT_ROUTES)}')
    return 0


def main(argv=None):
    default_target = _cfg('TAILSCALE_EXIT_NODE', 'iphone-14')
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--target', default=default_target,
                        help='phone hostname/MagicDNS label/tailaddr '
                             f'(default {default_target})')
    sub = parser.add_subparsers(dest='cmd', required=True)
    sub.add_parser('status', help='show exit-node state').set_defaults(fn=cmd_status)
    sub.add_parser('on', help='approve routes and route this VM via the phone').set_defaults(fn=cmd_on)
    sub.add_parser('off', help='stop routing via the phone').set_defaults(fn=cmd_off)
    sub.add_parser('approve', help='approve exit routes via the API').set_defaults(fn=cmd_approve)
    sub.add_parser('revoke', help='unapprove exit routes via the API').set_defaults(fn=cmd_revoke)
    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == '__main__':
    sys.exit(main())
