"""Create a new village process end to end: its own DB, its own roster seed,
registered, launchable, and (G6, 2026-12-23) verified alive.

The operator's architecture (2026-11-06): one parent DB/process for the
org (chief of staff, regional VP, bank, registry, operator console) and
one DB + process per village. This tool performs the creation side:

  1. initializes the village's OWN database (full schema via serve.init_db
     in a subprocess with THINK_TANK_DB_URL pointed at the new DSN);
  2. writes the village's env file (world/.env.village-<id>) when roster
     seeds are supplied, so a reboot relaunches the same people;
  3. registers the village in the parent's registry (id, name, api base);
  4. optionally registers a PILOT CUSTOMER against the village (budget,
     deliverable namespace) so the bank's cost gates apply from minute one;
  5. on macOS with --launchd: writes and loads the launchd plist via
     village_plist so the village survives host reboots;
  6. with --wait: polls the parent registry until the village's first
     heartbeat lands (liveness == 'alive') or times out.

Nothing is migrated: a new village starts EMPTY and hires/grows inside
its own process (its own .env SEED_ROSTER decides who exists there).
Moving EXISTING teams between villages is deliberate surgery, not this
tool's job.

Usage:
  python3 tools/village_new.py --id north --name "North Village" \
      --dsn postgresql://.../think_tank_north --api-base http://127.0.0.1:8938 \
      [--port 8938 --host 127.0.0.1 --seed-roster 'ven|Venus|...|Director'] \
      [--customer 'Acme LLP' --budget 500] [--launchd] [--wait 120]
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORLD = os.path.join(ROOT, 'world')
REGISTRY_STALE_S = 5 * 60


def _parent_token():
    env_path = os.path.join(ROOT, '.env')
    if os.path.exists(env_path):
        for line in open(env_path, encoding='utf-8'):
            if line.startswith('THINK_TANK_PARENT_TOKEN='):
                return line.split('=', 1)[1].strip()
    return ''


def _init_village_db(dsn):
    env = dict(os.environ)
    env['THINK_TANK_DB_URL'] = dsn
    code = (
        'import sys; sys.path.insert(0, %r); '
        'import serve; serve.init_db(); print("schema ok")' % WORLD)
    out = subprocess.run([sys.executable, '-c', code], env=env,
                         capture_output=True, text=True, cwd=ROOT,
                         timeout=120)
    if 'schema ok' not in out.stdout:
        raise SystemExit(f'village DB init failed:\n{out.stdout}\n{out.stderr}')
    return out.stdout.strip()


def _post_json(parent_url, path, token, payload, timeout=10):
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        f'{parent_url}{path}', data=body, method='POST',
        headers={'Content-Type': 'application/json',
                 'X-Parent-Token': token,
                 'Cookie': os.environ.get('THINK_TANK_SESSION_COOKIE', '')})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def _register_in_parent(parent_url, token, vid, name, api_base):
    try:
        return _post_json(parent_url, '/api/villages/registry', token,
                          {'id': vid, 'name': name, 'apiBase': api_base})
    except Exception as exc:
        print(f'[warn] parent registration failed ({exc}); the village '
              'process still runs, register it later with the same call.')
        return None


def _write_env_file(vid, args, parent_url, token):
    path = os.path.join(WORLD, f'.env.village-{vid}')
    lines = [
        f'THINK_TANK_DB_URL={args.dsn}',
        f'THINK_TANK_VILLAGE={vid}',
        f'THINK_TANK_PARENT_URL={parent_url}',
        f'THINK_TANK_PARENT_TOKEN={token}',
    ]
    if args.seed_roster:
        lines.append(f'THINK_TANK_SEED_ROSTER={args.seed_roster}')
    if args.seed_director_map:
        lines.append(f'THINK_TANK_SEED_DIRECTOR_MAP={args.seed_director_map}')
    if args.seed_admin_ids:
        lines.append(f'THINK_TANK_SEED_ADMIN_IDS={args.seed_admin_ids}')
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines) + '\n')
    os.chmod(path, 0o600)
    return path


def _register_customer(parent_url, token, vid, name, budget):
    """Register the pilot customer against this village so the bank's
    `__customer__/<id>` budget gate governs its spend from the start.
    Session cookie needed (the operator surface): without one it is a
    printed reminder, never a blocking error."""
    cookie = os.environ.get('THINK_TANK_SESSION_COOKIE', '')
    body = json.dumps({'id': vid, 'name': name, 'villageId': vid,
                       'budgetMonthUsd': budget}).encode()
    req = urllib.request.Request(
        f'{parent_url}/api/pilot/customers', data=body, method='POST',
        headers={'Content-Type': 'application/json',
                 'Cookie': cookie})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        print(f'[warn] pilot customer registration failed '
              f'({exc.code}): set it with POST /api/pilot/customers.')
        return None
    except Exception as exc:
        print(f'[warn] pilot customer registration failed ({exc}).')
        return None


def _install_launchd(vid, args, parent_url, token):
    """macOS only: write + load the launchd plist via village_plist so the
    village survives host reboots. On other hosts this prints the manual
    step instead of failing."""
    if sys.platform != 'darwin':
        print('[skip] --launchd is macOS-only on this host; use the printed '
              'launch command under a process supervisor of your own.')
        return
    try:
        import importlib.util
        import plistlib
        spec = importlib.util.spec_from_file_location(
            'village_plist', os.path.join(ROOT, 'tools', 'village_plist.py'))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        plist = mod.build_plist(vid, args.dsn, args.port, args.host,
                                parent_url, token, args.seed_roster,
                                args.seed_director_map, args.seed_admin_ids)
        path = os.path.join(os.path.expanduser('~'), 'Library',
                            'LaunchAgents', plist['Label'] + '.plist')
        with open(path, 'wb') as fh:
            plistlib.dump(plist, fh)
        print(f'wrote {path}')
        uid = os.getuid()
        subprocess.run(['launchctl', 'bootout', f'gui/{uid}/{plist["Label"]}'],
                       capture_output=True)
        r = subprocess.run(['launchctl', 'bootstrap', f'gui/{uid}', path],
                           capture_output=True, text=True)
        if r.returncode:
            print(f'[warn] launchctl bootstrap failed: '
                  f'{r.stderr.strip() or r.returncode}; load {path} by hand.')
        else:
            print(f'loaded {plist["Label"]} (gui/{uid})')
    except Exception as exc:
        print(f'[warn] launchd setup failed ({exc}); run '
              'tools/village_plist.py manually.')


def _wait_for_heartbeat(parent_url, token, vid, timeout_s):
    deadline = time.time() + max(0, int(timeout_s))
    last = None
    while time.time() < deadline:
        try:
            req = urllib.request.Request(
                f'{parent_url}/api/villages/registry',
                headers={'Cookie': os.environ.get(
                    'THINK_TANK_SESSION_COOKIE', '')})
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read())
            for row in data.get('villages') or []:
                if row.get('id') == vid:
                    last = row.get('liveness')
                    if last == 'alive':
                        print(f'[ok] {vid} is alive (heartbeat {int(time.time())})')
                        return True
            time.sleep(5)
        except Exception:
            time.sleep(5)
    print(f'[wait] timed out after {int(timeout_s)}s without an "alive" '
          f'heartbeat (last: {last}); if the registry view needs a session, '
          'export THINK_TANK_SESSION_COOKIE or check the village log.')
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--id', required=True)
    ap.add_argument('--name', required=True)
    ap.add_argument('--dsn', required=True,
                    help='e.g. postgresql://user:pass@host/db_name')
    ap.add_argument('--api-base', required=True,
                    help='the village process URL, e.g. http://127.0.0.1:8938')
    ap.add_argument('--parent-url',
                    default=os.environ.get('THINK_TANK_PARENT_URL',
                                           'http://100.96.104.61:8937'))
    ap.add_argument('--port', type=int, default=None,
                    help='port for the launch command / plist')
    ap.add_argument('--host', default=None,
                    help='bind host for the launch command / plist')
    ap.add_argument('--seed-roster', default='')
    ap.add_argument('--seed-director-map', default='')
    ap.add_argument('--seed-admin-ids', default='')
    ap.add_argument('--customer', default=None,
                    help='register a pilot customer (budget with --budget)')
    ap.add_argument('--budget', type=float, default=500.0,
                    help='monthly customer budget when --customer is given')
    ap.add_argument('--launchd', action='store_true',
                    help='write + load the launchd plist (macOS)')
    ap.add_argument('--wait', type=int, default=0, metavar='SECONDS',
                    help='poll the parent registry until the village is alive')
    args = ap.parse_args()
    token = _parent_token()
    print(f'[1/5] initializing DB {args.dsn.rsplit("/", 1)[-1]} ...')
    _init_village_db(args.dsn)
    print('[2/5] registering in the parent registry ...')
    result = _register_in_parent(args.parent_url, token,
                                 args.id, args.name, args.api_base)
    print(json.dumps(result) if result else '(not registered)')
    env_path = None
    if any((args.seed_roster, args.seed_director_map, args.seed_admin_ids)):
        env_path = _write_env_file(args.id, args, args.parent_url, token)
        print(f'[3/5] village env written: {env_path}')
    else:
        print('[3/5] no seeds given; skipped the village env file '
              '(a seedless village starts empty by design)')
    if args.customer:
        print(f'[4/5] registering pilot customer "{args.customer}" ...')
        rec = _register_customer(args.parent_url, token, args.id,
                                 args.customer, args.budget)
        print(json.dumps(rec) if rec else '(not registered; see warning above)')
    else:
        print('[4/5] no pilot customer; skipping the customer ledger')
    print('[5/5] launch the village process with:\n')
    port = args.port or int(
        (args.api_base.rsplit(':', 1)[-1] or '8936').split('/')[0] or '8936')
    host = args.host or args.api_base.split('//', 1)[-1].split(':')[0]
    print(f'  cd {WORLD} && THINK_TANK_DB_URL={args.dsn} '
          f'THINK_TANK_VILLAGE={args.id} '
          f'THINK_TANK_PARENT_URL={args.parent_url} '
          f'THINK_TANK_PARENT_TOKEN=<token> '
          f'{sys.executable} serve.py {port} '
          f'--host={host} --max-idle-minutes=0\n')
    if args.seed_roster and not env_path:
        print('Reminder: the village env carries the roster you passed; '
              'keep .env.village-%s beside the village for relaunches.'
              % args.id)
    _install_launchd(args.id, args, args.parent_url, token)
    if args.wait:
        _wait_for_heartbeat(args.parent_url, token, args.id, args.wait)
    print(f'[done] {time.strftime("%Y-%m-%d %H:%M:%S")}')


if __name__ == '__main__':
    main()
