"""Pytest-wide isolation of the live think_tank.db.

Several tests exercise sim/content/serve paths that call serve.log_action()
(or other _db() writers) without patching serve.DB_PATH themselves. Before
this conftest existed, those writes went straight into the LIVE
think_tank.db (action_log pollution: fixture titles like "Fix the weather
report", "news.com/a" digests, week-0 spikes).

This file runs before any test module is imported. It copies the real DB
into a per-session temp file via the sqlite backup API (safe under WAL,
works while the live server is running) and points THINK_TANK_DB at the
copy. serve.py reads THINK_TANK_DB at import time for DB_PATH, so every
unpatched test writes to the copy; tests that already patch serve.DB_PATH
keep their own isolation and are unaffected.
"""
import atexit
import os
import shutil
import sqlite3
import sys
import tempfile
import time

import pytest

_WORLD = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _WORLD not in sys.path:
    sys.path.insert(0, _WORLD)

_REPO = os.path.dirname(_WORLD)
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)
_LIVE_DB = os.path.join(_REPO, 'think_tank.db')

_TMP_PREFIX = 'tt-test-db-'
# Legacy copies carry no PID and a crashed run can leave one behind. Only
# reclaim those once they are old enough that no live session can own them.
_LEGACY_STALE_AFTER_S = 3600


def _pid_alive(pid):
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _sweep_stale_test_dbs(base):
    """Delete DB copies left by crashed or killed pytest runs.

    Every session copies the live DB (100+ MB) into its own temp directory.
    Without this sweep a SIGKILL, a crashed worker, or a timeout leaves that
    copy behind forever. Current sessions name their directory with their PID
    so a copy is only reclaimed once its owner is gone.
    """
    try:
        entries = os.listdir(base)
    except OSError:
        return
    for name in entries:
        if not name.startswith(_TMP_PREFIX):
            continue
        path = os.path.join(base, name)
        if not os.path.isdir(path) or os.path.islink(path):
            continue
        head = name[len(_TMP_PREFIX):].split('-', 1)[0]
        pid = int(head) if head.isdigit() else 0
        if pid:
            if _pid_alive(pid):
                continue
        else:
            try:
                limit = _LEGACY_STALE_AFTER_S
                if time.time() - os.path.getmtime(path) < limit:
                    continue
            except OSError:
                continue
        shutil.rmtree(path, ignore_errors=True)


def _remove_tmpdir(path):
    shutil.rmtree(path, ignore_errors=True)


_sweep_stale_test_dbs(tempfile.gettempdir())
_tmpdir = tempfile.mkdtemp(prefix=f'{_TMP_PREFIX}{os.getpid()}-')
atexit.register(_remove_tmpdir, _tmpdir)
_TEST_DB = os.path.join(_tmpdir, 'think_tank.db')
os.environ['THINK_TANK_DB'] = _TEST_DB
# Belt and suspenders for the Postgres DSN: db_backend._dsn() reads the repo
# .env when THINK_TANK_DB_URL is unset, and a production DSN would send every
# unpatched test read/write into the live world (this actually happened on
# 2026-11-01: the .env DSN redirected a test run's fixture saves into the
# production Postgres and clobbered the live row tables). THINK_TANK_FORCE_SQLITE
# makes _dsn() return '' unconditionally for this process.
os.environ['THINK_TANK_FORCE_SQLITE'] = '1'
os.environ.pop('THINK_TANK_DB_URL', None)
if os.path.exists(_LIVE_DB):
    _src = sqlite3.connect(_LIVE_DB)
    _dst = sqlite3.connect(_TEST_DB)
    try:
        _src.backup(_dst)
    finally:
        _dst.close()
        _src.close()
else:
    # No live DB (fresh checkout / CI): start from an empty file instead of
    # relying on every test module initializing its own DB.
    open(_TEST_DB, 'ab').close()
# The repo-root think_tank.db may be a LEGACY component DB that predates the
# world schema entirely (2026-11-17: it held only mc_* tables -- the mc
# bridge's own store -- so the copied test DB had no kv_state/action_log/
# decision_tape at all, and every unpatched test that touched world state
# died with "no such table"). init_db() is all CREATE TABLE IF NOT EXISTS,
# so running it over the copy is idempotent and completes whichever parts of
# the schema the source was missing.
import serve  # THINK_TANK_DB is set above; serve reads it at import
serve.init_db()


@pytest.fixture(autouse=True)
def _ensure_test_db_schema():
    """Tests that point serve.DB_PATH at a not-yet-existing file get the full
    schema built for them. Without this, a suite run on a machine (or CI
    runner) with no live think_tank.db fails every such test with
    "no such table" -- locally the live-DB copy masked the gap."""
    import serve
    try:
        db_path = str(serve.DB_PATH)
    except Exception:
        db_path = None
    if not (db_path and os.path.isdir(os.path.dirname(db_path))):
        yield
        return

    def _needs_schema():
        # A missing or 0-byte file has no schema. An existing file still
        # counts when the CORE tables are absent: on CI (no live think_tank.db)
        # every unpatched test shares one conftest-built file, and a mid-suite
        # loss of that schema (a rolled-back init_db under a transient writer)
        # otherwise fails every later shared-db test with "no such table" --
        # the 2026-12-12 probe run cascaded exactly that way after one locked
        # pragma (action_log for teleport, sessions for the mail API).
        if not os.path.exists(db_path) or os.path.getsize(db_path) == 0:
            return True
        try:
            with sqlite3.connect(db_path) as _probe:
                row = _probe.execute(
                    "SELECT count(*) FROM sqlite_master "
                    "WHERE type='table' AND name IN ('action_log','kv_state')"
                ).fetchone()
            return not row or row[0] < 2
        except Exception:
            return False

    # Bounded retries instead of a silent swallow: init_db under a transient
    # writer can lose its whole transaction (the _db() contextmanager rolls
    # back on error), and the old `except Exception: pass` left the file
    # tableless for every test that followed.
    if not _needs_schema():
        yield
        return
    for _attempt in range(3):
        try:
            serve.init_db()
            if not _needs_schema():
                break
        except Exception:
            pass
        time.sleep(0.05 * (_attempt + 1))
    yield


@pytest.fixture(autouse=True)
def _pin_sim_tick_cadence():
    """Pin the tick cadence for every test.

    Tests advance scenario wall-time by sim.SIM_TICK_S per tick (governance
    ceremonies, onboarding, lifecycles), so their cooldown/ceremony windows
    are calibrated to the 1.0s design cadence. Production cadence is an
    operational knob (the 2026-10-29 1.0 -> 5.0 event-loop stopgap), not a
    behavioral contract -- pin it so cadence changes never stretch or
    compress test scenarios."""
    import sim
    saved = sim.SIM_TICK_S
    sim.SIM_TICK_S = 1.0
    try:
        yield
    finally:
        sim.SIM_TICK_S = saved


@pytest.fixture(autouse=True)
def _reset_credit_pause():
    """Keep one test's simulated OpenRouter credit exhaustion from leaking.

    The pause is process-global, while the live account balance can dip below
    the watchdog floor during a test run. Without this reset, every later chat
    test sees a 503 caused by a background probe, not by the code under test.
    """
    def reset():
        try:
            import serve
        except Exception:
            return
        serve._CREDITS_PAUSE.update(active=False, since=0.0)
        serve._CREDITS_WATCHDOG_STATE.update(low=False)

    reset()
    yield
    reset()


@pytest.fixture(autouse=True)
def _reset_breakers():
    """Keep one test's armed circuit breakers from leaking into the next.

    The model-circuit and api-key-health dicts are process-global (like the
    credit pause above). A single test that exercises a REAL 401 path -- e.g.
    a decision test whose fallback transport is left unstubbed -- records
    auth failures that block OpenRouter for every later test in the run
    (2026-11-12: the judge-calibration/ask-telegram cross-file poisoning).
    """
    def reset():
        try:
            import serve
        except Exception:
            return
        serve._api_key_health.clear()
        serve._model_circuit_state.clear()

    reset()
    yield
    reset()


@pytest.fixture(autouse=True)
def _provider_catalogs_offline():
    """Keep the multi-provider catalog sync network-free in tests.

    refresh_model_tiers() fetches EVERY provider in PROVIDER_CATALOGS at
    call time. The OpenRouter fetcher is mocked per-test where it matters,
    but any provider whose key sits in the operator's real .env (STRAITLY_
    API_KEY locally) would otherwise make a real HTTP call from any test
    that runs a refresh -- the same background-traffic poisoning that the
    breaker reset above exists to stop. Trim the registry to the OpenRouter
    fetcher by default (that transport stays mocked per-test); tests that
    need provider data re-patch PROVIDER_CATALOGS themselves, and the
    fetchers themselves stay unstubbed so their guards are testable."""
    import serve
    saved = serve.PROVIDER_CATALOGS
    serve.PROVIDER_CATALOGS = {
        name: fetch for name, fetch in saved.items() if name == 'openrouter'}
    # The balance-aware pick layer reads live prepaid balances (openrouter /
    # straitly credit endpoints) at refresh and watch time; stub that read
    # to None (fail-open: an unreadable balance never blocks) so no test
    # session dials a balance endpoint. Per-test mocks that need a real
    # number patch the same name and win.
    saved_remaining = serve._provider_remaining_usd
    serve._provider_remaining_usd = lambda name: None
    try:
        yield
    finally:
        serve.PROVIDER_CATALOGS = saved
        serve._provider_remaining_usd = saved_remaining


@pytest.fixture(autouse=True)
def _clear_unpriced_receipts():
    """Keep a mocked no-cost task call from blocking an unrelated later test."""
    yield
    try:
        import serve
        with serve._db() as conn:
            conn.execute("DELETE FROM usage_receipts WHERE status = 'unpriced'")
    except Exception:
        pass


def pytest_sessionfinish(session, exitstatus):
    """Remove this run's DB copy the moment pytest finishes."""
    _remove_tmpdir(_tmpdir)


# The DB copy above only covers sqlite. The service also writes the Library,
# escalations.json, agent profile trees, sandboxes, and several ledgers. Tests
# that exercise those paths without patching them must not touch the operator's
# real files, so point every writable root at a session-local copy.
_LIVE_ROOT = _REPO
_TEST_ROOT = os.path.join(_tmpdir, 'root')


def _seed_test_root(root):
    os.makedirs(root, exist_ok=True)
    # Keep read fixtures (reports, skills, project files) but never their live
    # absolute paths: the copy is writable and disposable.
    live_library = os.path.join(_LIVE_ROOT, 'library')
    if os.path.isdir(live_library):
        shutil.copytree(live_library, os.path.join(root, 'library'),
                        dirs_exist_ok=True)
    # Agent profiles are mostly small JSON/Markdown; skip the large avatar and
    # prototype media trees. Tests that need those patch their own temp root.
    live_agents = os.path.join(_LIVE_ROOT, 'agents')
    if os.path.isdir(live_agents):
        shutil.copytree(
            live_agents, os.path.join(root, 'agents'), dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(
                'avatars', 'prototypes', '*.png', '*.jpg', '*.jpeg', '*.webp',
                '*.gif', '*.mp4', '*.mov', '*.mp3', '*.wav'))
    # The live-read supervisor test intentionally reads source from the
    # project root. Copy the source tree (not tests or git metadata) so that
    # read still works without exposing the live tree to writes.
    live_world = os.path.join(_LIVE_ROOT, 'world')
    if os.path.isdir(live_world):
        shutil.copytree(
            live_world, os.path.join(root, 'world'), dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(
                '.git', 'tests', '__pycache__', '*.pyc',
                '.selfedit_staging', '.selfedit_failed',
                # Live Chromium state (Singleton* lock files vanish under a
                # running server's browser, failing the copy outright), and
                # the same class of ephemeral runtime artifacts.
                '.browser-profiles', '.browser-sessions', 'think-tank-db-backups'))
    for name in ('escalations.json', 'webhooks.jsonl', 'failures.json',
                 'rule_proposals.json', 'successes.json',
                 'success_proposals.json', 'browse_trail.json',
                 'library_usage.json', 'object_stores.json'):
        src = os.path.join(_LIVE_ROOT, name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(root, name))
    for name in ('sandboxes', 'think-tank-db-backups', '.http_cache',
                 '.secret_keys'):
        os.makedirs(os.path.join(root, name), exist_ok=True)


@pytest.fixture(scope='session', autouse=True)
def _isolate_live_tree():
    """Point every writable service path at the session temp root."""
    _seed_test_root(_TEST_ROOT)
    import serve
    import core.object_store as object_store

    paths = {
        'THINK_TANK_DIR': _TEST_ROOT,
        'SANDBOXES_DIR': os.path.join(_TEST_ROOT, 'sandboxes'),
        'ESCALATIONS_PATH': os.path.join(_TEST_ROOT, 'escalations.json'),
        'WEBHOOKS_PATH': os.path.join(_TEST_ROOT, 'webhooks.jsonl'),
        'FAILURES_PATH': os.path.join(_TEST_ROOT, 'failures.json'),
        'RULE_PROPOSALS_PATH': os.path.join(_TEST_ROOT, 'rule_proposals.json'),
        'SUCCESSES_PATH': os.path.join(_TEST_ROOT, 'successes.json'),
        'SUCCESS_PROPOSALS_PATH': os.path.join(_TEST_ROOT, 'success_proposals.json'),
        'LIBRARY_DIR': os.path.join(_TEST_ROOT, 'library'),
        'LIBRARY_ARCHIVE_DIR': os.path.join(_TEST_ROOT, 'library', 'archive'),
        'PASSPORT_PATH': os.path.join(_TEST_ROOT, 'library', '.passport.json'),
        'AGENTS_DIR': os.path.join(_TEST_ROOT, 'agents'),
        'DB_BACKUP_DIR': os.path.join(_TEST_ROOT, 'think-tank-db-backups'),
        'BROWSE_TRAIL_PATH': os.path.join(_TEST_ROOT, 'browse_trail.json'),
        'LIBRARY_USAGE_PATH': os.path.join(_TEST_ROOT, 'library_usage.json'),
        'HTTP_CACHE_DIR': os.path.join(_TEST_ROOT, '.http_cache'),
        '_FERNET_EDEK_DIR': os.path.join(_TEST_ROOT, '.secret_keys'),
    }
    saved = {name: getattr(serve, name, None) for name in paths}
    for name, value in paths.items():
        setattr(serve, name, value)
    old_agents = object_store.AGENTS_DIR
    old_registry = object_store.REGISTRY_PATH
    object_store.AGENTS_DIR = os.path.join(_TEST_ROOT, 'agents')
    object_store.REGISTRY_PATH = os.path.join(_TEST_ROOT, 'object_stores.json')
    try:
        yield
    finally:
        for name, value in saved.items():
            setattr(serve, name, value)
        object_store.AGENTS_DIR = old_agents
        object_store.REGISTRY_PATH = old_registry


@pytest.fixture(autouse=True)
def _deterministic_grader():
    """The deliverable grader runs on a daemon thread in production; tests
    drive the same two-phase contract synchronously via
    sim._grade_pending_sync (the grader's own test seam), so the daemon must
    never race a test's queue: a job popped-but-not-yet-posted between a
    test's completion call and its sync drain would make the drain merge
    nothing, and the daemon would fetch state from a foreign DB mid-test."""
    import sim
    sim._GRADING_WORKER_DISABLED = True
    sim._grading_worker_stop.set()
    sim._grading_worker_started = False
    sim._pending_grades.clear()
    sim._grade_results.clear()
    yield
    sim._grading_worker_stop.set()
    sim._pending_grades.clear()
    sim._grade_results.clear()
