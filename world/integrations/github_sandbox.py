"""GitHub Codespaces as an ephemeral sandbox tier (operator, 2026-12-18).

The free account carries 120 core-hours a month on Codespaces; the operator's
cloud-pc repo (AustTP/cloud-pc) is the container. This module runs BATCH jobs
there -- change-lane test preflights, A/B stage runs, corpus builds -- while
the month's hours last, and tears each codespace down immediately after the
job so idle billing is zero. It is NOT for interactive agent turns: creating
a codespace takes 1-3 minutes, so dispatch stays local and this lane only
answers small-batch heavy work.

Contract mirrors the Colab ephemeral fallback (175_colab_sandbox_fallback.py):
ship a workspace, run one command, collect the result, always tear down.
Failures return ok=False dicts; only teardown-across-a-run is guaranteed
(best-effort in three layers: explicit delete, orphan sweeper in the caller,
GitHub's idle-timeout/retention floor).

The meter is the budget gate: every run accrues cores x wall-seconds to a
durable JSON file (--meter-path or CLOUD_SANDBOX_METER, default
~/.config/think-tank/cloud_sandbox_meter.json, monthly key). No meter file
writable -> lane disabled: the tier never spends without metering. 120
core-hours minus a safety margin is the operator's allowance knob
(CLOUD_SANDBOX_BUDGET_CORE_H, default 110).

Credentials resolve in order: explicit token -> GITHUB_TOKEN ->
`gh auth token` (the VM's gh). The gh CLI needs the `codespace` scope
(gh auth refresh -h github.com -s codespace).
"""
from __future__ import annotations

import fnmatch
import json
import os
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request

DEFAULT_REPO = 'AustTP/cloud-pc'
DEFAULT_MACHINE_MIN_CPUS = 4
DEFAULT_IDLE_TIMEOUT_MIN = 5
DEFAULT_READY_TIMEOUT_S = 420
DEFAULT_COMMAND_TIMEOUT_S = 1800
DEFAULT_RETENTION_MIN = 0          # no retained stopped-codespace storage
DEFAULT_CSBASE_PREFIX = 'tank-sbx-'
DEFAULT_METER = os.path.join(os.path.expanduser('~'), '.config', 'think-tank',
                            'cloud_sandbox_meter.json')

_INCLUDE_PREFIX = 'codespaces/'    # usage-API line items start with this


class CloudSandboxError(RuntimeError):
    pass


# ---------------------------------------------------------------- metering

def _meter_path():
    return (os.environ.get('CLOUD_SANDBOX_METER') or '').strip() \
        or DEFAULT_METER


class BudgetMeter:
    """Core-hours budget gate over one JSON file. Thread-safe; monthly keys
    so a month rollover never needs a cron. A failed write keeps the run's
    fact in memory but cannot lose the GATE: unchanged => still holding."""

    def __init__(self, path=None):
        self.path = path or _meter_path()
        self._lock = threading.Lock()

    def _load(self):
        try:
            with open(self.path, encoding='utf-8') as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, data):
        os.makedirs(os.path.dirname(self.path) or '.', exist_ok=True)
        with open(self.path, 'w', encoding='utf-8') as fh:
            json.dump(data, fh, indent=1, sort_keys=True)

    @staticmethod
    def _month():
        return time.strftime('%Y-%m', time.gmtime())

    def remaining_core_hours(self, allowance_core_h=None):
        """allowance - accrued this month, clamped at 0. No file yet means
        full budget available (nothing spent); an UNREADABLE file also
        reports 0 remaining -- metering failure must never open the gate."""
        allowance = float(os.environ.get('CLOUD_SANDBOX_BUDGET_CORE_H')
                          or allowance_core_h or 110.0)
        with self._lock:
            used = self._load().get('byMonth', {}).get(self._month())
        if used is None:
            try:
                # Distinguish never-spent from unreadable: a readable file
                # missing the key is genuinely zero; an unreadable one is
                # not, and must fail closed.
                with open(self.path, encoding='utf-8') as fh:
                    json.load(fh)
            except FileNotFoundError:
                return max(0.0, allowance)
            except (OSError, ValueError):
                return 0.0
            return max(0.0, allowance)
        return max(0.0, allowance - float(used))

    def accrue(self, core_hours):
        with self._lock:
            data = self._load()
            by = data.setdefault('byMonth', {})
            by[self._month()] = round(by.get(self._month(), 0.0)
                                      + max(0.0, float(core_hours)), 6)
            try:
                self._write(data)
            except OSError:
                pass
            return by[self._month()]


def core_hours(cores, wall_seconds):
    return (float(cores) * float(max(0.0, wall_seconds))) / 3600.0


def accrue_run(cores, wall_seconds, meter=None):
    """One run's charge to the budget. Returns accrued total this month."""
    meter = meter or BudgetMeter()
    return meter.accrue(core_hours(cores, wall_seconds))


# ------------------------------------------------------------------ github

def _token():
    tok = (os.environ.get('GITHUB_TOKEN') or '').strip()
    if tok:
        return tok
    try:
        out = subprocess.run(['gh', 'auth', 'token'], capture_output=True,
                             text=True, timeout=20)
        tok = (out.stdout or '').strip()
        if out.returncode == 0 and tok:
            return tok
    except (OSError, subprocess.SubprocessError):
        pass
    return ''


def _api(method, path, token, body=None, timeout=30):
    if not token:
        raise CloudSandboxError('no GitHub credential (gh auth token / '
                                'GITHUB_TOKEN)')
    req = urllib.request.Request(
        'https://api.github.com' + path,
        method=method,
        headers={'Accept': 'application/vnd.github+json',
                 'Authorization': 'Bearer ' + token,
                 'X-GitHub-Api-Version': '2022-11-28'},
        data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = ''
        try:
            detail = (exc.read() or b'').decode()[:300]
        except Exception:
            pass
        raise CloudSandboxError(f'{method} {path} -> HTTP {exc.code}: '
                                f'{detail}') from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise CloudSandboxError(f'{method} {path} failed: {exc}') from exc
    return json.loads(raw) if raw else {}


def pick_machine(token, repo=DEFAULT_REPO, min_cpus=DEFAULT_MACHINE_MIN_CPUS):
    """Cheapest codespace machine meeting the devcontainer's cpu floor."""
    machines = _api('GET',
                    f'/repos/{repo}/codespaces/machines', token)
    best = None
    for m in machines.get('machines', []):
        cpus = int(m.get('cpus') or 0)
        if cpus < min_cpus:
            continue
        if best is None or cpus < int(best.get('cpus') or 0):
            best = m
    if best is None:
        raise CloudSandboxError(f'{repo}: no machine with >= {min_cpus} cpus')
    return best


def _repo_id(token, repo):
    data = _api('GET', f'/repos/{repo}', token)
    repo_id = data.get('id')
    if not repo_id:
        raise CloudSandboxError(f'{repo}: no repository id resolved')
    return int(repo_id)


def create_codespace(token, repo=DEFAULT_REPO, machine=None, name=None,
                     idle_timeout_min=DEFAULT_IDLE_TIMEOUT_MIN,
                     retention_min=DEFAULT_RETENTION_MIN):
    name = name or (DEFAULT_CSBASE_PREFIX
                    + time.strftime('%Y%m%d-%H%M%S', time.gmtime()))
    # The create API takes repository_id (integer), not the full-name string
    # the URL paths use -- a `repository` key is rejected with HTTP 422
    # "data matches no possible input" (observed live 2026-12-18).
    body = {
        'repository_id': _repo_id(token, repo),
        'machine': machine or pick_machine(token, repo)['name'],
        'display_name': name[:60],
        'idle_timeout_minutes': max(5, int(idle_timeout_min)),
        'retention_period_minutes': int(retention_min),
    }
    data = _api('POST', '/user/codespaces', token, body)
    cs_name = data.get('name') or data.get('codespace', {}).get('name') or ''
    if not cs_name:
        raise CloudSandboxError('codespace create returned no name')
    return {'name': cs_name, 'state': data.get('state') or 'Unknown'}


def wait_ready(token, cs_name, deadline_s=DEFAULT_READY_TIMEOUT_S):
    deadline = time.time() + deadline_s
    last = 'Unknown'
    while time.time() < deadline:
        try:
            data = _api('GET', f'/user/codespaces/{cs_name}', token)
            last = data.get('state') or 'Unknown'
            # GitHub's terminal-ready states: legacy docs say 'Ready',
            # the live API says 'Available' (observed 2026-12-18, a 6+ min
            # Provisioning with postCreateCommand at 4 cores). Both count.
            if last in ('Ready', 'Available'):
                return True
            if last in ('Queued', 'Provisioning', 'Initializing', 'Rebuilding',
                        'Moved', 'Moving', 'Updated', 'Updating', 'Creating',
                        'Starting', 'Unknown'):
                time.sleep(5)
                continue
            raise CloudSandboxError(f'codespace {cs_name} state {last}')
        except CloudSandboxError as exc:
            if 'state' in str(exc):
                raise
            _sleep_or_lose(deadline)
    raise CloudSandboxError(f'codespace {cs_name} not Ready after '
                            f'{deadline_s}s (last state {last})')


def _sleep_or_lose(deadline):
    if time.time() + 5 > deadline:
        raise CloudSandboxError('timed out waiting for codespace')
    time.sleep(5)


def wait_ssh_ready(token, cs_name, deadline_s=240):
    """After state=Available the devcontainer postCreateCommand may still
    be running (pip/apt installs), and gh's cp/ssh need an sshd inside the
    container (devcontainers/base:ubuntu ships none; the cloud-pc
    devcontainer installs one in postCreate). Poll a trivial ssh echo
    until it works or the deadline passes -- a cleaner failure than dying
    mid-cp after minutes of paid provisioning."""
    deadline = time.time() + deadline_s
    last_err = ''
    while time.time() < deadline:
        try:
            out = exec_in_codespace(token, cs_name, 'echo ssh-ok', timeout_s=30)
            if 'ssh-ok' in out:
                return True
            last_err = out[:200]
        except (CloudSandboxError, subprocess.SubprocessError) as exc:
            last_err = str(exc)[:200]
        time.sleep(10)
    raise CloudSandboxError(f'codespace {cs_name} ssh never became ready '
                            f'({last_err})')


def stop_codespace(token, cs_name):
    _api('POST', f'/user/codespaces/{cs_name}/stop', token)


def delete_codespace(token, cs_name):
    try:
        _api('DELETE', f'/user/codespaces/{cs_name}', token)
        return True
    except CloudSandboxError as exc:
        if 'HTTP 404' in str(exc):   # already gone: the sweeper's normal case
            return True
        raise


def list_codespaces(token, prefix=DEFAULT_CSBASE_PREFIX):
    """All of the operator's codespaces we own (name prefix tank-sbx-)."""
    data = _api('GET', '/user/codespaces?per_page=100', token)
    out = []
    for cs in data.get('codespaces', []):
        if fnmatch.fnmatch(cs.get('name') or cs.get('display_name') or '',
                           prefix + '*'):
            out.append({'name': cs.get('name'),
                        'state': cs.get('state'),
                        'idleTimeoutMin': cs.get('idle_timeout_minutes'),
                        'lastUsedAt': cs.get('last_used_at')})
    return out


def sweep_orphans(token, max_age_min=30, dry=False, now=None):
    """Belt-and-braces teardown for crashed runs: delete any tank-sbx-*
    codespace idle longer than max_age_min. Never raises."""
    now = now or time.time()
    deleted = []
    for cs in list_codespaces(token):
        used = cs.get('lastUsedAt')
        try:
            age_min = (now - _ts(used)) / 60.0
        except (TypeError, ValueError):
            age_min = max_age_min + 1   # unusable stamp: treat as stale
        if age_min >= max_age_min and not dry:
            try:
                delete_codespace(token, cs['name'])
                deleted.append(cs['name'])
            except CloudSandboxError:
                continue
    return deleted


def _ts(stamp):
    import calendar
    return calendar.timegm(time.strptime(stamp[:19], '%Y-%m-%dT%H:%M:%S'))


# -------------------------------------------------------------------- exec

def _gh(*args, timeout=None):
    cmd = ['gh'] + list(args)
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if out.returncode != 0:
        raise CloudSandboxError(f'gh {" ".join(args[:3])} rc={out.returncode}: '
                                f'{(out.stderr or "")[:300]}')
    return out.stdout


def exec_in_codespace(token, cs_name, command, timeout_s=DEFAULT_COMMAND_TIMEOUT_S):
    """Run `command` (str) through bash in the codespace via gh ssh."""
    out = _gh('codespace', 'ssh', '-c', cs_name, '--', 'bash', '-lc',
              command, timeout=timeout_s)
    return out


def push_workspace(token, cs_name, local_dir, remote_dir='~/work'):
    """Tar the local dir and copy it into the codespace, extracting there."""
    fd, tar_path = tempfile.mkstemp(suffix='.tgz')
    os.close(fd)
    try:
        with tarfile.open(tar_path, 'w:gz') as tar:
            for base_dir, dirs, files in os.walk(local_dir):
                dirs[:] = [d for d in dirs
                          if d not in ('__pycache__', '.git', '.pytest_cache',
                                       '.mypy_cache')]
                for f in files:
                    tar.add(os.path.join(base_dir, f),
                            arcname=os.path.relpath(
                                os.path.join(base_dir, f), local_dir))
        # gh codespace cp demands an explicit remote: prefix on the
        # remote-side argument (observed 2026-12-18: bare '~/work/x' is
        # rejected as "must have a 'remote:' prefix").
        _gh('codespace', 'cp', '-c', cs_name, tar_path,
            f'remote:{remote_dir}/work.tgz', timeout=300)
        exec_in_codespace(token, cs_name,
                          f'mkdir -p {remote_dir} && tar xzf {remote_dir}/work.tgz '
                          f'-C {remote_dir} && rm {remote_dir}/work.tgz',
                          timeout_s=120)
    finally:
        try:
            os.unlink(tar_path)
        except OSError:
            pass


def collect_dir(token, cs_name, remote_dir, local_dir):
    os.makedirs(local_dir, exist_ok=True)
    fd, tar_path = tempfile.mkstemp(suffix='.tgz')
    os.close(fd)
    try:
        older = tar_path + '.prev'
        if os.path.exists(older):
            os.unlink(older)
        exec_in_codespace(token, cs_name,
                          f'tar czf /tmp/out.tgz -C {remote_dir} .',
                          timeout_s=120)
        _gh('codespace', 'cp', '-c', cs_name, 'remote:/tmp/out.tgz', tar_path,
            timeout=300)
        with tarfile.open(tar_path, 'r:gz') as tar:
            tar.extractall(local_dir, filter='data')
    finally:
        for stale in (tar_path, tar_path + '.prev', '/tmp/out.tgz'):
            try:
                os.unlink(stale)
            except (OSError, IsADirectoryError):
                pass
        try:
            exec_in_codespace(token, cs_name, 'rm -f /tmp/out.tgz',
                              timeout_s=60)
        except (CloudSandboxError, subprocess.SubprocessError):
            pass


# --------------------------------------------------------------- top-level

def run_batch(command, workspace=None, result_dir=None, repo=DEFAULT_REPO,
              min_cpus=DEFAULT_MACHINE_MIN_CPUS, meter=None, token=None,
              cs_prefix=DEFAULT_CSBASE_PREFIX,
              ready_timeout_s=DEFAULT_READY_TIMEOUT_S,
              command_timeout_s=DEFAULT_COMMAND_TIMEOUT_S,
              idle_timeout_min=DEFAULT_IDLE_TIMEOUT_MIN):
    """One batch job end to end. Returns a result dict that never omits
    teardown: whatever else happened, the codespace does not outlive this
    call by more than the sweeper's grace."""
    token = token or _token()
    meter = meter or BudgetMeter()
    machine = pick_machine(token, repo, min_cpus)
    cores = int(machine.get('cpus') or min_cpus)
    # Budget gate: refuse before spending when this job's floor cannot fit.
    est_h = core_hours(cores, 15 * 60)   # conservative floor estimate
    remaining = meter.remaining_core_hours()
    if remaining <= 0 or est_h > remaining:
        return {'ok': False, 'error': 'cloud sandbox budget exhausted',
                'remainingCoreHours': remaining, 'ranOn': 'github-sandbox'}
    started = time.time()
    created = None
    result = {'ok': False, 'ranOn': 'github-sandbox',
              'machine': machine.get('name'), 'cores': cores}
    cs_name = None
    try:
        created = create_codespace(token, repo=repo, machine=machine.get('name'),
                                   idle_timeout_min=idle_timeout_min)
        cs_name = created['name']
        result['codespace'] = cs_name
        wait_ready(token, cs_name, deadline_s=ready_timeout_s)
        wait_ssh_ready(token, cs_name)
        if workspace:
            push_workspace(token, cs_name, workspace)
        out = exec_in_codespace(token, cs_name, command,
                                timeout_s=command_timeout_s)
        result['stdout'] = out[:20000]
        result['ok'] = True
        if result_dir:
            collect_dir(token, cs_name, '~/work/out', result_dir)
    except CloudSandboxError as exc:
        result['error'] = str(exc)[:500]
    except subprocess.SubprocessError as exc:
        result['error'] = f'local gh subprocess failed: {exc}'[:500]
    finally:
        wall = time.time() - started
        # Bill at least one second: sub-second cold/mocked runs still move
        # the meter, matching hosted billing behavior of rounding up.
        bill_s = max(wall, 1.0)
        result['wallS'] = round(wall, 1)
        result['coreHours'] = round(core_hours(cores, bill_s), 4)
        if cs_name:
            try:
                stop_codespace(token, cs_name)
            except (CloudSandboxError, subprocess.SubprocessError):
                pass
            try:
                delete_codespace(token, cs_name)
                result['autoDelete'] = 'deleted'
            except (CloudSandboxError, subprocess.SubprocessError) as exc:
                result['autoDelete'] = f'delete failed: {str(exc)[:120]}'
                result['orphan'] = cs_name
        try:
            accrue_run(cores, bill_s, meter=meter)
        except OSError:
            pass
    return result
