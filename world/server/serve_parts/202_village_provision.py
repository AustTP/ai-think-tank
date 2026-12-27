"""Village provisioning control plane (80k redesign S1, 2026-12-24).

The 2026-12-23 assessment's four global bottlenecks listed operator-run
provisioning as one; the spun-out-village work made every tenant a
separate process, so the remaining human step is the act of provisioning
itself (tools/village_new.py + a hand-typed docker run). This part turns
that into one authenticated API call:

  POST /api/ops/villages/provision
    {id, name?, seedRoster?, seedDirectorMap?, seedAdminIds?,
     customerName?, budgetMonthUsd?, port?, image?, waitSeconds?}

Steps, in order, each reported in the response:
  db         role + database on the parent's own postgres server, then a
             full schema init via serve.init_db() in a subprocess with the
             new DSN (the same path tools/village_new.py uses)
  env        world/.env.village-<id>, mode 0600 -- the container boots with
             --env-file, so a seedless environment file is NOT an option
             (the 2026-12-24 pilotdemo drill: a village created without its
             env file booted empty and its tier loop crashed on None state)
  container  docker run from the parent's own socket: host network, restart
             unless-stopped, the repo and /tmp bind mounts, serve.py on the
             village port
  registry   villages_registry row (the same upsert 194's POST uses)
  customer   optional pilot customer + monthly budget through the state
             blob, same clamps as 492's endpoint
  liveness   best-effort wait for the first heartbeat in the registry

Idempotency: every step refuses a pre-existing artifact (registry row,
database, role, container, env file) with 409 before anything runs. If a
later step fails after the container was created, the container is removed
again (it was seconds old and served nothing); the database and env file
are reported for operator cleanup, never dropped silently.

Gating: a player session is required, the endpoint lives under /api/ops/
(unreachable by agent api_call policy), and the whole provision is
confirmation-gated (428 propose/confirm) when
REQUIRE_CONFIRMATION_FOR_EXECUTION holds -- a call that creates databases
and launches containers is exactly the class of mutation G8's gate exists
for.
"""
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
import urllib.parse

from fastapi import Request
from fastapi.responses import JSONResponse

_VILLAGE_ID_RE = re.compile(r'[a-z][a-z0-9-]{1,31}\Z')
_CONTAINER_IMAGE_DEFAULT = 'ai-think-tank-server:latest'
_PORT_SCAN_BASE = 8938
_PORT_SCAN_SPAN = 50
_SCHEMA_INIT_TIMEOUT_S = 180


def _provision_steps_reset():
    return {'db': None, 'env': None, 'container': None,
            'registry': None, 'customer': None, 'liveness': None,
            'seed': None}


def _config(key):
    """The project's config precedence: process env first, then the repo
    .env (_load_env's parse). The parent container carries its DSN in the
    .env, not in os.environ -- the live drill hit exactly that."""
    val = (os.environ.get(key) or '').strip()
    if val:
        return val
    try:
        return (_load_env() or {}).get(key, '')
    except Exception:
        return ''


def _base_dsn():
    return _config('THINK_TANK_DB_URL')


def _advertised_origin(host_header):
    """The parent's dialable origin, for village env files and api_base.
    The live drill's finding: the parent process carries no PARENT_URL
    config (it IS the parent), and it binds its public interface only --
    a village pointed at 127.0.0.1 gets connection-refused on every beat.
    The request's own Host header is the address the operator actually
    dialed; the repo .env's SELF_BASE_URL is the standing public address;
    THINK_TANK_PARENT_URL is the last config fallback."""
    hh = (host_header or '').strip()
    if hh:
        return f'http://{hh}'
    for key in ('SELF_BASE_URL', 'THINK_TANK_PARENT_URL'):
        val = _config(key)
        if val:
            return val.rstrip('/')
    return 'http://127.0.0.1:8936'


def _origin_host(origin):
    return urllib.parse.urlparse(origin).hostname or '127.0.0.1'


def _village_dsn(vid, password, db_host=None, db_port=None):
    """The new village's DSN on the same postgres server the parent uses,
    swapping user/db/password and keeping the host:port. db_host/db_port
    come from the placement's host entry when provisioning onto another
    host (a remote village cannot reach 127.0.0.1:5433)."""
    base = urllib.parse.urlparse(_base_dsn())
    host = db_host or base.hostname or '127.0.0.1'
    port = db_port or base.port or 5432
    return (f'postgresql://{vid}:{password}@{host}:{port}/'
            f'think_tank_{vid}')


def _fleet_hosts():
    """The placement registry: FLEET_HOSTS in the repo .env (or env) as
    JSON {name: {docker, repoRoot, dbHost, publicHost}}. 'local' always
    exists and reproduces today's behavior byte for byte; unknown or
    malformed JSON yields just the local entry (fail-open, never a
    broken provision)."""
    raw = _config('FLEET_HOSTS')
    hosts = {}
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                hosts = {str(k): v for k, v in parsed.items()
                         if isinstance(v, dict)}
        except Exception:
            hosts = {}
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    base = urllib.parse.urlparse(_base_dsn())
    hosts.setdefault('local', {
        'docker': 'local',
        'repoRoot': root,
        'dbHost': base.hostname or '127.0.0.1',
        'dbPort': base.port or 5432,
    })
    return hosts


def _host_placement(name, advertised):
    """Resolve one placement: (docker endpoint or None-for-local,
    repo root, db host, db port, public host). Local keeps the request's
    Host header as the public address (the operator dialed it); remote
    entries must declare their own publicHost -- a village on another
    host advertises that host's address, not the parent's."""
    entry = _fleet_hosts().get(str(name or 'local'))
    if entry is None:
        return None
    docker = entry.get('docker') or 'local'
    if docker == 'local':
        docker = None
    base = urllib.parse.urlparse(_base_dsn())
    return {
        'docker': docker,
        'repoRoot': entry.get('repoRoot') or os.path.dirname(
            os.path.dirname(os.path.abspath(__file__))),
        'dbHost': entry.get('dbHost') or base.hostname or '127.0.0.1',
        'dbPort': entry.get('dbPort') or base.port or 5432,
        'publicHost': (entry.get('publicHost')
                       if entry.get('publicHost') else advertised),
    }


def _create_village_database(vid, password, db_host=None, db_port=None):
    """CREATE ROLE + CREATE DATABASE on the parent's postgres server, then
    report the DSN. Refuses (returns (None, reason)) when the role or the
    database already exists -- provisioning never adopts an unknown
    database. CREATE DATABASE cannot run inside a transaction: the
    connection runs with autocommit."""
    base = urllib.parse.urlparse(_base_dsn())
    if not base.hostname:
        return None, 'THINK_TANK_DB_URL is not a postgres DSN'
    import psycopg2
    admin_dsn = urllib.parse.ParseResult(
        scheme=base.scheme, netloc=f'{base.username}:{base.password or ""}'
        f'@{base.hostname}:{base.port or 5432}', path='/postgres',
        params='', query='', fragment='').geturl()
    conn = psycopg2.connect(admin_dsn)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT 1 FROM pg_roles WHERE rolname = %s', (vid,))
            if cur.fetchone():
                return None, f'role {vid} already exists'
            cur.execute('SELECT 1 FROM pg_database WHERE datname = %s',
                        (f'think_tank_{vid}',))
            if cur.fetchone():
                return None, f'database think_tank_{vid} already exists'
            cur.execute('CREATE ROLE %s LOGIN PASSWORD %%s' % vid,
                        (password,))
            cur.execute('CREATE DATABASE think_tank_%s OWNER %s' % (vid, vid))
    finally:
        conn.close()
    return _village_dsn(vid, password, db_host, db_port), None


def _init_village_schema(dsn):
    """Full schema via serve.init_db() in a subprocess with the village
    DSN (the same shape tools/village_new.py runs). In-process would leak
    the parent's own DB env into the new database's first boot."""
    # Parts are exec'd into serve's namespace WITHOUT their own __file__
    # (serve.py compiles each part with only a filename), so __file__ here
    # is world/serve.py: one dirname is the world dir, two is the repo
    # root. The live drill caught the three-dirname version writing
    # /home/ubuntu/world.
    world_dir = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(world_dir)
    env = dict(os.environ)
    env['THINK_TANK_DB_URL'] = dsn
    code = ('import sys; sys.path.insert(0, %r); '
            'import serve; serve.init_db(); print("schema ok")' % world_dir)
    out = subprocess.run([sys.executable, '-c', code], env=env,
                         capture_output=True, text=True, cwd=root,
                         timeout=_SCHEMA_INIT_TIMEOUT_S)
    if 'schema ok' not in out.stdout:
        raise RuntimeError(f'schema init failed: '
                           f'{(out.stderr or out.stdout)[-400:]}')


_ENV_DIR = None  # tests inject a temp dir; None = the real world/ dir


def _village_env_dir():
    return _ENV_DIR or os.path.dirname(os.path.abspath(__file__))


def _village_pg_pool_max():
    """Provisioning-time pool size for village workers (operator,
    2026-12-27): default 10, settable as THINK_TANK_VILLAGE_PG_POOL_MAX in
    the parent's env or repo .env. Resolved once per provision and written
    into the village's env file, so it stays a per-tenant artifact a human
    can hand-edit without touching the parent."""
    raw = (_config('THINK_TANK_VILLAGE_PG_POOL_MAX') or '10').strip()
    try:
        return str(max(1, int(raw)))
    except ValueError:
        return '10'


def _write_village_env_file(vid, dsn, seeds, parent_origin):
    """The village env file, mode 0600, ALWAYS written: the container
    boots with --env-file and a seedless boot was the live drill's bug."""
    path = os.path.join(_village_env_dir(), f'.env.village-{vid}')
    if os.path.exists(path):
        return None, f'{path} already exists'
    parent_url = parent_origin
    token = _config('THINK_TANK_PARENT_TOKEN')
    # Shared-Postgres connection budget (operator, 2026-12-27): every
    # village process sharing the same tank-pg instance gets a small
    # per-process pool, so PG's max_connections=100 stays clear for the
    # parent (whose own pool peaks near its 50 default) as villages scale.
    lines = [
        f'THINK_TANK_DB_URL={dsn}',
        f'THINK_TANK_VILLAGE={vid}',
        f'THINK_TANK_PARENT_URL={parent_url}',
        f'THINK_TANK_PARENT_TOKEN={token}',
        f'THINK_TANK_PG_POOL_MAX={_village_pg_pool_max()}',
    ]
    for key, val in (('THINK_TANK_SEED_ROSTER', seeds.get('seedRoster')),
                     ('THINK_TANK_SEED_DIRECTOR_MAP',
                      seeds.get('seedDirectorMap')),
                     ('THINK_TANK_SEED_ADMIN_IDS', seeds.get('seedAdminIds'))):
        if val:
            lines.append(f'{key}={val}')
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines) + '\n')
    os.chmod(path, 0o600)
    return path, None


def _docker(*args, timeout=60):
    return subprocess.run(['docker', *args], capture_output=True,
                          text=True, timeout=timeout)


def _container_exists(name):
    out = _docker('container', 'inspect', '-s', name)
    if out.returncode == 0:
        return True
    if ('No such object' in (out.stderr or '')
            or 'No such container' in (out.stderr or '')):
        return False
    raise RuntimeError(f'docker inspect failed: {(out.stderr or "")[-200:]}')


def _port_free(port, host='0.0.0.0'):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def _pick_village_port(preferred, registry_taken):
    """First free port: the caller's preference, then the scan range,
    never a port the registry already advertises."""
    tried = []
    if preferred:
        tried.append(int(preferred))
    for port in range(_PORT_SCAN_BASE,
                      _PORT_SCAN_BASE + _PORT_SCAN_SPAN):
        if port not in tried:
            tried.append(port)
    for port in tried:
        if port in registry_taken:
            continue
        if _port_free(port):
            return port
    return None


def _launch_village_container(vid, port, env_path, image, bind_host,
                              docker_endpoint=None, repo_root=None):
    """docker run with the flags the live recipe verified: host network,
    restart unless-stopped, uid 1001, the repo + /tmp bind mounts, and
    --env-file (a village container without its env file is the bug this
    week's drill caught). A placement's docker endpoint (tcp/ssh) rides
    -H so the same recipe lands on any fleet host; repo_root is the path
    ON THAT HOST (the bind mounts are host-local paths)."""
    root = repo_root or os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))
    name = f'ai-village-{vid}'
    argv = ['docker']
    if docker_endpoint:
        argv += ['-H', docker_endpoint]
    argv += ['run', '-d', '--name', name,
            '--network', 'host', '--restart', 'unless-stopped',
            '--user', '1001:1001', '--init', '--memory', '6g',
            '--env-file', env_path,
            # 2026-12-26, overnight postmortem: every village worker
            # bind-mounts /tmp, and the sim heartbeat has a single default
            # path (/tmp/think-tank-sim-heartbeat.json). pilotdemo's healthy
            # tick overwrote the parent's stale heartbeat all night, so
            # sim_liveness.py reported 'fresh' every minute while the parent
            # tank sat wedged for 3h45m. Each village gets its OWN heartbeat
            # path; the parent keeps the default the liveness unit reads.
            # (Explicit -e after --env-file wins over any env-file value.)
            '-e', f'THINK_TANK_SIM_HEARTBEAT=/tmp/think-tank-sim-heartbeat-{vid}.json',
            '-v', f'{root}:{root}', '-v', '/tmp:/tmp',
            image, 'python3', 'serve.py', str(port),
            f'--host={bind_host}', '--max-idle-minutes=0']
    out = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError(f'docker run failed: {(out.stderr or "")[-300:]}')
    return name, argv


def _register_village_row(vid, name, api_base, db_url):
    """Same upsert 194's POST endpoint performs, called in-process. The
    DSN rides the row's db_url: the fleet view uses it to tell
    provisioned villages from registry-only entries."""
    _ensure_village_registry_table()
    with _db() as conn:
        conn.execute(
            'INSERT INTO villages_registry (id, name, api_base,'
            ' created_at, last_heartbeat_at, last_status, db_url)'
            ' VALUES (?, ?, ?, ?, NULL, NULL, ?)'
            ' ON CONFLICT(id) DO NOTHING',
            (vid, name, api_base, time.time(), db_url))


def _register_pilot_customer(cid, customer_name, budget,
                             customer_id=None):
    """The customer record through the state blob, same clamps as 492's
    endpoint (budget 0..10000, rounded to cents). With an explicit
    `customer_id` (2026-12-24: one customer, many villages) the call
    BINDS the new village into that customer's estate instead: the
    registry row gets the authoritative owner stamp and the record's
    villageIds list grows -- name and budget are untouched."""
    state = _state_begin()
    if not state:
        return 'state unavailable'
    customers = state.setdefault('pilotCustomers', {})
    if not isinstance(customers, dict):
        return 'pilotCustomers is not a map'
    if customer_id:
        rec = customers.get(customer_id)
        if not isinstance(rec, dict):
            return f'unknown customer {customer_id}'
        estate = [str(v) for v in (rec.get('villageIds') or [])
                  if isinstance(v, str) and v.strip()]
        if cid not in estate:
            estate.append(cid)
        rec['villageIds'] = estate
        # The parts share one namespace: 194's registry helper is global.
        err = _bind_village_customer(cid, customer_id)
        if err:
            return f'registry customer bind failed: {err}'
        customers[customer_id] = rec
    else:
        rec = customers.get(cid) if isinstance(customers.get(cid), dict) else {}
        rec['id'] = cid
        rec['name'] = (customer_name or '').strip() or cid
        rec['villageId'] = cid
        try:
            rec['budgetMonthUsd'] = round(max(0.0, min(10_000.0,
                                                       float(budget))), 2)
        except (TypeError, ValueError):
            return 'budgetMonthUsd must be a number'
        rec.setdefault('status', 'active')
        rec.setdefault('createdAt', int(time.time() * 1000))
        customers[cid] = rec
    save_state_to_db(state)
    pilot_customer_cache_invalidate()
    return None


def _trigger_roster_seed(api_base, dsn, tries=5):
    """Cold-start seeding only fires on a village's first AUTHENTICATED
    GET /api/state (the 2026-12-24 pilotdemo finding: a provisioned
    village whose UI was never opened idles seedless forever). The parent
    holds the village's own DSN, so it mints a short-lived session row and
    opens the state endpoint once. Best-effort: a failure is reported,
    never fatal."""
    sid = secrets.token_hex(16)
    now = time.time()
    import psycopg2
    conn = psycopg2.connect(dsn)
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute('INSERT INTO sessions (session_id, created_at,'
                        ' expires_at) VALUES (%s, %s, %s)',
                        (sid, now, now + 600))
    except Exception as exc:
        return f'session insert failed: {exc}'
    finally:
        conn.close()
    import urllib.request
    last = ''
    for _ in range(tries):
        try:
            req = urllib.request.Request(
                f'{api_base}/api/state',
                headers={'Cookie': f'ai_think_tank_session={sid}'})
            with urllib.request.urlopen(req, timeout=10) as resp:
                if resp.status == 200:
                    return None
        except Exception as exc:
            last = str(exc)
        time.sleep(3)
    return f'state fetch failed after {tries} tries: {last}'


def _drop_village_database(vid):
    """DROP DATABASE + DROP ROLE for a retired village. Only ever called
    when the operator explicitly asked for it (dropDatabase=true) -- a
    village's ledger history is never dropped implicitly."""
    base = urllib.parse.urlparse(_base_dsn())
    if not base.hostname:
        return 'THINK_TANK_DB_URL is not a postgres DSN'
    import psycopg2
    admin_dsn = urllib.parse.ParseResult(
        scheme=base.scheme, netloc=f'{base.username}:{base.password or ""}'
        f'@{base.hostname}:{base.port or 5432}', path='/postgres',
        params='', query='', fragment='').geturl()
    conn = psycopg2.connect(admin_dsn)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            # Terminate the village's connections first: a live backend
            # holds the database and DROP DATABASE would fail.
            cur.execute(
                'SELECT pg_terminate_backend(pid) FROM pg_stat_activity'
                ' WHERE datname = %s AND pid <> pg_backend_pid()',
                (f'think_tank_{vid}',))
            cur.execute('DROP DATABASE IF EXISTS think_tank_%s' % vid)
            cur.execute('DROP ROLE IF EXISTS %s' % vid)
    finally:
        conn.close()
    return None


def _wait_for_first_heartbeat(vid, deadline_s):
    """Poll the registry table (in-process) until this village's first
    heartbeat lands. Best-effort: a timeout is reported, never fatal --
    the village may simply be slow to boot."""
    started = time.time()
    while time.time() - started < deadline_s:
        time.sleep(5)
        try:
            with _db() as conn:
                row = conn.execute(
                    'SELECT last_heartbeat_at FROM villages_registry'
                    ' WHERE id = ?', (vid,)).fetchone()
            if row and row[0] and row[0] >= started - 5:
                return True
        except Exception:
            pass
    return False


@app.post('/api/ops/villages/provision')
async def ops_village_provision(request: Request):
    from serve import (SESSION_COOKIE_NAME, log_action, verify_session)
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'player session required'},
                            status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    body = body if isinstance(body, dict) else {}
    origin = _advertised_origin(request.headers.get('host'))
    advertised = _origin_host(origin)
    placement = _host_placement(body.get('host'), advertised)
    if placement is None:
        return JSONResponse(
            {'error': f"unknown placement host: {body.get('host')}"},
            status_code=400)
    vid = str(body.get('id') or '').strip()
    if not _VILLAGE_ID_RE.fullmatch(vid):
        return JSONResponse(
            {'error': 'id must match [a-z][a-z0-9-]{1,31}'}, status_code=400)
    confirmation_error, confirmation_id = _confirmation_gate_or_response(
        body, 'player', 'villageProvision',
        {'villageId': vid},
        {'host': body.get('host') or 'local',
         'customer': body.get('customerName') or None,
         'budget': body.get('budgetMonthUsd')})
    if confirmation_error:
        return confirmation_error

    steps = _provision_steps_reset()
    try:
        # Refusals first: provisioning never adopts existing artifacts.
        with _db() as conn:
            _ensure_village_registry_table()
            row = conn.execute(
                'SELECT id FROM villages_registry WHERE id = ?',
                (vid,)).fetchone()
        if row:
            return JSONResponse(
                {'error': f'village {vid} is already registered',
                 'steps': steps}, status_code=409)
        if os.path.exists(os.path.join(_village_env_dir(),
                                       f'.env.village-{vid}')):
            return JSONResponse(
                {'error': f'env file .env.village-{vid} already exists',
                 'steps': steps}, status_code=409)
        name = f'ai-village-{vid}'
        try:
            if _container_exists(name):
                return JSONResponse(
                    {'error': f'container {name} already exists',
                     'steps': steps}, status_code=409)
        except RuntimeError as exc:
            return JSONResponse({'error': str(exc), 'steps': steps},
                                status_code=500)

        taken = set()
        try:
            with _db() as conn:
                taken = {int((r[0] or '').rsplit(':', 1)[-1])
                         for r in conn.execute(
                             'SELECT api_base FROM villages_registry'
                             ' WHERE api_base IS NOT NULL').fetchall()}
        except Exception:
            taken = set()
        port = _pick_village_port(body.get('port'), taken)
        if not port:
            return JSONResponse({'error': 'no free port in the scan range',
                                 'steps': steps}, status_code=503)

        password = secrets.token_hex(12)
        dsn, err = _create_village_database(
            vid, password, db_host=placement['dbHost'],
            db_port=placement['dbPort'])
        if err:
            return JSONResponse({'error': err, 'steps': steps},
                                status_code=409)
        steps['db'] = f'think_tank_{vid} created on the parent server'
        _init_village_schema(dsn)
        steps['db'] += ' + schema initialized'

        env_path, err = _write_village_env_file(vid, dsn, body, origin)
        if err:
            return JSONResponse(
                {'error': err,
                 'steps': steps,
                 'cleanup': f'drop database think_tank_{vid} if unwanted'},
                status_code=500)
        steps['env'] = env_path

        container = None
        try:
            container, _argv = _launch_village_container(
                vid, port, env_path,
                str(body.get('image') or _CONTAINER_IMAGE_DEFAULT),
                placement['publicHost'],
                docker_endpoint=placement['docker'],
                repo_root=placement['repoRoot'])
            steps['container'] = container
        except Exception as exc:
            # Nothing to roll back yet beyond the env file + database,
            # both reported rather than dropped.
            return JSONResponse(
                {'error': str(exc), 'steps': steps,
                 'cleanup': f'drop database think_tank_{vid} and remove '
                            f'{env_path} if unwanted'},
                status_code=500)

        try:
            api_base = f'http://{advertised}:{port}'
            _register_village_row(vid, str(body.get('name') or '').strip()
                                  or vid, api_base, dsn)
            steps['registry'] = api_base
        except Exception as exc:
            # The container was seconds old and served nothing: remove it
            # rather than leave an unregistered process the operator must
            # hunt down.
            try:
                _docker('rm', '-f', container)
            except Exception:
                pass
            steps['container'] = f'{container} (removed: registry failed)'
            return JSONResponse(
                {'error': f'registry write failed: {exc}', 'steps': steps,
                 'cleanup': f'drop database think_tank_{vid} and remove '
                            f'{env_path} if unwanted'},
                status_code=500)

        if body.get('customerName') or body.get('customerId'):
            err = _register_pilot_customer(
                vid, str(body.get('customerName') or ''),
                body.get('budgetMonthUsd', 500.0),
                customer_id=str(body.get('customerId') or '') or None)
            steps['customer'] = err or 'registered'
            if err:
                log_action('player', 'village_provision_customer_failed',
                           {'villageId': vid, 'reason': err},
                           authorized=True)

        raw_wait = body.get('waitSeconds')
        wait_s = (90 if raw_wait is None
                  else max(0, min(180, int(raw_wait))))
        alive = _wait_for_first_heartbeat(vid, wait_s) if wait_s else None
        steps['liveness'] = ('alive' if alive else
                             f'no heartbeat within {wait_s}s' if wait_s
                             else 'not waited')
        if wait_s:
            # Seed whenever a wait was requested, alive or not: the
            # s4probe drill hit the race where the heartbeat lands a
            # second AFTER the wait gives up -- the village comes up but
            # never gets its roster. The seed's own retries absorb a
            # not-yet-listening village; a failure is reported, never
            # fatal.
            steps['seed'] = (_trigger_roster_seed(steps['registry'], dsn)
                             or 'roster seeded')
        log_action('player', 'village_provisioned',
                   {'villageId': vid, 'port': port, 'apiBase': steps[
                       'registry'], 'customer': steps['customer'],
                       'alive': alive}, authorized=True)
        gate_finish(confirmation_id)
        return JSONResponse({'ok': True, 'villageId': vid, 'port': port,
                             'host': body.get('host') or 'local',
                             'steps': steps})
    except Exception as exc:
        return JSONResponse({'error': f'provision failed: {exc}',
                             'steps': steps}, status_code=500)

@app.post('/api/ops/villages/{village_id}/deprovision')
async def ops_village_deprovision(village_id: str, request: Request):
    """Retire a tenant village: stop + remove its container, disable its
    registry row (retained for audit), and -- ONLY on an explicit
    dropDatabase=true -- drop its database and role. Ledger history is
    never dropped implicitly."""
    from serve import (SESSION_COOKIE_NAME, log_action, verify_session)
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'player session required'},
                            status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}
    confirmation_error, confirmation_id = _confirmation_gate_or_response(
        body, 'player', 'villageDeprovision', {'villageId': village_id},
        {'dropDatabase': bool(body.get('dropDatabase')),
         'reason': body.get('reason') or ''})
    if confirmation_error:
        return confirmation_error

    _ensure_village_registry_table()
    with _db() as conn:
        row = conn.execute(
            'SELECT id FROM villages_registry WHERE id = ?',
            (village_id,)).fetchone()
    if not row:
        return JSONResponse({'error': f'unknown village: {village_id}'},
                            status_code=404)
    steps = {}
    name = f'ai-village-{village_id}'
    try:
        if _container_exists(name):
            out = _docker('rm', '-f', name)
            if out.returncode != 0:
                return JSONResponse(
                    {'error': f'container removal failed: '
                              f'{(out.stderr or "")[-200:]}',
                     'steps': steps}, status_code=500)
            steps['container'] = f'{name} removed'
        else:
            steps['container'] = f'{name} not present (already gone)'
    except RuntimeError as exc:
        return JSONResponse({'error': str(exc), 'steps': steps},
                            status_code=500)

    with _db() as conn:
        conn.execute(
            'UPDATE villages_registry SET disabled = ? WHERE id = ?',
            ('1', village_id))
    steps['registry'] = 'disabled (row retained for audit)'

    if body.get('dropDatabase'):
        err = _drop_village_database(village_id)
        if err:
            return JSONResponse({'error': err, 'steps': steps},
                                status_code=500)
        steps['database'] = (f'think_tank_{village_id} + role dropped '
                             '(operator-requested)')
    else:
        steps['database'] = (f'think_tank_{village_id} retained '
                             '(dropDatabase not requested)')
    log_action('player', 'village_deprovisioned',
               {'villageId': village_id,
                'dropDatabase': bool(body.get('dropDatabase')),
                'reason': str(body.get('reason') or '')[:300]},
               authorized=True)
    gate_finish(confirmation_id)
    return JSONResponse({'ok': True, 'villageId': village_id,
                         'steps': steps,
                         'note': 'env file .env.village-'
                                 f'{village_id} retained; delete by hand'})
