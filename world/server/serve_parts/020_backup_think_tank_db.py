

def _backup_think_tank_db():
    # sqlite3.Connection.backup() produces a consistent-on-disk snapshot even
    # under WAL (-wal/-shm live beside the main file), which a naive file copy
    # would NOT be. Written to a timestamped file so corruption has a history
    # to fall back to, then pruned to DB_BACKUP_KEEP newest. Callable from an
    # asyncio task (via asyncio.to_thread -- backup() is synchronous IO) and
    # from the synchronous post-run shutdown hook.
    if not os.path.isdir(DB_BACKUP_DIR):
        os.makedirs(DB_BACKUP_DIR, exist_ok=True)
        try:
            # snapshots inherit the DB's sensitivity
            os.chmod(DB_BACKUP_DIR, 0o700)
        except OSError:
            pass
    stamp = time.strftime('%Y%m%d-%H%M%S') + f'-{int(time.time() * 1000000) % 1000000:06d}'
    dest = os.path.join(DB_BACKUP_DIR, f'think_tank.db-{stamp}.bak')
    try:
        if os.environ.get('THINK_TANK_DB_URL') or _is_postgres():
            # Postgres backend (2026-11-01): the .db file is no longer the
            # live store; pg_dump produces the consistent snapshot instead.
            # Custom format (-Fc) keeps the file compact and restorable with
            # pg_restore; the .bak name is kept so the prune logic below is
            # unchanged.#
            # 2026-11-25: the DSN check used to read os.environ directly,
            # but the DSN moved into the repo .env (db_backend._dsn() reads
            # it there). The env-only check silently demoted every backup to
            # the sqlite snapshot path against a DB that was no longer the
            # live store (backups stopped Nov 22). Use the shared _dsn()
            # helper so the backup sees the same DSN resolution as every
            # other _db() caller.
            import subprocess
            dsn = os.environ.get('THINK_TANK_DB_URL') or _pg_dsn()
            if not dsn:
                raise RuntimeError('postgres backend active but DSN unresolved')
            # pg_dump must match the SERVER major version or it aborts
            # ("server version mismatch"). The distro client is 16 while
            # Aiven runs Postgres 18; scripts/pg_backup_weekly.sh solves
            # this with PG_DUMP_BIN -> a Dockerized 18 wrapper
            # (~/bin/pg_dump18). The in-process backup used to hardcode
            # 'pg_dump' and fail every hour on that mismatch -- same rule
            # here: PG_DUMP_BIN first, falling back to the distro binary.
            # The dump streams to stdout instead of -f: the Docker wrapper
            # runs `docker run --rm -i postgres:18 pg_dump "$@"`, and a -f
            # path would name a file inside the ephemeral container, not
            # this host filesystem. The dump lands in a .tmp sibling and is
            # renamed on success, so a failed dump never leaves an empty
            # .bak for the prune logic to keep.
            pg_dump_bin = (os.environ.get('PG_DUMP_BIN') or 'pg_dump')
            tmp_dest = dest + '.tmp'
            try:
                with open(tmp_dest, 'wb') as dump_fh:
                    proc = subprocess.run(
                        [pg_dump_bin, '--dbname=' + dsn, '-Fc'],
                        stdout=dump_fh, stderr=subprocess.PIPE, timeout=300)
                if proc.returncode != 0:
                    raise RuntimeError(
                        'pg_dump failed: '
                        f'{proc.stderr.decode(errors="replace")[:200]}')
                os.replace(tmp_dest, dest)
            finally:
                if os.path.exists(tmp_dest):
                    try:
                        os.unlink(tmp_dest)
                    except OSError:
                        pass
        else:
            src = sqlite3.connect(DB_PATH)
            try:
                dst = sqlite3.connect(dest)
                try:
                    with dst:
                        src.backup(dst)
                finally:
                    dst.close()
            finally:
                src.close()
    except Exception as e:
        print(f'[backup] snapshot failed: {e}', flush=True)
        return
    _harden_db_perms(dest)
    # Prune to the newest DB_BACKUP_KEEP by MTIME. The filenames are not
    # sortable as a proxy for age (think_tank.db-* vs the legacy village.db-*
    # the rename left behind: 't' < 'v' alphabetically, which used to keep the
    # orphaned old files and delete the fresh checkpoints). Sort on the real
    # file mtime so the newest survive and the oldest go.
    try:
        files = sorted(
            (f for f in os.listdir(DB_BACKUP_DIR) if f.endswith('.bak')),
            key=lambda f: os.path.getmtime(os.path.join(DB_BACKUP_DIR, f)),
        )
    except OSError:
        files = []
    for old in files[:-DB_BACKUP_KEEP]:
        try:
            os.remove(os.path.join(DB_BACKUP_DIR, old))
        except OSError:
            pass
    print(f'[backup] checkpoint -> {dest} ({len(files)} kept, newest {DB_BACKUP_KEEP})', flush=True)


async def _backup_loop():
    while True:
        await asyncio.sleep(DB_BACKUP_INTERVAL_S)
        await asyncio.to_thread(_backup_think_tank_db)


ARCHIVE_RETENTION_DAYS_DEFAULT = 30
# Terminal-but-not-done: 'done' rows are deliverable history the tank reads
# back; the churn problem was cancelled/quarantined cards accumulating.
_ARCHIVE_PRUNE_TERMINAL_STATUSES = frozenset({
    'cancelled', 'failed', 'quarantined', 'deferred_conflict', 'rolled_back',
})
# Same guard list the operator-approved churn deletions ran (2026-11-27):
# a card still referenced by a live task or a kept row survives, so no
# surviving card's ref dangles.
_ARCHIVE_PRUNE_REF_FIELDS = (
    'reviewOf', 'rootStoryId', 'investigationOf', 'recoveryOf',
    'dependsOn', 'adversarialTaskId', 'parentTaskId', 'storyId',
    'blockerTaskId',
)


def _collect_ref_values(task, into):
    for field in _ARCHIVE_PRUNE_REF_FIELDS:
        value = task.get(field)
        if isinstance(value, str) and value:
            into.add(value)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, str) and item:
                    into.add(item)


def _prune_terminal_archive_cards(conn, cap=None):
    """Delete terminal, non-done task_archive rows older than
    ARCHIVE_RETENTION_DAYS (default 30, 0 disables). Age is the CARD's own
    createdAt inside the blob -- task_archive.updated_at is the reconcile
    upsert stamp and refreshes on every save, so it must never be the age
    signal (the 2026-11-27 operator deletion round keyed 'fresh' on it and
    wrongly kept 7,845 storm cards). Every victim must be unreferenced by
    a live task and by every kept row. Returns the deleted count."""
    try:
        days = float(_load_env().get(
            'ARCHIVE_RETENTION_DAYS', ARCHIVE_RETENTION_DAYS_DEFAULT)
            or ARCHIVE_RETENTION_DAYS_DEFAULT)
    except Exception:
        days = ARCHIVE_RETENTION_DAYS_DEFAULT
    if days <= 0:
        return 0
    cutoff_ms = (time.time() - days * 86400) * 1000
    protected = set()
    try:
        live_state = get_state_from_db(archive_merge='none') or {}
        for task in (live_state.get('tasks') or {}).values():
            if isinstance(task, dict):
                _collect_ref_values(task, protected)
    except Exception:
        pass  # guard data unavailable: kept-row refs still guard below
    try:
        rows = conn.execute('SELECT id, blob FROM task_archive').fetchall()
    except Exception:
        return 0
    victims = []
    kept_refs = set()
    for row_id, blob in rows:
        try:
            task = json.loads(blob) if isinstance(blob, str) else (blob or {})
        except Exception:
            continue
        if not isinstance(task, dict):
            continue
        tid = task.get('id') or row_id
        status = task.get('status')
        try:
            created = float(task.get('createdAt')
                            or task.get('created_ms') or 0)
        except (TypeError, ValueError):
            created = 0.0
        if (status in _ARCHIVE_PRUNE_TERMINAL_STATUSES
                and created > 0 and created < cutoff_ms
                and tid not in protected):
            # A victim's own refs also land in kept_refs: if it points at
            # another old card, that target survives this run and goes the
            # next one, so no surviving row's ref dangles mid-run.
            _collect_ref_values(task, kept_refs)
            victims.append(tid)
        else:
            _collect_ref_values(task, kept_refs)
    victims = [tid for tid in victims if tid not in kept_refs]
    if cap is None:
        cap = LOG_PRUNE_MAX_ROWS
    victims = victims[:max(0, int(cap))]
    deleted = 0
    chunk = 500
    for start in range(0, len(victims), chunk):
        part = victims[start:start + chunk]
        placeholders = ','.join('?' * len(part))
        cur = conn.execute(
            'DELETE FROM task_archive WHERE id IN (%s)' % placeholders, part)
        deleted += cur.rowcount or 0
    return deleted


def _prune_logs():
    """Rolling retention prune for the two heavy append-only tables
    (decision_tape, action_log). Deletes rows older than the
    retention window (default 7 days; override LOG_RETENTION_DAYS in .env),
    capped per run so a large pre-existing backlog is drained over a few runs
    instead of one giant delete. Also prunes RESOLVED escalations from
    escalations.json once they pass the same window -- their approve/deny
    decision is already recorded in action_log, so the file only needs to keep
    them while they're still fresh. Best-effort: a prune failure must never
    take down the server. Runs on its own cadence via _log_prune_loop."""
    try:
        days = float(_load_env().get('LOG_RETENTION_DAYS', LOG_RETENTION_DAYS_DEFAULT) or LOG_RETENTION_DAYS_DEFAULT)
    except Exception:
        days = LOG_RETENTION_DAYS_DEFAULT
    cutoff = time.time() - max(0.0, days) * 86400
    deleted = 0
    archive_pruned = 0
    try:
        with _db() as conn:
            # action_log keeps the noisy per-agent feed; pruned as before.
            cur = conn.execute(
                'DELETE FROM action_log WHERE id IN '
                '(SELECT id FROM action_log WHERE ts < ? LIMIT ?)',
                (cutoff, LOG_PRUNE_MAX_ROWS),
            )
            deleted += cur.rowcount
            # decision_tape is ARCHIVED, never just deleted: distil each old row
            # into decision_archive (the expensive prompt/raw columns are
            # dropped; the distilled decision is the institutional memory that
            # must survive) and then remove it from the tape. Same LIMIT
            # subquery cap as action_log so a large backlog is drained over
            # several runs, and the archive copy is bounded to the same batch.
            cur = conn.execute(
                'INSERT INTO decision_archive (ts, kind, model, choice, confidence, cost, ok, trace_id, tape_hash) '
                'SELECT ts, kind, model, choice, confidence, cost, ok, trace_id, hash '
                'FROM decision_tape WHERE ts < ? LIMIT ?',
                (cutoff, LOG_PRUNE_MAX_ROWS),
            )
            conn.execute(
                'DELETE FROM decision_tape WHERE id IN '
                '(SELECT id FROM decision_tape WHERE ts < ? LIMIT ?)',
                (cutoff, LOG_PRUNE_MAX_ROWS),
            )
            deleted += cur.rowcount
            # 2026-11-27: terminal churn cards (cancelled/quarantined/...) used
            # to pile up in task_archive forever -- 10k+ from the Nov 5-22
            # churn wave needed an operator-supervised deletion. Rolling
            # retention keeps them bounded without supervision. Same conn/txn
            # as the other prunes; a failure here must not take the run down.
            try:
                archive_pruned = _prune_terminal_archive_cards(conn)
            except Exception as e:
                print(f'[prune] archive prune failed: {e}', flush=True)
    except Exception as e:
        print(f'[prune] failed: {e}', flush=True)
        return 0
    pruned_escalations = 0
    try:
        escalations = _load_escalations()
        stale = [esc_id for esc_id, esc in escalations.items()
                 if esc.get('status') != 'pending'
                 and (esc.get('resolvedAt') or esc.get('ts') or 0) < cutoff]
        if stale:
            for esc_id in stale:
                del escalations[esc_id]
            _save_escalations(escalations, replace_missing=True)
            pruned_escalations = len(stale)
    except Exception as e:
        print(f'[prune] escalation prune failed: {e}', flush=True)
    try:
        memory_pruned = cleanup_expired_sessions()
    except Exception as e:
        memory_pruned = 0
        print(f'[prune] memory cleanup failed: {e}', flush=True)
    if deleted or pruned_escalations or memory_pruned or archive_pruned:
        print(f'[prune] removed {deleted} rows older than {days}d from decision_tape/action_log '
              f'and {archive_pruned} terminal archive cards '
              f'and {pruned_escalations} resolved escalations '
              f'and {memory_pruned} expired conversation-memory sessions', flush=True)
    return deleted


async def _log_prune_loop():
    global _LAST_LOG_PRUNE
    while True:
        await asyncio.sleep(LOG_PRUNE_INTERVAL_S)
        await asyncio.to_thread(_prune_logs)
        _LAST_LOG_PRUNE = time.time()


# Disk hygiene (2026-11-05 emergency): task stage sandboxes and agent
# prototypes mirrors grew without bound -- every sandbox carries a git repo
# that only ever accumulated (2.2 GB of loose objects per sandbox; the
# prototypes mirror even copied the whole .git into agents/<id>/). The disk
# hit 403 MiB free and deliverable writes started failing with ENOSPC. The
# sweeper below runs on the log-prune cadence and enforces three rules:
#   1. A stage sandbox whose task is terminal or no longer known (pruned from
#      the archive) is scratch space: delete it after a grace window.
#   2. A live sandbox's git gets gc'd -- history survives, loose objects go.
#   3. Agent prototypes mirrors must never contain .git (sync_prototypes
#      now ignores it; this also strips any legacy copy).
_SANDBOX_GRACE_S = 6 * 3600
_SANDBOX_GC_PER_RUN = 6
_SANDBOX_MIN_FREE_GIB = 20.0
# Hard count ceiling for stage sandboxes. Liveness and grace windows bound
# STALE work; this bounds the LIVE tail too, so the directory can never grow
# unbounded again no matter how the tank is driven (2026-11-07: 3.8k entries,
# 61 GiB, was the second ENOSPC scare). Anything above the cap is reaped
# oldest-first the same way the grace window reaps, so a burst of fresh
# provisioning evicts the oldest idle workspace instead of filling the disk.
_SANDBOX_MAX_DIRS = 32


def _sandbox_task_status(workspace):
    """Terminal/absent status for a stage workspace's task id, or None when
    the task is live. Absent-from-everything counts as terminal: the task
    predates the archive's own retention."""
    if not workspace:
        return 'absent'
    try:
        state = get_state_from_db(archive_merge='none') or {}
        if workspace in (state.get('tasks') or {}):
            return None
    except Exception:
        return None  # can't judge -> never delete
    try:
        with _db() as conn:
            row = conn.execute('SELECT 1 FROM task_archive WHERE id = ?',
                               (workspace,)).fetchone()
        return 'terminal' if row else 'absent'
    except Exception:
        return None


def _prune_sandboxes():
    import shutil as _shutil
    sandboxes_dir = os.path.join(THINK_TANK_DIR, 'sandboxes')
    try:
        names = os.listdir(sandboxes_dir)
    except OSError:
        return
    now = time.time()
    reaped, gced = 0, 0
    stages = []
    story_paths = []
    previous_paths = []
    for name in names:
        path = os.path.join(sandboxes_dir, name)
        if not os.path.isdir(path):
            continue
        if name in ('workroom-shared',) or name.startswith(('hf-', 'direct-',
                                                            'headful', 'fb-',
                                                            'project-',
                                                            'vpn-')):
            continue
        if name.startswith('stage-'):
            stages.append((name, path))
            continue
        # Story/spike workspaces carry the same per-task git-repo cost as
        # stage dirs (2026-11-08: 1,063 story/spike dirs, ~13 GB) and the
        # original sweep never saw them, so every task's workspace outlived
        # its task forever. Same rule: a workspace whose task is terminal or
        # unknown is scratch once the grace window passes.
        task_id = None
        for prefix in ('story-', 'spike-'):
            if name.startswith(prefix):
                task_id = name[len(prefix):]
                break
        if task_id:
            story_paths.append((name, path, task_id))
            continue
        if name.startswith('previous-'):
            # Restart-debris snapshots of the shared workspace: superseded
            # the moment the server restarts, so plain mtime age reaps them.
            previous_paths.append(path)
            continue
    for name, path in stages:
        if name not in _SANDBOX_LIVE_IDS:
            # Not referenced by anything right now. Reap after the grace
            # window (mtime is the last real activity on the workspace).
            try:
                if now - os.path.getmtime(path) > _SANDBOX_GRACE_S:
                    _shutil.rmtree(path, ignore_errors=True)
                    reaped += 1
                    continue
            except OSError:
                pass
        # Live sandbox: keep the git history but collapse the loose objects.
        if gced < _SANDBOX_GC_PER_RUN:
            git_dir = os.path.join(path, '.git')
            if os.path.isdir(git_dir):
                try:
                    subprocess.run(
                        ['git', 'gc', '--prune=now', '--quiet'], cwd=path,
                        capture_output=True, timeout=600)
                    gced += 1
                except Exception:
                    pass
    # Count ceiling after the grace pass: even live-vouched workspaces must
    # fit under the cap. Oldest-first, so a burst of new provisioning evicts
    # the longest-idle survivor rather than the newest work.
    if len(stages) > _SANDBOX_MAX_DIRS:
        overflow = sorted(stages, key=lambda item: os.path.getmtime(item[1]))
        for name, path in overflow[:len(stages) - _SANDBOX_MAX_DIRS]:
            _shutil.rmtree(path, ignore_errors=True)
            reaped += 1
    # Story/spike workspaces: reap once their task is terminal/unknown and
    # the grace window has passed since the last real activity.
    for name, path, task_id in story_paths:
        try:
            if now - os.path.getmtime(path) <= _SANDBOX_GRACE_S:
                continue
            if _sandbox_task_status(task_id) is None:
                continue  # task still live (or unreadable): never delete
        except OSError:
            continue
        _shutil.rmtree(path, ignore_errors=True)
        reaped += 1
    # Superseded restart snapshots older than two days.
    for path in previous_paths:
        try:
            if now - os.path.getmtime(path) <= 48 * 3600:
                continue
        except OSError:
            continue
        _shutil.rmtree(path, ignore_errors=True)
        reaped += 1
    # Stray legacy .git mirrors inside agent prototypes.
    agents_dir = os.path.join(THINK_TANK_DIR, 'agents')
    try:
        # _db() is a @contextlib.contextmanager: a bare _db().__enter__()
        # lets the generator finalize before execute(), closing the
        # connection. Enter it properly so the roster read works; a None
        # roster here would make the mirror loop below treat every agent
        # as unknown and delete rostered agents' prototype .git mirrors.
        with _db() as conn:
            roster = {r[0] for r in conn.execute(
                'SELECT id FROM roster_agent').fetchall()}
    except Exception:
        roster = None
    try:
        for name in os.listdir(agents_dir):
            git_dir = os.path.join(agents_dir, name, 'prototypes', '.git')
            if os.path.isdir(git_dir) and (roster is None
                                           or name not in roster):
                _shutil.rmtree(git_dir, ignore_errors=True)
    except OSError:
        pass
    if reaped or gced:
        print(f'[disk-hygiene] sandboxes reaped={reaped} gc={gced}',
              flush=True)


def _refresh_sandbox_liveness():
    """The set of stage sandbox ids the live state or runtime pointers can
    vouch for. Everything else ages out through the grace window."""
    live = set()
    try:
        state = get_state_from_db(archive_merge='none') or {}
        sim_agents = (state.get('sim') or {}).get('agents') or {}
        for rec in sim_agents.values():
            if isinstance(rec, dict):
                for k in ('sandboxId', 'sandbox', 'sandbox_id'):
                    v = rec.get(k)
                    if isinstance(v, str) and v.startswith('stage-'):
                        live.add(v)
        agents = state.get('agents') or {}
        for rec in agents.values():
            if isinstance(rec, dict):
                for k in ('sandboxId', 'sandbox', 'sandbox_id'):
                    v = rec.get(k)
                    if isinstance(v, str) and v.startswith('stage-'):
                        live.add(v)
    except Exception:
        pass
    sandboxes_dir = os.path.join(THINK_TANK_DIR, 'sandboxes')
    try:
        names = os.listdir(sandboxes_dir)
    except OSError:
        return
    now = time.time()
    for name in names:
        if not name.startswith('stage-'):
            continue
        marker_suffix = None
        for suffix in ('.runtime.json', '.repair.json'):
            if name.endswith(suffix):
                marker_suffix = suffix
                break
        if marker_suffix:
            # The name itself is a provision marker ('stage-X' +
            # 'stage-X.runtime.json'); nothing ever unlinks the marker, so
            # once the workspace dir is gone the marker is litter that pins
            # nothing. Reap it after the grace window (its mtime is the last
            # provision or activity). A live workspace is vouched through
            # the workspace-dir entry below, which sees the same marker.
            if not os.path.isdir(os.path.join(
                    sandboxes_dir, name[:-len(marker_suffix)])):
                try:
                    if now - os.path.getmtime(
                            os.path.join(sandboxes_dir, name)) \
                            > _SANDBOX_GRACE_S:
                        os.remove(os.path.join(sandboxes_dir, name))
                except OSError:
                    pass
            continue
        base = os.path.join(sandboxes_dir, name)
        for suffix in ('.runtime.json', '.repair.json'):
            fp = base + suffix
            if not os.path.exists(fp):
                continue
            if not os.path.isdir(base):
                # Orphaned marker: the workspace is already gone. The marker
                # file is the only thing left, and nothing ever unlinks it
                # (staged_work writes it on provision; no completion path
                # removes it), so it would otherwise pin nothing forever.
                # Reap the litter after the same grace window.
                try:
                    if now - os.path.getmtime(fp) > _SANDBOX_GRACE_S:
                        os.remove(fp)
                except OSError:
                    pass
                continue
            try:
                activity = now - os.path.getmtime(base)
            except OSError:
                activity = 0
            # A marker only vouches for liveness while the workspace shows
            # activity inside the grace window. Markers are written once at
            # provision and never removed, so an unbounded marker (as before
            # this fix) made every provisioned stage immortal: 178 stale
            # sandboxes, 59 GiB, most of it 2.3 GB git histories. An actively
            # working agent keeps touching its workspace; a finished or
            # stalled one ages out exactly like unmarked scratch space.
            if activity <= _SANDBOX_GRACE_S:
                live.add(name)
    _SANDBOX_LIVE_IDS.clear()
    _SANDBOX_LIVE_IDS.update(live)


_SANDBOX_LIVE_IDS = set()


def _disk_free_gib():
    try:
        usage = shutil.disk_usage(THINK_TANK_DIR)
        return usage.free / (1024 ** 3)
    except Exception:
        return None


def _disk_pressure_ok():
    """Guard for expensive provisioning: refuse when free disk is under the
    floor, so the tank degrades with a clear error instead of dying with
    ENOSPC mid-write."""
    free = _disk_free_gib()
    if free is None:
        return True
    return free >= _SANDBOX_MIN_FREE_GIB


async def _disk_hygiene_loop():
    # First sweep runs 5 minutes after startup, then every 6 hours. A
    # restart-churn night reset this timer five times and the sweep never
    # fired once: 2,600 sandboxes accumulated, disk pressure (93% full)
    # blocked every new sandbox provisioning (live 2027-01-01). The timer
    # must not depend on process uptime.
    await asyncio.sleep(300)
    while True:
        try:
            await asyncio.to_thread(_refresh_sandbox_liveness)
            await asyncio.to_thread(_prune_sandboxes)
            # Selfedit quarantine copies (q-*/pre-*) are whole-tree copies
            # (2.5-5 GB each). The in-module sweep only fires when a new
            # selfedit op starts, so crash litter sits until the next one:
            # 2026-12-30 left two pre-copies parked for 2 days (7.9 GB).
            # Same retention (6h) and same helper, on this 6h cadence.
            reaped = await asyncio.to_thread(
                _selfedit._sweep_stale_quarantines)
            if reaped:
                print(f'[disk-hygiene] selfedit staging reaped={reaped}',
                      flush=True)
        except Exception as e:
            print(f'[disk-hygiene] sweep failed: {e}', flush=True)
        await asyncio.sleep(LOG_PRUNE_INTERVAL_S)


def _wiki_page_body(page_id, category):
    """Read a wiki page's current BODY straight off disk (the server-authority
    write path persists `library/wiki/{category}/{page_id}.md`), or '' when it
    does not exist yet. Used by the archive-distill step to merge a new weekly
    section into the existing decision-archive page without a DB round trip.
    Best-effort: any read failure returns '' so a caller always has a string."""
    try:
        path = os.path.join(LIBRARY_DIR, 'wiki', category or '', f'{page_id}.md')
        with open(path, encoding='utf-8') as f:
            return f.read()
    except Exception:
        return ''


def _decision_archive_summary(since_ts):
    """Aggregate the decision_archive table since `since_ts` into a short digest:
    per-kind decision counts with ok-count + total spend, plus the overall
    totals. The raw material for the weekly decision-archive wiki page. Returns
    a dict, or None on any DB failure (callers treat that as 'skip this week')."""
    try:
        with _db() as conn:
            kinds = conn.execute(
                'SELECT kind, COUNT(*), COALESCE(SUM(ok),0), COALESCE(SUM(cost),0) '
                'FROM decision_archive WHERE ts >= ? GROUP BY kind ORDER BY kind',
                (since_ts,)).fetchall()
            total = conn.execute(
                'SELECT COUNT(*), COALESCE(SUM(ok=0),0), COALESCE(SUM(cost),0) '
                'FROM decision_archive WHERE ts >= ?',
                (since_ts,)).fetchone()
        return {
            'kinds': [{'kind': r[0], 'count': r[1], 'ok': r[2], 'cost': r[3]} for r in kinds],
            'total': total[0] if total else 0,
            'failed': total[1] if total else 0,
            'cost': total[2] if total else 0.0,
        }
    except Exception:
        return None


async def _tier_refresh_logged(reason):
    """Run one full tier re-pick (refresh_model_tiers) and log it through the
    governance/audit path ONLY when a band's model actually CHANGED -- a cycle
    where every band held its model is a no-op check, not a governance event,
    so frequent runs don't bury the activity feed in identical entries. Logged
    attributed to the chief of staff (or the senior-most director standing in), so the
    player can see "Theo re-picked the tiers" like a bank review. `reason`
    records WHY this cycle ran (schedule vs price-watch trigger). Always runs
    the Jev decision-model failover check, which self-gates on availability.
    Returns (fresh, changed)."""
    before = {band: m['slug'] for band, m in get_cached_model_tiers().items()}
    fresh = await refresh_model_tiers()
    if not fresh:
        # OpenRouter outage shape: catalog reachable but every verify probe
        # failed, so refresh skipped every band and wrote NOTHING (rows keep
        # the last good picks). Keep them and say so -- and never log this as
        # a re-pick (comparing refresh's empty RETURN value against the table
        # would write a bogus "tiers changed to {}" governance entry).
        print('[model-tiers] re-pick found no live candidates (all models unavailable?) -- keeping current tiers', flush=True)
    # A seedless village starts with no state blob at all (empty kv_state):
    # get_state_from_db returns None there, and the actor lookup must skip
    # instead of crashing the refresh loop (live village drill, 2026-12-24).
    state = get_state_from_db() or {}
    actor = _admin_agent_id(state) or _senior_most_director_id(state)
    # Compare the TABLE after the write, not refresh's return value: a
    # partial refresh (some bands picked, others skipped by failed verify)
    # leaves skipped rows on their old picks, and the table is what calls
    # actually resolve against -- the return value can understate it.
    after = {band: m['slug'] for band, m in get_cached_model_tiers().items()}
    changed = after != before
    if changed:
        if actor:
            log_action(actor, 'model_tiers_refreshed',
                       {'tiers': after, 'reason': reason,
                        'note': 'scheduled re-pick: best scored value within each band\'s quality floor, then cheapest'},
                       authorized=False)
        else:
            print(f'[model-tiers] tier refresh changed picks, no admin/director to attribute to: {after}', flush=True)
    await _auto_failover_jev_if_gone(fresh, actor)
    return fresh, changed


async def _model_tier_boot_backfill():
    """One-shot, shortly after boot: if the fallback table is empty (first
    boot after the feature shipped, or a DB restored from before it), run the
    normal tier refresh so a band has alternates before its first availability
    failure. No-op once populated; the scheduled loop owns later refreshes."""
    await asyncio.sleep(5)
    try:
        with _db() as conn:
            _ensure_tier_fallbacks_table(conn)
            have = conn.execute(
                'SELECT COUNT(*) FROM model_tier_fallbacks').fetchone()[0]
        if not have:
            print('[model-tiers] no tier fallbacks stored; refreshing once to '
                  'backfill them', flush=True)
            await _tier_refresh_logged('boot backfill: tier fallbacks missing')
    except Exception as e:
        print(f'[model-tiers] fallback backfill skipped: {e}', flush=True)


async def _model_tier_refresh_loop():
    """Full model-tier re-pick of every band, every
    MODEL_TIER_REFRESH_INTERVAL_S (every other hour), run AS a governance
    action (see _tier_refresh_logged). Catches what a price watch cannot:
    a new/better model entering the catalog, or an availability change --
    benchmark score UPDATE is deliberately not among its reasons anymore:
    scores now ride the midnight score loop (operator, 2026-11-25)."""
    while True:
        await asyncio.sleep(MODEL_TIER_REFRESH_INTERVAL_S)
        try:
            # Pinned free-endpoint freshness rides the sweep (operator,
            # 2026-12-14): a vendor that removes a free model must not keep
            # the pool dialing a dead name between nightly checks.
            await asyncio.to_thread(_freepool_reconcile)
        except Exception as e:
            print(f'[free-pool] reconcile failed: {e}', flush=True)
        try:
            await _tier_refresh_logged('scheduled full re-pick')
        except Exception as e:
            # A refresh failure is not fatal -- keep the previous tiers and
            # retry on the next cycle (fails open to the last good choice).
            # The traceback rides the log: these crashes were IndexError
            # ghosts for a day because the message alone named no frame.
            import traceback
            print(f'[model-tiers] tier refresh failed (keeping current tiers): {e}\n{traceback.format_exc()}', flush=True)


async def _score_ingest_loop():
    """Benchmark-score ingestion, once per day at midnight UTC
    (SCORE_INGEST_INTERVAL_S). Separate trigger because the sources update
    at most daily: AA publishes leaderboard revisions on its own schedule,
    the HF parquet is an archive dump, MMMU is player-entered -- none of the
    three has anything that changes between midnights for the 6h sweep to
    catch. The next scheduled re-pick (up to 6h later) reads whatever landed,
    and the price watch re-picks cheaper qualifiers within ~30 min of a move
    with the scores ALREADY on file -- so a fresh score that would change a
    band's pick waits at most one sweep. A failed source contributes an empty
    slice (fail-open, same as every ingestion); rows already resolved are
    never clobbered (INSERT OR IGNORE).

    A FAILED night must not sit silent until the next midnight
    (operator, 2026-11-25): 2026-11-25 the score table drained to zero and
    every band re-pick fell back to 'keeping the previous pick' for a whole
    day because the 00:00 ingest predated the deploy that created this loop.
    So after a failed cycle the loop SHORTENS its sleep to
    SCORE_INGEST_RETRY_INTERVAL_S (hourly) and keeps retrying -- logging each
    failure LOUDLY (traceback included) -- until an ingest adds rows, then
    resumes the midnight cadence."""
    while True:
        # Sleep to the next midnight UTC (the cadence the sources actually
        # follow) rather than a fixed interval from boot, which drifted into
        # mid-afternoon daily ingests nobody read.
        now = time.time()
        day = 24 * 3600
        await asyncio.sleep(day - (now % day))
        while True:
            added = 0
            try:
                # S5: the midnight pass IS a month boundary -- keep the
                # receipts partitions current (and apply retention) while
                # we are here anyway. Best-effort; DEFAULT catches gaps.
                created, dropped = await asyncio.to_thread(
                    _receipts_maintenance_once)
                if created or dropped:
                    print(f'[receipts-maint] created={created} '
                          f'dropped={dropped}', flush=True)
            except Exception as exc:
                print(f'[receipts-maint] maintenance failed (fail-open): '
                      f'{exc}', flush=True)
            try:
                added = await asyncio.to_thread(
                    lambda: _ingest_benchmark_scores(
                        list(_catalog_union_models_for_scores())))
            except Exception as e:
                import traceback
                print(f'[model-tiers] SCORE INGEST FAILED -- will retry in '
                      f'{SCORE_INGEST_RETRY_INTERVAL_S // 60} min until it '
                      f'succeeds: {type(e).__name__}: {e}\n'
                      f'{traceback.format_exc()}', flush=True)
            if added:
                print(f'[model-tiers] score ingest: {added} new benchmark rows', flush=True)
                break
            # added == 0 with no exception can mean either a clean
            # nothing-new day (normal -- sources update daily) or every
            # source failing while returning empty slices (the fail-open
            # shape _ingest_benchmark_scores keeps). Distinguish via the
            # table: zero rows on file means bands are UNSUPPORTED, so treat
            # it as failure and keep retrying; anything on file ends the
            # retry cycle and returns to midnight cadence.
            try:

                def _score_row_count():
                    with _db() as conn:
                        return conn.execute(
                            'SELECT COUNT(*) FROM model_benchmark_scores'
                        ).fetchone()[0]

                rows_on_file = await asyncio.to_thread(_score_row_count)
            except Exception:
                rows_on_file = 0  # DB error: conservative, keep retrying
            if rows_on_file > 0:
                break
            print(f'[model-tiers] score ingest produced no rows and the '
                  f'model_benchmark_scores table is EMPTY -- bands have no '
                  f'scores on file; retrying in '
                  f'{SCORE_INGEST_RETRY_INTERVAL_S // 60} min', flush=True)
            await asyncio.sleep(SCORE_INGEST_RETRY_INTERVAL_S)


def _catalog_union_models_for_scores():
    """The current catalog UNION (every provider's slice) as the scope for
    score backfills -- a model only one provider sells still gets scored,
    exactly as when the ingests ran inside the sync. Reads model_provider_catalog
    rows and returns model dicts in the refresh shape (id/name/pricing/
    architecture) so _ingest_benchmark_scores needs no new plumbing. One
    entry per model id -- the same dedupe _merge_provider_catalogs applies
    before the sync -- with the CHEAPEST listing's prices, so a model listed
    by several providers is scored once, not once per provider."""
    per_provider = {}
    with _db() as conn:
        for provider, model_id, name, prompt_price, completion_price in conn.execute(
                'SELECT provider, model_id, name, prompt_price, completion_price '
                'FROM model_provider_catalog').fetchall():
            per_provider.setdefault(provider, []).append(
                {'id': model_id, 'name': name,
                 'pricing': {'prompt': prompt_price, 'completion': completion_price}})
    if not per_provider:
        # Registry empty (legacy DB / pre-sync state): scores contribute
        # nothing this cycle; tomorrow's loop reads a populated catalog.
        return []
    union, _keep = _merge_provider_catalogs(per_provider)
    return union


def _tier_watch_moves_sync():
    """Bands whose pick should re-run NOW, for either reason:
      (a) the SELECTED model's live catalog price no longer matches its stored
          price_per_m (or its slug vanished from the catalog entirely), or
      (b) a CHEAPER in-floor qualifier is live -- a value window opened (a
          model got cheaper than usual for its tier), so the pick should move
          to it within the watch interval instead of waiting for the next
          full sweep. This is the half the old selected-only watch missed: a
          non-selected model dipping cheap was invisible until the 2h sweep,
          and a window shorter than that was missed entirely.
    Uses the exact price metric _bucket_models_by_price stores --
    (prompt + completion) * 1e6 -- and the SAME candidate pools + quality
    floor the pick uses, so a "cheaper qualifier" here is exactly one the
    next pick would choose. Free: catalog reads only + local score math, no
    verify probes (the re-pick it triggers does the probing). Returns a set
    of band names; empty = nothing moved."""
    selected = get_cached_model_tiers()
    # Provider-aware (operator, 2026-11-13): the watch must read the SAME
    # catalog the next pick draws from. After a cap crossing migrated the
    # picks to another provider, reading the default provider's catalog made
    # every migrated slug look "delisted" here and the watch re-fired a full
    # re-pick on every cycle. Fetch exactly the providers the picks name
    # (a NULL provider stamp is a legacy row: the default transport's
    # provider); a fetch failure of a NEEDED provider fails the whole cycle
    # (fail-open as before -- a vendor outage must not read as a mass
    # delisting), and a provider stamp outside the registry contributes no
    # catalog.
    wanted = sorted({(meta.get('provider') or DEFAULT_DIALING_PROVIDER)
                     for meta in selected.values()})
    per_provider = {}
    for provider in wanted:
        fetch_name = PROVIDER_CATALOGS.get(provider)
        if not fetch_name:
            continue
        per_provider[provider] = globals()[fetch_name]() or []
    if wanted and not per_provider:
        raise RuntimeError(f'no catalog fetchable for the selected providers: {wanted}')
    # Cross-provider price scan (operator, 2026-11-20): the watch must also
    # see the OTHER dialing providers' listings, or a cheaper listing of a
    # selected model (or a cheaper qualifier) on another provider stays
    # invisible until the 2h sweep. Non-serving providers are fetched
    # FAIL-OPEN like the refresh does (an outage contributes an empty slice
    # instead of failing the cycle); only a failure of a SERVING provider
    # fails the whole cycle, as before.
    for provider in PROVIDER_CATALOGS:
        if provider in wanted or provider in per_provider:
            continue
        try:
            per_provider[provider] = globals()[PROVIDER_CATALOGS[provider]]() or []
        except Exception as exc:
            print(f'[model-tiers] watch: {provider} catalog fetch failed '
                  f'(ignored): {exc}', flush=True)
            per_provider[provider] = []
    catalog = {}
    for models in per_provider.values():
        for m in models:
            if ':batch' in m['id']:
                continue
            try:
                p, c = float(m['pricing']['prompt']), float(m['pricing']['completion'])
            except (KeyError, TypeError, ValueError):
                continue
            price = (p + c) * 1_000_000
            if m['id'] not in catalog or price < catalog[m['id']]:
                catalog[m['id']] = price
    benchmark_rows = get_model_benchmark_scores()
    # The pools a fresh pick would draw from: ONE union catalog across every
    # dialing provider, deduped by model id at the cheapest servable listing
    # -- the same candidate list the refresh picks from, so a cheaper listing
    # on another provider (or a model only that provider sells) moves the
    # value window instead of waiting for the next full refresh.
    pick_provider = _pick_provider(per_provider)
    if pick_provider is None:
        pick_provider = ''
    pools = _band_candidate_pools(_union_dialing_catalog(per_provider))
    moves = set()
    for band, meta in selected.items():
        if _provider_spec_for_band(band):
            continue  # operator-pinned custom endpoint: never a value window
        slug, price = meta['slug'], meta['price']
        live = catalog.get(slug)
        if live is None or abs(live - (price or 0.0)) > 1e-9:
            moves.add(band)  # selected model repriced or delisted
            continue
        for benchmark in BAND_BENCHMARK.get(band, ()):
            scores = {r['model_id']: r['score'] for r in benchmark_rows if r['benchmark'] == benchmark}
            qualifiers = _best_value_qualifiers_sync(
                pools.get(band, []), scores, BAND_QUALITY_FLOOR_GAP.get(band),
                min_score=BAND_MIN_SCORE.get(band))
            if not qualifiers:
                continue
            # Mirror the pick's own order (_tier_walk_order: BP-63 speed
            # tie-break inside the cheapest qualifier's price parity band,
            # plus the ELI-42 host tiebreak): the watch fires only on a
            # candidate a fresh pick would try FIRST. Without the mirror, a
            # speed or host pick (slightly pricier, faster or redundant)
            # would look like a perpetually available "cheaper qualifier"
            # and re-trigger a probe + re-pick on every watch cycle. A
            # within-band speed/host pick is a policy choice, not an open
            # value window. The band passes through untouched, so for any
            # band outside TIER_SPEED_BANDS both sides see the plain price
            # order unless a host leg is at stake.
            top = _tier_walk_order(qualifiers, band)[0]
            if top['id'] != slug and top['price'] < price - 1e-9:
                moves.add(band)  # a better-in-policy qualifier appeared -- take the window
            break
    return moves


async def _tier_price_watch_loop():
    """Every TIER_PRICE_WATCH_INTERVAL_S (30 min), re-read the catalog and
    decide whether any band's pick should change: a selected model repricing/
    delisting, OR a cheaper in-floor qualifier appearing. In either case run
    the full re-pick so the value is taken now rather than at the next
    every-other-hour sweep. A cycle where every selected price held and no
    cheaper qualifier appeared is a free catalog read and a silent no-op --
    no probes, no log entry."""
    while True:
        await asyncio.sleep(TIER_PRICE_WATCH_INTERVAL_S)
        try:
            moved = await asyncio.to_thread(_tier_watch_moves_sync)
            if moved:
                print(f'[model-tiers] price watch: {sorted(moved)} moved to a better value; re-running pick', flush=True)
                await _tier_refresh_logged(f'price-watch: {sorted(moved)} moved')
        except Exception as e:
            # Same fail-open rule as the full loop: keep current tiers, retry
            # on the next cycle -- a watch failure never drops a working pick.
            import traceback
            print(f'[model-tiers] price watch failed (keeping current tiers): {e}\n{traceback.format_exc()}', flush=True)


# --- Third re-pick trigger: a selected model becoming UNAVAILABLE ----------
# The catalog price watch catches a slug vanishing from /api/v1/models, and
# the every-other-hour sweep catches scores/new models -- but a model can be
# LISTED with valid pricing and zero serving endpoints (openai/gpt-5.2-chat
# 404'd with "No endpoints found" despite a normal catalog entry; see the
# note at _verify_model_works_sync). Real agent calls are the authoritative
# signal for that case: when a chat-completions call fails with an
# availability-class error, the CURRENT band for that slug is queued here
# and the drain loop runs a re-pick within a minute. Queue is keyed by band
# (concurrent failures of one model collapse to one entry) with a per-band
# cooldown from the last drain so a chronically flaky model cannot stampede
# the refresh into a loop.
_TIER_RECHECK_QUEUE = {}      # band -> ts queued (pending drain)
_TIER_RECHECK_DRAINED: dict = {}    # band -> ts of last drain (cooldown source)
TIER_RECHECK_COOLDOWN_S = 15 * 60
TIER_RECHECK_DRAIN_INTERVAL_S = 60

_AVAILABILITY_ERROR_MARKERS = (
    'no endpoints found', 'model_not_found', 'model not found', 'model does not exist',
    # DeepInfra returns this 400 when the model emits malformed tool-call
    # arguments. It is a provider/model failure, not a caller bug, so the
    # band must fall over to its next ranked model instead of surfacing an
    # empty completion that looks like the agent refused to work.
    'arguments must be valid json',
)


def _queue_tier_recheck_if_availability(model_slug, code, detail):
    """Queue a tier re-pick when a chat-completions call failed because the
    MODEL is unavailable (endpoints gone / delisted while still in catalog),
    as opposed to a transient error (timeout, 429, 5xx) which the normal
    retry/circuit-breaker paths already own. Only a slug that is a CURRENT
    tier pick maps to a band; anything else (a spike's one-off model) is not
    a tier problem and is ignored. Safe to call from any call thread."""
    if not model_slug:
        return
    detail = (detail or '').lower()
    if not any(marker in detail for marker in _AVAILABILITY_ERROR_MARKERS):
        return
    try:
        with _db() as conn:
            bands = [r[0] for r in conn.execute(
                'SELECT band FROM model_tiers WHERE slug = ?', (model_slug,)).fetchall()]
    except Exception:
        return  # never let queueing break an in-flight error path
    now = time.time()
    for band in bands:
        if now - _TIER_RECHECK_DRAINED.get(band, 0.0) < TIER_RECHECK_COOLDOWN_S:
            continue  # this band was already re-picked recently; let it settle
        if band not in _TIER_RECHECK_QUEUE:
            _TIER_RECHECK_QUEUE[band] = now
            print(f'[model-tiers] queued re-pick: {band} band model {model_slug} failed with an availability error', flush=True)


def _queue_tier_recheck_for_provider(provider_name, model_slug, source='provider'):
    """Queue a tier re-pick for every band that dials one provider (by slug
    or by the tier row's provider column) after that provider's credits are
    exhausted -- the operator directive (2026-12-07) extended beyond the
    openrouter-only pause latch (live 2026-12-08: the low band's nous slug
    402'd on credits and nothing re-picked; custom providers expose no
    balance endpoint, so `_provider_balance_exhausted` fail-opens and the
    pick layer kept sending work to a dead dial). Safe to call from any
    call thread; queueing failures never break the call path."""
    if not provider_name and not model_slug:
        return
    try:
        with _db() as conn:
            rows = conn.execute(
                'SELECT band FROM model_tiers '
                'WHERE slug = ? OR provider = ?',
                (str(model_slug or ''), str(provider_name or ''))).fetchall()
        bands = sorted({str(r[0]) for r in rows})
    except Exception:
        return  # never let queueing break an in-flight error path
    now = time.time()
    for band in bands:
        if now - _TIER_RECHECK_DRAINED.get(band, 0.0) < TIER_RECHECK_COOLDOWN_S:
            continue  # this band was already re-picked recently; let it settle
        if band not in _TIER_RECHECK_QUEUE:
            _TIER_RECHECK_QUEUE[band] = now
            print(f'[model-tiers] {source}: credits exhaustion queued re-pick '
                  f'for bands {bands} (provider {provider_name}, '
                  f'slug {model_slug})', flush=True)


async def _tier_failure_recheck_loop():
    """Drains _TIER_RECHECK_QUEUE every TIER_RECHECK_DRAIN_INTERVAL_S (1 min):
    if a selected model was reported unavailable by a real call, run the
    shared re-pick path so the band lands on a live, verified alternative
    within a minute instead of at the next scheduled sweep. One refresh
    covers every queued band at once; queued bands drain together, and the
    per-band cooldown (set at drain time) suppresses repeat refreshes while a
    flaky model keeps failing."""
    while True:
        await asyncio.sleep(TIER_RECHECK_DRAIN_INTERVAL_S)
        try:
            if _TIER_RECHECK_QUEUE:
                queued = sorted(_TIER_RECHECK_QUEUE)
                _TIER_RECHECK_QUEUE.clear()
                for band in queued:
                    _TIER_RECHECK_DRAINED[band] = time.time()
                print(f'[model-tiers] availability re-pick for queued bands: {queued}', flush=True)
                await _tier_refresh_logged(f'model-unavailable: queued bands {queued}')
        except Exception as e:
            # Fail-open like the other loops -- keep current tiers, the queue
            # admission cooldown still bounds how often this can retry.
            import traceback
            print(f'[model-tiers] availability re-pick failed (keeping current tiers): {e}\n{traceback.format_exc()}', flush=True)


async def _auto_failover_jev_if_gone(fresh, actor):
    """Jev's decision model is normally a deliberate, player-set choice that is
    never auto-updated (see _decision_model_chain). The exception: the periodic
    tier refresh should auto-determine it when the CURRENT choice disappears
    from availability -- if the primary slug no longer verifies AND no later
    OpenRouter chain entry verifies either (the Colab/Laya standby is excluded:
    it is a loopback that only serves when the CLI runs, not a real test here),
    fall back to the freshly-picked 'high' (planning) model, which
    refresh_model_tiers already live-verified. Logged through the same
    governance path so it shows up in the activity feed, not a silent swap."""
    current = _jev_model()
    if not current or '://' in current:
        return  # nothing to re-derive, or already pointing at the loopback standby
    if await asyncio.to_thread(_verify_decision_model_works_sync, current):
        return  # still available; leave the player's deliberate choice alone
    # A @freepool route that merely has its breaker open is a TRANSIENT
    # outage, not a disappearance: the cooldown restores it on its own, and
    # the chain-build falls back meanwhile. Live 2026-12-25: the refresh saw
    # the freepool decision slug circuit-broken for one window, swapped
    # jev_model to a plain paid slug the spend gates were actively dropping,
    # and left the decisions chain permanently empty. Only a STALE pin (the
    # pinned model vanished from the provider's listing) is a real loss.
    if isinstance(current, str) and current.startswith('@freepool:'):
        try:
            name = current.split(':')[-1]
            _freepool_health_load()
            health = (_freepool_health_state['endpoints'].get(name) or {})
            if not (isinstance(health, dict) and health.get('stale')):
                return  # transient breaker/cooldown; leave the deliberate choice
        except Exception:
            return  # cannot prove the loss; never swap on uncertainty
    for slug in _decision_model_chain():
        if slug == current or '://' in slug:
            continue
        if await asyncio.to_thread(_verify_decision_model_works_sync, slug):
            return  # an existing chain fallback still works; failover already covers it
    replacement = fresh.get('high')
    if not replacement or replacement['id'] == current:
        return
    _set_setting('jev_model', replacement['id'])
    if actor:
        log_action(actor, 'jev_model_auto_failover',
                   {'from': current, 'to': replacement['id'],
                    'note': 'scheduled refresh: current decision model no longer available; fell back to the verified planning-band pick'},
                   authorized=False)
    print(f'[model-tiers] Jev decision model {current} unavailable; auto-fell-back to {replacement["id"]}', flush=True)


def _idle_should_sleep(now=None):
    """One poll of the idle watcher, factored out so tests can drive the
    decision without awaiting the real loop. True exactly when the idle
    auto-sleep is armed (--max-idle-minutes > 0), a request has been seen
    (_LAST_REQUEST_TIME is not None), the idle streak has crossed the
    threshold, and the tank is not already dormant."""
    if _MAX_IDLE_MINUTES <= 0:
        return False
    last = _LAST_REQUEST_TIME
    if last is None:
        return False
    idle_s = (time.time() if now is None else now) - last
    return idle_s >= _MAX_IDLE_MINUTES * 60 and not _dormant()


async def _idle_shutdown_loop(poll_s=30):
    # The mechanical enforcement of the "pause the think tank when idle" rule.
    # Watches for a live-but-unwatched server (no HTTP request for
    # _MAX_IDLE_MINUTES) and puts it DORMANT rather than exiting -- the process
    # stays alive and keeps the port bound so a remote wake request can reach
    # it, but the simulation loop stops spending and stops churning. Any
    # request flips it awake instantly (see no_store middleware). Only armed
    # when --max-idle-minutes is passed, so behavior never silently changes.
    _diag_logged = False
    while True:
        await asyncio.sleep(poll_s)
        idle_s = (time.time() - _LAST_REQUEST_TIME) if _LAST_REQUEST_TIME is not None else 0
        if _idle_should_sleep():
            # Transition awake -> dormant exactly once per idle streak (gate
            # inside _idle_should_sleep on not _dormant so an already-dormant
            # server doesn't re-log every poll). The process stays up and
            # port-bound; only the sim pauses.
            _set_dormant(True)
            print(f'[idle] no request for {int(idle_s)}s (>= {_MAX_IDLE_MINUTES}m) -- think tank dormant; waking on next request', flush=True)
        elif not _diag_logged and idle_s >= 60:
            # One-shot diagnostic: if a full quiet minute passed WITHOUT the
            # dormancy transition, name exactly which gate refused it, so an
            # armed-but-never-sleeping server is visible instead of silent.
            _diag_logged = True
            print(f'[idle][diag] idle_s={int(idle_s)}s but no dormancy: '
                  f'max_idle_minutes={_MAX_IDLE_MINUTES} '
                  f'last_request={"set" if _LAST_REQUEST_TIME is not None else "None"} '
                  f'dormant={_dormant()}', flush=True)


async def _dormancy_window_loop(poll_s=30):
    # The ALWAYS-RUNNING owner of two self-edit contracts:
    #   1. Firing approved one-shot dormancy windows (the change-request
    #      process: conflict scan -> supervisor JEV judgment -> player link).
    #      Where the idle watcher only sleeps the tank AFTER inactivity, a
    #      window sleeps it AT an approved wall-clock slot.
    #   2. apply_pass for armed self-edits, DORMANT ONLY (selfedit docstring
    #      contract). This loop must not depend on --max-idle-minutes: the
    #      idle loop is only armed when that flag is passed, but an armed
    #      edit must always land at its dormancy path.
    # A request arriving mid-window flips the tank awake (no_store
    # middleware); apply_pass re-checks _dormant() so nothing applies awake,
    # and the next poll re-forces dormancy while the slot is still open.
    while True:
        await asyncio.sleep(poll_s)
        try:
            fired = await asyncio.to_thread(_selfedit.window_tick)
            if fired:
                print(f'[selfedit] dormancy window(s) fired: {", ".join(fired)}', flush=True)
        except Exception as exc:
            print(f'[selfedit] window_tick failed: {exc}', flush=True)
            continue
        if _dormant():
            try:
                applied = await asyncio.to_thread(_selfedit.apply_pass)
                if applied:
                    print(f'[selfedit] applied {applied} armed edit(s) while dormant', flush=True)
            except Exception as exc:
                print(f'[selfedit] apply_pass failed: {exc}', flush=True)
            # The sim tick is paused, so the normal mailbox -> task path cannot
            # reach the named validator. Run ONE narrow decision turn for each
            # window holding for validation; the turn calls validate_window()
            # with the window's own validator identity.
            try:
                pending = await asyncio.to_thread(
                    _selfedit.pending_validator_windows)
            except Exception as exc:
                pending = []
                print(f'[selfedit] validator queue read failed: {exc}', flush=True)
            for window_id in pending:
                try:
                    ok, payload = await asyncio.to_thread(
                        _selfedit.run_validator_review, window_id)
                    if ok:
                        print(f'[selfedit] validator decided {window_id}: '
                              f'{payload.get("status")}', flush=True)
                except Exception as exc:
                    print(f'[selfedit] validator turn failed for '
                          f'{window_id}: {exc}', flush=True)


def get_state_from_db(archive_merge='copy'):
    """Read the whole state blob and merge the task archive back in.

    archive_merge:
      'copy'  (default) -- every archived task is deep-copied before merge,
              so callers may mutate the returned state freely without
              corrupting the archive cache. Costs ~1.2s at a 1.6k-task
              archive; every state WRITER must use this.
      'alias' -- archived entries are shared with the archive cache. Only
              for callers that provably never mutate any task object
              (serialize-and-return handlers, single-key readers). Cuts the
              merge to a dict spread; a mutating caller would silently
              corrupt the archive cache and lose changes on restart.
      'none'  -- the ARCHIVE is not merged; state['tasks'] still carries the
              live working set (task_live rows since 2026-11-27, before that
              the blob's tasks). For callers that never read tasks
              (roster/village lookups, sandbox id remaps). Observed
              2026-11-04: the execute pipeline's _village_sandbox_id paid a
              ~1.9s whole-archive deepcopy ON THE EVENT LOOP per run while
              needing only the roster -- the loop stalled behind every
              execute and HTTP health checks timed out. A 'none' reader that
              DOES touch tasks sees a truncated view: never use it where
              task ids are resolved. NOTE (2026-11-16): outside test mode a
              'none' read returns a SHARED, cached object keyed on the save
              revision -- read-only lookups only; a mutating caller must use
              'copy' (mutating the shared object would corrupt every later
              'none' read until the next save rebuilds it).
    """
    # Read cache (2026-11-05 batched saves): the merged state object is kept
    # in memory and served to every default-mode reader. Each uncached read
    # cost a 5.6 MB blob transfer + parse + a ~1.2s archived-task deepcopy,
    # all serialized behind _STATE_LOCK -- the 25-30s request stalls under
    # load came from WRITERS queueing behind each other's read-modify-write
    # cycles. The cache turns a writer's read into a dict lookup.
    #
    # The cached object is SHARED and mutable by design: every writer holds
    # _STATE_LOCK while mutating, so mutations accumulate on one object and
    # the next save persists all of them. A save always refreshes the cache
    # to the saved snapshot. 'copy' merge semantics are preserved where they
    # matter: the cache only ever stores 'copy'-merged states (private
    # deepcopies of archived tasks), so callers may still mutate freely
    # without corrupting the archive cache.
    #
    # Known staleness: a writer OUTSIDE this process (operator psql) is not
    # reflected until restart. That hazard predates the cache -- every full
    # blob save already clobbered external writes.
    global _STATE_READ_CACHE
    if archive_merge == 'copy' and _STATE_READ_CACHE['obj'] is not None \
            and not _state_io_test_mode():
        return _STATE_READ_CACHE['obj']
    none_rev = None
    if archive_merge == 'none' and not _state_io_test_mode():
        none_rev = _STATE_SAVE_REV[0]
        cached = _NONE_READ_CACHE
        if cached['rev'] == none_rev and cached['obj'] is not None:
            return cached['obj']
    with _db() as conn:
        row = conn.execute('SELECT blob FROM kv_state WHERE id = 1').fetchone()
        if not row:
            return None
        data = json.loads(row[0])
    _merge_extracted_sections(data)
    # Live tasks (task_live rows) merge in every mode: after the 2026-11-27
    # slice the blob carries no tasks, so even a 'none' reader that resolves
    # task ids needs the live working set. 'none' still means "the archive
    # is not merged".
    _merge_live_tasks(data)
    if archive_merge != 'none':
        _merge_archived_tasks(data, mode=archive_merge)
    if archive_merge == 'copy' and not _state_io_test_mode():
        _STATE_READ_CACHE['obj'] = data
    elif archive_merge == 'none' and not _state_io_test_mode():
        _NONE_READ_CACHE['rev'] = none_rev
        _NONE_READ_CACHE['obj'] = data
    return data


# Completed tasks are historical: once a task is done it is never worked
# again (the orphan/stale reclaim loops only ever touch 'walking'/'working'
# tasks, so a done task is never deleted). They are kept OUT of the whole-blob
# kv_state and merged back in on read, so state['tasks'] keeps its exact shape
# for every existing reader while the per-tick serialize shrinks from MBs to
# the handful of live tasks.
TASK_ARCHIVE_STATUSES = frozenset(
    {'done', 'cancelled', 'failed', 'quarantined', 'abandoned'})
_TASK_ARCHIVE_LOCK = threading.Lock()
_TASK_ARCHIVE_CACHE: dict[str, object] = {'db': None, 'loaded': False, 'tasks': {}}


MANUAL_ATTENTION_ARCHIVE_TTL_MS = 7 * 24 * 60 * 60 * 1000


def _is_archived_task(task):
    if not task or task.get('status') not in TASK_ARCHIVE_STATUSES:
        return False
    # A failed task mid-recovery must stay in the blob: the completion
    # watchdog flips it back to 'repairing' and the retry child's completion
    # looks the parent up in the live blob -- an archived recovering parent
    # would orphan its own repair chain. (DEV-31 probe finding F-C,
    # 2026-10-28: failed/quarantined cards were the only terminal statuses
    # never swept, so 267 dead tasks accumulated in the live blob.)
    if task.get('_peerRepairPending'):
        return False
    if task.get('manualAttention'):
        # The operator's flag holds a task out of the archive while it is
        # fresh -- that is the flag's whole job. But the flag is invisible on
        # the board (no JS reads it) and dead cards carried it for days, so
        # the operator asked (2026-10-28) for aged-out flags to stop holding
        # the blob: a week is far beyond any real attention window.
        if _task_attention_age_ms(task) < MANUAL_ATTENTION_ARCHIVE_TTL_MS:
            return False
    return True


def _task_attention_age_ms(task):
    """Milliseconds since the task's own last state change. lastProgressAt is
    NOT usable here: the watchdog's observe pass re-stamps it on every pass,
    which would make dead cards look forever-fresh. No anchor at all means
    unknown age: return 0 so the flag keeps doing its job (fail-safe); an
    explicit operator clear handles those."""
    anchors = [task.get(k) for k in ('createdAt', 'closedAt', 'blockedAt') if task.get(k)]
    if not anchors:
        return 0
    return max(0, int(time.time() * 1000) - int(max(anchors)))


# Archived-task compaction (2026-11-27): terminal tasks are history, not
# working context, but they are materialized on EVERY state read and every
# content snapshot base (the merged view is json.loads'd wholesale). The
# 2026-11-08/10 review churn embedded whole review write-ups into each fix
# card's 'instructions' (~541 KB apiece, 9,814 cards, 721 MB of the 793 MB
# archive), so the merged state sat near 813 MB and every state op churned
# GBs of RSS. The cap keeps the card's identity, lineage, verdicts and
# Library pointers; prose above 4 KB becomes a 2 KB excerpt with a marker
# saying where the full trail lives. Copy-on-write: an unchanged value comes
# back as the SAME object, so the save path's compare-then-upsert still
# skips untouched rows.
ARCHIVE_STR_TRIGGER = 4000
ARCHIVE_STR_KEEP = 2000
_ARCHIVE_CUT_MARK = '…[truncated {} chars; full trail in action_log]'


def _compact_archived_value(value):
    if isinstance(value, str):
        if len(value) <= ARCHIVE_STR_TRIGGER:
            return value
        return value[:ARCHIVE_STR_KEEP] + _ARCHIVE_CUT_MARK.format(
            len(value) - ARCHIVE_STR_KEEP)
    if isinstance(value, dict):
        out = value
        for key, val in value.items():
            compact = _compact_archived_value(val)
            if compact is not val:
                if out is value:
                    out = dict(value)
                out[key] = compact
        return out
    if isinstance(value, list):
        out = value
        for i, val in enumerate(value):
            compact = _compact_archived_value(val)
            if compact is not val:
                if out is value:
                    out = list(value)
                out[i] = compact
        return out
    return value


def _compact_archived_task(task):
    if not isinstance(task, dict):
        return task
    return _compact_archived_value(task)



def _task_archive_load_locked():
    # Load the archive into the in-process cache once per DB. Keyed on DB_PATH
    # so a test that repoints DB_PATH never reads another database's cache. A
    # DB that predates the table (or a test that built its own schema) is
    # treated as an empty archive, never an error.
    cache = _TASK_ARCHIVE_CACHE
    if cache['loaded'] and cache['db'] == DB_PATH:
        return cache['tasks']
    try:
        with _db() as conn:
            rows = conn.execute('SELECT id, blob FROM task_archive').fetchall()
        cache['tasks'] = {tid: json.loads(blob) for tid, blob in rows}
    except sqlite3.OperationalError:
        cache['tasks'] = {}
    cache['db'] = DB_PATH
    cache['loaded'] = True
    _bump_task_archive_rev()
    return cache['tasks']


def _archived_tasks():
    # Return a snapshot, not the live cache. The tick can rebuild the cache
    # while a request is merging archived tasks; iterating the live dict then
    # raises "dictionary changed size during iteration" and 500s /api/execute.
    # The values still get deep-copied by their callers before mutation.
    with _TASK_ARCHIVE_LOCK:
        return dict(_task_archive_load_locked())


def _merge_archived_tasks(data, mode='copy'):
    # state['tasks'] = archived done tasks, with the live blob winning on any
    # id overlap (an un-done task's active copy must override its stale
    # archived copy).
    archived = _archived_tasks()
    if not archived:
        return
    if mode == 'alias':
        # Caller contract (see get_state_from_db): never mutate any task
        # object. Aliasing the archive cache makes the merge a dict spread
        # instead of a whole-archive deepcopy on every read.
        merged = dict(archived)
    else:
        # Copy the archived task dicts before merging. The tick mutates the
        # state in place; if it mutated the cache's own dicts,
        # _reconcile_task_archive would see cached == task and skip the DB
        # write, silently losing the change on the next restart.
        #
        # The copy is a JSON round-trip of a revision-keyed snapshot, not a
        # per-task copy.deepcopy: at 6.8k archived tasks the deepcopy cost
        # ~1.9s per read (observed 2026-11-04 -- 60+ call sites, the tick
        # among them, so the loop and the workers thrashed on copies all
        # evening and the village starved). A JSON round-trip of the same
        # data costs ~0.1s and yields exactly what deepcopy yielded for
        # pure-JSON payloads: fresh, freely mutable objects.
        merged = json.loads(_archived_snapshot_json())
    merged.update(data.get('tasks') or {})
    data['tasks'] = merged


# Revision of the in-process archive cache. Bumped on every mutation so the
# serialized snapshot can be rebuilt lazily instead of per read.
_TASK_ARCHIVE_REV = 0
_TASK_ARCHIVE_SNAPSHOT: dict = {'rev': None, 'json': None}


def _bump_task_archive_rev():
    global _TASK_ARCHIVE_REV
    _TASK_ARCHIVE_REV += 1


def _archived_snapshot_json():
    global _TASK_ARCHIVE_REV
    with _TASK_ARCHIVE_LOCK:
        if _TASK_ARCHIVE_SNAPSHOT['rev'] != _TASK_ARCHIVE_REV \
                or _TASK_ARCHIVE_SNAPSHOT['json'] is None:
            _TASK_ARCHIVE_SNAPSHOT['json'] = json.dumps(
                _task_archive_load_locked())
            _TASK_ARCHIVE_SNAPSHOT['rev'] = _TASK_ARCHIVE_REV
        return _TASK_ARCHIVE_SNAPSHOT['json']


def _batch(conn, sql, rows):
    """One round trip per page on Postgres (execute_batch); the raw
    sqlite3.Connection gets the sequential fallback -- local disk, no
    round trips to save, and the semantics (all rows into the caller's
    transaction) are identical."""
    batch = getattr(conn, 'execute_batch', None)
    if batch is not None:
        batch(sql, rows)
        return
    for row in rows:
        conn.execute(sql, row)


def _reconcile_task_archive(done):
    # Make the archive table hold exactly the currently-done tasks: upsert any
    # that are new or changed. No deletes -- done tasks are never removed, and
    # a task that leaves the done set is carried by the blob (which wins on
    # merge) until it is done again. Returns True when the archive is usable
    # (so the caller may safely omit done tasks from the blob); False when the
    # table is missing, so the caller must keep them in the blob.
    with _TASK_ARCHIVE_LOCK:
        cached = _task_archive_load_locked()
        changed = {tid: t for tid, t in done.items() if cached.get(tid) != t}
        if not changed:
            return True
        now = time.time()
        try:
            with _db() as conn:
                # execute_batch, not per-row execute: on Postgres every
                # .execute pays 3 network round trips (SAVEPOINT + statement
                # + RELEASE), so a first-time migration of the done set
                # (~8,400 rows) spent ~25 minutes inside one transaction. A
                # batched page is one round trip.
                _batch(conn,
                    'INSERT INTO task_archive (id, blob, updated_at) VALUES (?, ?, ?) '
                    'ON CONFLICT(id) DO UPDATE SET blob = excluded.blob, updated_at = excluded.updated_at',
                    [(tid, json.dumps(t), now) for tid, t in changed.items()])
                # Retention is handled by _prune_terminal_archive_cards (the
                # save-path pruner, cap-bounded and reference-guarded); it
                # used to ALSO run here and the duplicate never pulled its
                # weight -- removed 2026-11-27.
        except sqlite3.OperationalError:
            return False
        cached.update(changed)
        _bump_task_archive_rev()
        _semantic_index_changed_tasks(changed)
        return True


def _semantic_index_changed_tasks(changed):
    """Keep the semantic_index lane current (skill
    library/skills/semantic-index-lane.md; wired 2026-12-10 from the
    G-Brain review takeaways). Every task the archive just landed gets its
    title upserted -- the index was a one-off 30-day backfill before this;
    now it tracks completion continuously, so pre-task recall ("what do I
    know about this?") sees fresh history. Bounded to the newest 300 rows
    per reconcile and fails soft: the embedding lane is derived data and a
    dead API must never break the archive path."""
    upsert = globals().get('semantic_upsert')
    if not callable(upsert) or not changed:
        return
    try:
        newest = sorted(changed.items(), key=lambda kv: kv[0])[-300:]
        for tid, t in newest:
            if not isinstance(t, dict):
                continue
            title = (t.get('title') or '').strip()
            if not title:
                continue
            upsert('task_archive', tid, title, str(t.get('note') or '')[:400])
    except Exception:
        return


# task_live (2026-11-27): the live working set is the last heavyweight the
# blob still re-serialized on every save (320 cards, 2.1 MB of a 3.45 MB
# blob -- 61% of every save's serialize). The archive pattern applied to the
# live set: per-task rows, diff upserts, merge back on read. With this, the
# blob carries NO tasks; state['tasks'] on read is task_live rows (live
# wins) over task_archive rows (the same union the old blob+archive merge
# produced).
_TASK_LIVE_LOCK = threading.Lock()
_TASK_LIVE_CACHE: dict = {'db': None, 'loaded': False, 'rows': {},
                          'broken': False}


def _task_live_load_locked():
    # Same per-DB cache discipline as _TASK_ARCHIVE_CACHE: a test that
    # repoints DB_PATH never reads another database's rows, and an absent
    # table (test schema predating the split) is an empty row set, never an
    # error -- the legacy blob copy keeps standing. A failed load sets
    # 'broken': the empty row set must never read as "reconcile is
    # authoritative", or an empty diff would let a save drop 'tasks' from
    # the blob while the table holds nothing (silent task loss).
    cache = _TASK_LIVE_CACHE
    if cache['loaded'] and cache['db'] == DB_PATH:
        return cache['rows']
    rows = {}
    broken = False
    try:
        with _db() as conn:
            rows = {rid: json.loads(blob) for rid, blob in
                    conn.execute('SELECT id, blob FROM task_live').fetchall()}
    except sqlite3.OperationalError:
        rows = {}
        broken = True
    cache['rows'] = rows
    cache['db'] = DB_PATH
    cache['loaded'] = True
    cache['broken'] = broken
    return rows


def _task_live_rows_snapshot():
    with _TASK_LIVE_LOCK:
        return dict(_task_live_load_locked())


def _merge_live_tasks(data):
    """Merge task_live rows into data['tasks']. Runs in EVERY read mode,
    including 'none': after this slice the blob carries no tasks at all, so
    a 'none' reader that resolves task ids still needs the live working set
    ('none' means the ARCHIVE is not merged, not that tasks vanish). Rows
    win over a legacy blob copy (the scale-slice authority rule); the
    archive merge that runs after this one updates over these, so live
    beats archived on any id overlap, exactly like the old blob-wins
    ordering."""
    rows = _task_live_rows_snapshot()
    if not rows:
        if 'tasks' not in data:
            # Empty live set and no legacy blob copy: give readers the
            # shape's default so direct indexing (state['tasks']) keeps
            # working, exactly as the extracted sections do on an empty
            # rowed section.
            data['tasks'] = {}
        return
    data['tasks'] = {**(data.get('tasks') or {}), **copy.deepcopy(rows)}


def _reconcile_task_live(conn, live):
    """Diff the live (non-terminal) task set into task_live rows inside the
    caller's transaction: upsert new/changed tasks, delete tasks that left
    the live set (they moved to the archive in the same save). Returns True
    when the table is authoritative -- the caller may drop 'tasks' from the
    blob view; False when the table write failed, so the blob keeps carrying
    the section (never lose data, same contract as the other slices)."""
    with _TASK_LIVE_LOCK:
        cached = _task_live_load_locked()
        broken = _TASK_LIVE_CACHE['broken']
    if broken:
        # The load failed (table missing in a legacy schema, or the DB was
        # briefly busy): never claim authority, and never treat the empty
        # diff below as a healthy no-op -- force the next save to re-probe
        # the table instead.
        _TASK_LIVE_CACHE['loaded'] = False
        return False
    changed = {tid: t for tid, t in live.items() if cached.get(tid) != t}
    deleted = [tid for tid in cached if tid not in live]
    if not changed and not deleted:
        return True
    now = time.time()
    try:
        # execute_batch, not per-row execute: on Postgres every .execute
        # pays 3 network round trips (SAVEPOINT + statement + RELEASE), so
        # a first-time migration of the live set (~320 rows) spent ~1
        # minute inside one transaction. A batched page is one round trip.
        if changed:
            _batch(conn,
                'INSERT INTO task_live (id, blob, updated_at) '
                'VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET '
                'blob = excluded.blob, updated_at = excluded.updated_at',
                [(tid, json.dumps(t), now) for tid, t in changed.items()])
        if deleted:
            _batch(conn, 'DELETE FROM task_live WHERE id = ?',
                               [(tid,) for tid in deleted])
    except sqlite3.OperationalError:
        return False
    with _TASK_LIVE_LOCK:
        cache = _task_live_load_locked()
        for tid in deleted:
            cache.pop(tid, None)
        cache.update(changed)
    return True


def _invalidate_row_caches():
    # The row reconciles update their in-process caches INSIDE the caller's
    # transaction (same pattern as _reconcile_extracted_sections since
    # 2026-11-01), so a rollback after the reconcile phase leaves a cache
    # claiming rows the DB never committed. The retry loop then re-diffs
    # against that cache, sees "no changes needed", and the blob drop in the
    # same retry commits -- the section would silently regress to stale rows
    # on the next restart. Invalidate instead: the next load re-reads the
    # committed rows, so every later diff compares against the truth.
    _TASK_LIVE_CACHE['loaded'] = False
    _TASK_ARCHIVE_CACHE['loaded'] = False
    for cache in _EXTRACTED_CACHE.values():
        cache['loaded'] = False


@contextlib.contextmanager
def _save_txn():
    # _db() with a rollback-on-failure guarantee for the row caches: the
    # inner _db() rolls the transaction back FIRST (its own with-block), and
    # only then does the except invalidate the caches -- so the invalidation
    # can never claim rows over a still-open transaction.
    try:
        with _db() as conn:
            yield conn
    except Exception:
        _invalidate_row_caches()
        raise


# --- Scale slices: high-cardinality sections leave the whole blob ---------
#
# The task_archive pattern, applied to the three sections that scale with
# headcount/history and mutate constantly: state['agents'] (per-agent runtime
# rewritten by every tick), state['agentRoster'] (metadata list, order
# significant), state['playerInbox'] (append-mostly, unbounded). Each lives in
# its own per-row table; a save upserts only rows that actually changed and
# the blob holds none of the three. get_state_from_db merges the rows back in
# so every existing reader keeps its exact shape.
#
# Authority rule (mirrors task_archive's live-wins merge, inverted): once a
# section's table holds ANY rows, the table is authoritative and any legacy
# blob copy is ignored. The first reconciling save writes the full section to
# rows and drops the blob key in the same transaction, so a reader never sees
# both carrying different data: before that save the table is empty (blob
# legacy copy stands), after it the blob has no key. A reconcile failure keeps
# the key in the blob -- a table that cannot be written must never silently
# swallow its section.
EXTRACTED_SECTIONS = (
    # (state key, table name, shape): dict sections key rows by entry id;
    # list sections order rows by seq (list index) with id as tiebreaker.
    # A 'sim:' prefix marks a section nested under state['sim'] (the key
    # after the colon); the blob keeps sim's OTHER keys, and the nested
    # strip in save_state_to_db only touches a detached blob view.
    ('agents', 'live_agent', 'dict'),
    ('agentRoster', 'roster_agent', 'list'),
    ('playerInbox', 'inbox_message', 'list'),
    # The tick's per-agent spatial/activity snapshot: rebuilt every tick,
    # ~200 bytes x headcount, and persisted on EVERY save -- at 1,000 agents
    # that alone would re-serialize the whole roster into the blob each
    # time. Row-extracted, a save writes only the agents whose snapshot
    # actually changed (walkers move; working agents sit still).
    ('sim:agents', 'sim_agent_snapshot', 'dict'),
    # Round 2 (2026-11-01): the sections that dominated what remained of
    # the blob -- growthPlans alone was 1.7MB of 4.4MB, and
    # completedDeliverables / helpSignals grow without bound. memoryLedger
    # stays in the blob: its entries carry no stable id, so the rower
    # would fail closed on every save (harmless, but no win).
    ('growthPlans', 'growth_plan', 'dict-lists'),
    # shape notes: 'dict' rows are keyed by entry id (values must be dicts);
    # 'dict-lists' rows are keyed by the dict key with the entry's LIST as
    # the row blob (growthPlans maps agent id -> [plan revisions]);
    # 'dict-scalar' rows are keyed by the dict key with the entry's SCALAR
    # value as the row blob (a notify timestamp, a replan counter);
    # 'list' rows keep order via seq and require every entry to carry an id;
    # 'list-seq' rows keep order via seq and use the POSITION as the row
    # identity (any JSON entry; a mid-list removal shifts and rewrites the
    # tail); 'list-ts' rows use str(entry['ts']) as the row identity
    # (append-only entries with unique timestamps, e.g. memoryLedger).
    ('helpSignals', 'help_signal', 'list'),
    ('issues', 'tracked_issue', 'dict'),
    ('wakeQueue', 'wake_entry', 'list'),
    ('backlogRequests', 'backlog_request', 'list'),
    ('completedDeliverables', 'completed_deliverable', 'list'),
    # Round 3 (2026-11-27): the bookkeeping dicts. These mutate one key at
    # a time (a mail sent, a failure notified, a fire recorded) but were
    # re-serialized into the blob on EVERY save -- together ~820KB of a
    # 3.4MB blob at a 142-agent tank. firedAgents / storyCostTracking
    # values are dicts (the existing 'dict' shape applies), _feedback
    # values are per-agent text lists ('dict-lists'), and the five notify/
    # counter dicts are scalar maps measured as int-only ('dict-scalar',
    # new shape: the row blob is the scalar itself). memoryLedger stays in
    # the blob: its entries carry no stable id, so the rower would fail
    # closed on every save (harmless, but no win).
    ('firedAgents', 'fired_agent', 'dict'),
    ('storyCostTracking', 'story_cost_tracking', 'dict'),
    ('_feedback', 'feedback_note', 'dict-lists'),
    ('_cardFailureNotified', 'card_failure_notified', 'dict-scalar'),
    ('_lastEmailAt', 'last_email_at', 'dict-scalar'),
    ('_repairLoopNotified', 'repair_loop_notified', 'dict-scalar'),
    ('_staleWorkReplans', 'stale_work_replan', 'dict-scalar'),
    ('_patternSuppressedNotified', 'pattern_suppressed_notified', 'dict-scalar'),
    # Round 4 (2026-11-27): what remained of the blob after stage 2
    # (~527KB of a 544KB blob; the blob drops to a tail of small
    # bookkeeping keys). memoryLedger rows by its unique per-entry ts
    # ('list-ts'); the no-id lists row by POSITION ('list-seq': identity
    # is the entry's index, so a mid-list removal rewrites the tail --
    # workQueue shifts constantly but only ~28 cards, while appends, the
    # common case, write one row); the id-carrying lists keep 'list';
    # everything else uses the existing dict shapes.
    ('memoryLedger', 'memory_ledger', 'list-ts'),
    ('workQueue', 'work_queue', 'list-seq'),
    ('rejectLedger', 'reject_ledger', 'list-seq'),
    ('_repairFailureLog', 'repair_failure_log', 'list-seq'),
    ('_abandonedCards', 'abandoned_card', 'list-seq'),
    ('_quarantineLog', 'quarantine_log', 'list-seq'),
    ('_usedNames', 'used_name', 'list-seq'),
    ('_simPauseWindows', 'sim_pause_window', 'list-seq'),
    ('wiki', 'wiki_section', 'dict'),
    # The agent forum (2026-12-27): 'threads' is the only child (a dict of
    # thread records) -- same coarse blob-row shape the wiki section uses.
    ('forum', 'forum_section', 'dict'),
    ('_replanCappedLoggedAt', 'replan_capped_logged_at', 'dict-scalar'),
    ('agentFailureMemory', 'agent_failure_memory', 'dict'),
    ('teamLessons', 'team_lesson', 'dict'),
    ('scheduledItems', 'scheduled_item', 'list'),
    ('workflowTemplates', 'workflow_template', 'dict'),
    ('templates', 'agent_template', 'dict'),
    ('teams', 'team', 'list'),
    ('programs', 'work_program', 'list'),
    ('_patternFixState', 'pattern_fix_state', 'dict'),
    ('_avatarTaskAt', 'avatar_task_at', 'dict-scalar'),
)
_EXTRACTED_LOCK = threading.Lock()
_EXTRACTED_CACHE = {key: {'db': None, 'loaded': False, 'rows': {}}
                    for key, _table, _shape in EXTRACTED_SECTIONS}


def _extracted_rows_load_locked(table, cache):
    # Per-DB cache keyed like _TASK_ARCHIVE_CACHE so a test that repoints
    # DB_PATH never reads another database's rows. An absent table (test
    # schema predating the split) is an empty row set, never an error: the
    # blob copy keeps standing and the first save recreates the table.
    if cache['loaded'] and cache['db'] == DB_PATH:
        return cache['rows']
    _extracted_sections_bulk_load_locked()
    return cache['rows']


def _extracted_cache_fill(key, rows):
    cache = _EXTRACTED_CACHE[key]
    cache['rows'] = rows
    cache['db'] = DB_PATH
    cache['loaded'] = True


def _extracted_sections_bulk_load_locked():
    # ONE _db() + one UNION ALL for every section table. A cold read used
    # to open one connection per section: ~0.55s each on the 60ms link
    # (a 3-round-trip prime that never stuck + the savepointed SELECT +
    # the commit), ~15s just to cold-load 28 sections. Every table shares
    # the same (id, seq, blob) shape, so a single statement carries them
    # all in one round trip.
    try:
        with _db() as conn:
            sql = ' UNION ALL '.join(
                f"SELECT {key!r} AS sk, id, seq, blob FROM {table}"
                for key, table, _shape in EXTRACTED_SECTIONS)
            found = {}
            for sk, rid, seq, blob in conn.execute(sql):
                found.setdefault(sk, {})[rid] = (int(seq), json.loads(blob))
        for key, _table, _shape in EXTRACTED_SECTIONS:
            _extracted_cache_fill(key, found.get(key, {}))
        return
    except sqlite3.OperationalError:
        pass
    # A schema missing one table (test fixtures predating a split, or a
    # mid-restart schema) fails the UNION wholesale. The historical
    # per-table loads tolerate absence individually, so fall back to
    # exactly those; empty results still fill the cache so the bulk path
    # never re-runs.
    for key, table, _shape in EXTRACTED_SECTIONS:
        rows = {}
        try:
            with _db() as conn:
                for rid, seq, blob in conn.execute(
                        f'SELECT id, seq, blob FROM {table}'):
                    rows[rid] = (int(seq), json.loads(blob))
        except sqlite3.OperationalError:
            rows = {}
        _extracted_cache_fill(key, rows)


def _merge_extracted_sections(data):
    # Always deep-copy, never alias: unlike the task archive (whose alias
    # mode is load-bearing for reader perf), these sections are read by
    # callers that heal/mutate them in place (190's identity heal runs on
    # every read), and an aliased cache entry would swallow those mutations
    # at the next diff -- silent data loss. The sections are small; the
    # scaling win this slice exists for is on the WRITE path.
    for key, table, shape in EXTRACTED_SECTIONS:
        with _EXTRACTED_LOCK:
            rows = _extracted_rows_load_locked(table, _EXTRACTED_CACHE[key])
        if not rows:
            # An emptied (or never-populated) rowed section leaves no rows.
            # The whole-blob replace used to keep `[]`/`{}` in place for an
            # empty section; give readers the shape's default when neither
            # the rows nor a legacy blob copy carries the key, so direct
            # indexing (`state['backlogRequests']`) keeps working. A blob
            # copy always wins (legacy authority rule).
            if key.startswith('sim:'):
                if isinstance(data.get('sim'), dict) \
                        and key[4:] not in data['sim']:
                    data['sim'][key[4:]] = \
                        [] if shape.startswith('list') else {}
            elif key not in data:
                data[key] = [] if shape.startswith('list') else {}
            continue
        if shape.startswith('list'):
            merged = [obj for _rid, (_seq, obj)
                      in sorted(rows.items(), key=lambda kv: (kv[1][0], kv[0]))]
        else:
            merged = {rid: obj for rid, (_seq, obj) in rows.items()}
        merged = copy.deepcopy(merged)
        if key.startswith('sim:'):
            sim = data.get('sim')
            if not isinstance(sim, dict):
                sim = data['sim'] = {}
            sim[key[4:]] = merged
        else:
            data[key] = merged


def _reconcile_extracted_sections(conn, data):
    """Diff the three sections against their row tables inside the caller's
    transaction: upsert new/changed rows, delete removed ones. Returns the
    section keys that may be dropped from the blob (reconcile succeeded); a
    section that cannot be rowed (absent from the state, not a list/dict,
    entries without ids or, for dict-scalar, non-scalar values or, for
    list-ts, entries without ts, or duplicate row identities) or whose
    table write fails keeps its blob copy --
    never lose data. An ABSENT key means the saved state has no such section:
    the blob write it accompanies is a full replace (every writer passes the
    whole state), so absent rows are DELETED exactly as the blob replace would
    drop the key -- an empty section and a missing section are the same
    thing. A section that cannot be rowed keeps its blob copy untouched."""
    ok, now = [], time.time()
    for key, table, shape in EXTRACTED_SECTIONS:
        with _EXTRACTED_LOCK:
            cache = _EXTRACTED_CACHE[key]
            rows = _extracted_rows_load_locked(table, cache)
        if key.startswith('sim:'):
            sim = data.get('sim')
            entries = sim.get(key[4:]) if isinstance(sim, dict) else None
        else:
            entries = data.get(key)
        if entries is None:
            # Absent key in a full-state save == the section is empty: clear
            # the rows exactly as the blob replace drops the key.
            desired = {}
            unrowable = False
        elif not isinstance(entries, (list, dict)) or (
                shape.startswith('list')
                and not isinstance(entries, list)) or (
                shape in ('dict', 'dict-lists', 'dict-scalar')
                and not isinstance(entries, dict)):
            # Present but unrowable (fail-closed): the blob keeps its copy,
            # the rows stay -- no information is lost either way.
            if rows:
                ok.append(key)
            continue
        else:
            desired = {}
            unrowable = False
            if shape in ('dict', 'dict-lists', 'dict-scalar'):
                for rid, entry in entries.items():
                    if (not isinstance(rid, str) or not rid
                            or (shape == 'dict'
                                and not isinstance(entry, dict))
                            or (shape == 'dict-scalar'
                                and not isinstance(
                                    entry, (bool, int, float, str))
                                and entry is not None)):
                        unrowable = True
                        break
                    desired[rid] = (0, entry)
            else:
                for seq, entry in enumerate(entries):
                    if shape == 'list-seq':
                        # Position IS the identity: any JSON entry rows.
                        rid = str(seq)
                    elif shape == 'list-ts':
                        if not isinstance(entry, dict) or not entry.get('ts'):
                            unrowable = True
                            break
                        rid = str(entry['ts'])
                    elif not isinstance(entry, dict) or not entry.get('id'):
                        unrowable = True
                        break
                    else:
                        rid = str(entry['id'])
                    desired[rid] = (seq, entry)
            if not unrowable and len(desired) != len(entries):
                # Duplicate row identities (two entries carrying the same id
                # or ts) would silently collapse into one row -- fail closed
                # instead of losing entries.
                unrowable = True
        if unrowable:
            continue
        changed = {rid: (seq, obj) for rid, (seq, obj) in desired.items()
                   if rows.get(rid) != (seq, obj)}
        deleted = [rid for rid in rows if rid not in desired]
        try:
            # execute_batch, not per-row execute: on Postgres every .execute
            # pays 3 network round trips (SAVEPOINT + statement + RELEASE),
            # so the FIRST migration of a big section (~4,400 bookkeeping
            # rows) took ~15 minutes inside one transaction, holding row
            # locks until every other writer timed out (caught 2026-11-27,
            # minutes after deploy). A batched page is one round trip.
            if changed:
                _batch(conn,
                    f'INSERT INTO {table} (id, seq, blob, updated_at) '
                    f'VALUES (?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET '
                    f'seq = excluded.seq, blob = excluded.blob, '
                    f'updated_at = excluded.updated_at',
                    [(rid, seq, json.dumps(obj), now)
                     for rid, (seq, obj) in changed.items()])
            if deleted:
                _batch(conn, f'DELETE FROM {table} WHERE id = ?',
                                   [(rid,) for rid in deleted])
        except sqlite3.OperationalError:
            continue
        # Cache snapshots, never live references (2026-12-01): `desired`
        # values alias the caller's state, so caching them as-is meant any
        # later IN-PLACE mutation (a mint's lastRunAtMs stamp, an operator
        # PATCH via item.update) mutated the cached copy too -- the next
        # diff then compared the object against itself and stayed silent
        # forever. One write per process per entry, all subsequent changes
        # lost until a restart rebuilt the cache from the rows (observed
        # 2026-12-01: scheduled_item froze 15:29-19:16 across a restart;
        # task_live/task_archive dodge this only because their entries are
        # compacted/replaced rather than mutated in place). Same contract as
        # the read path: _merge_extracted_sections deep-copies for exactly
        # this reason ("an aliased cache entry would swallow those
        # mutations at the next diff -- silent data loss").
        with _EXTRACTED_LOCK:
            cache['rows'] = {
                **{rid: (seq, copy.deepcopy(obj))
                   for rid, (seq, obj) in rows.items() if rid not in deleted},
                **{rid: (seq, copy.deepcopy(obj))
                   for rid, (seq, obj) in changed.items()},
            }
            cache['db'] = DB_PATH
            cache['loaded'] = True
        ok.append(key)
    return ok


_DIR_SYNC_LOCK = threading.Lock()


def _save_phase(data, name):
    """Save-path breadcrumb (2026-11-02): two same-day tank freezes wedged
    with the tick breadcrumb at 'done' -- i.e. inside this save. Stamp the
    finer steps onto the same _tickPhase channel so the next freeze names
    the exact step. Best-effort; never breaks the save."""
    try:
        data['_tickPhase'] = {'phase': name, 'at': round(time.time(), 3),
                              'tick': int((data.get('sim') or {}).get('tick') or 0)}
    except Exception:
        pass


# Batched state persistence (2026-11-05): the request path stopped paying
# the full read-modify-write on every mutation. get_state_from_db serves a
# shared cached object; save_state_to_db queues the mutated state and a
# background saver persists at most one snapshot per coalescing window.
# Request latency drops from seconds (5.6 MB blob over the Tailscale DB
# link, serialized behind _STATE_LOCK) to milliseconds; the durability
# window grows to the coalescing window (default 3s), which the sim's own
# cadence and the client's 5s autosave make immaterial in practice.
_SAVE_COALESCE_S = 3.0
# Max time a continuously-refreshed pending queue may wait before the worker
# must persist anyway. The coalesce window above only closes when the queue
# goes quiet: every _queue_state_save resets 'at', so a caller that queues
# faster than _SAVE_COALESCE_S starves the saver forever. The north village's
# idle sim tick queues a fresh snapshot every ~1s, so once its engine stopped
# making model calls (budget critical, 2026-11-08 04:01) every pass queued
# inside the window, kv_state never updated again, and the whole village ran
# on stale state until the restart (2026-11-10 diagnosis). This cap bounds
# the durability window regardless of queue cadence.
_SAVE_MAX_PENDING_S = 10.0
_SAVE_PENDING: dict = {'snapshot': None, 'at': 0.0}
_SAVE_EVENT = threading.Event()
_SAVE_WORKER: list = []
# Failed-save retry bookkeeping, keyed by snapshot OBJECT IDENTITY and never
# stored inside the snapshot itself, so retry state can never leak into the
# saved blob (2026-11-07 zombie-retry fix).
_SAVE_RETRY_COUNTS: dict = {}
_STATE_READ_CACHE: dict = {'obj': None}
# 'none'-merge readers (roster lookups, sandbox-id remaps, archive checks)
# share ONE cached merged object keyed on the save revision. Before
# 2026-11-16 every 'none' reader re-fetched the whole kv blob and re-ran
# _merge_extracted_sections (with its defensive deepcopy) -- the work
# pipeline fires dozens of these per save window (every screenshot poll
# remaps its sandbox id), and that churn is what sawtoothed the VM tank's
# RSS into the cgroup kill. Readers MUST NOT mutate the shared object;
# a mutating caller needs 'copy'.
_NONE_READ_CACHE: dict = {'rev': -1, 'obj': None}
_STATE_SAVE_REV: list = [0]
_SAVE_FLUSHED = threading.Event()


def _state_io_test_mode():
    """True when state I/O must behave exactly like the pre-batching code:
    synchronous saves, no read cache. Every pytest run and any explicit
    force-sqlite process gets the deterministic path."""
    try:
        import db_backend as _dbm
        return _dbm._test_sandboxed()
    except Exception:
        return False


def _queue_state_save(data):
    """Record the newest state snapshot and wake the saver. Called instead
    of the synchronous save on the request/tick paths in production. The
    snapshot is a TOP-LEVEL copy taken at queue time: later nested mutations
    may still be visible to the saver's serialize (harmless -- a serialize
    race raises, the saver re-queues, and the NEXT snapshot persists), and
    a newer queue always supersedes an older one."""
    _SAVE_PENDING['snapshot'] = dict(data)
    _SAVE_PENDING['at'] = time.time()
    _STATE_READ_CACHE['obj'] = data
    _SAVE_EVENT.set()


def _flush_pending_save(timeout=20.0):
    """Persist whatever is queued right now (shutdown path)."""
    snap = _SAVE_PENDING.get('snapshot')
    if snap is None or _SAVE_FLUSHED.is_set():
        return
    _SAVE_FLUSHED.set()
    try:
        _save_state_to_db_sync(snap)
    except Exception as e:
        print(f'[state-save] shutdown flush failed: {e}', flush=True)


def _save_snapshot_with_retry(snap):
    """Persist one snapshot with fast in-worker retries for transient
    serialize races, falling back to the re-queue cycle on repeated failure.

    The snapshot's nested structures are shared with the live state, so a sim
    thread mid-mutation can break a json walk (RuntimeError: dictionary
    changed size during iteration) or a task lookup (KeyError). Each retry
    re-reads the live structures a beat later, which is usually settled --
    far faster convergence than throwing the whole snapshot back into the 5s
    coalesce cycle (2026-11-08: 458 re-queues in a day). Returns True when the
    snapshot persisted; on failure it runs the re-queue/drop logic itself
    (newest-snapshot-wins, max three attempts per object) and returns False.
    """
    saved = False
    race_error = None
    for _attempt in range(3):
        try:
            _save_state_to_db_sync(snap)
            _SAVE_RETRY_COUNTS.clear()
            saved = True
            break
        except (RuntimeError, KeyError) as _race:
            race_error = _race
            time.sleep(0.1 * (_attempt + 1))
        except Exception as _fatal:
            race_error = _fatal
            break  # not a transient race: re-queue immediately
    if saved:
        return True
    e = race_error
    print(f'[state-save] coalesced save failed, re-queued: '
          f'{type(e).__name__}: {e}', flush=True)
    if _SAVE_PENDING.get('snapshot') is None:
        # Only retry a snapshot that is still the newest one, and never the
        # same object more than three times: a snapshot that keeps failing
        # (e.g. its nested structures raced the sim thread into an
        # unserializable shape) must yield to the next fresh snapshot instead
        # of wedging persistence on a zombie retry loop -- observed
        # 2026-11-07 when the same stamped snapshot was re-queued for many
        # minutes. Tracked by object identity OUTSIDE the snapshot, so no
        # retry bookkeeping ever leaks into the saved blob.
        attempts = _SAVE_RETRY_COUNTS.get(id(snap), 0) + 1
        _SAVE_RETRY_COUNTS[id(snap)] = attempts
        if attempts <= 3:
            _SAVE_PENDING['snapshot'] = snap
            _SAVE_PENDING['at'] = time.time() - _SAVE_COALESCE_S
        else:
            _SAVE_RETRY_COUNTS.pop(id(snap), None)
            print(f'[state-save] dropping snapshot after {attempts} '
                  f'failed attempts; the next queued save carries '
                  f'the newer state', flush=True)
    return False


def _save_worker_loop():
    # Coalescing saver: sleep through the quiet tail of a burst, then persist
    # the newest snapshot once. A failed serialize/save keeps its payload and
    # retries after a short backoff -- the tank never loses a queued mutation
    # to a transient race. pending_since tracks how long the queue has been
    # continuously non-empty (every queue resets 'at', so 'age' alone can
    # stay under the coalesce window forever); past _SAVE_MAX_PENDING_S the
    # worker persists anyway (2026-11-10 north starvation fix).
    pending_since = None
    while True:
        _SAVE_EVENT.wait(timeout=0.5)
        _SAVE_EVENT.clear()
        snap = _SAVE_PENDING.get('snapshot')
        if snap is None:
            pending_since = None
            continue
        now = time.time()
        if pending_since is None:
            pending_since = now
        age = now - float(_SAVE_PENDING.get('at') or 0)
        if (age < _SAVE_COALESCE_S
                and now - pending_since < _SAVE_MAX_PENDING_S
                and not _SAVE_FLUSHED.is_set()):
            continue
        pending_since = None
        _SAVE_PENDING['snapshot'] = None
        saved = _save_snapshot_with_retry(snap)
        if not saved:
            # _save_snapshot_with_retry already printed the failure and
            # re-queued (or dropped) the snapshot, keyed by object identity
            # OUTSIDE the snapshot so no retry bookkeeping leaks into the
            # saved blob (zombie-retry fix 2026-11-07). This worker only
            # wakes the event and backs off: a retry loop HERE would die on
            # the next failed save -- the pre-fix copy of this block
            # referenced a name that only exists inside the helper
            # (NameError -> silent saver death, the 2026-11-08 north
            # freeze) -- and a hot retry would spin instead of yielding to
            # the next fresh snapshot.
            _SAVE_EVENT.set()
            time.sleep(5.0)


def _ensure_save_worker():
    _ensure_state_lock_watchdog()
    if _SAVE_WORKER:
        return
    t = threading.Thread(target=_save_worker_loop, name='state-save-worker',
                         daemon=True)
    _SAVE_WORKER.append(t)
    t.start()
    import atexit as _atexit
    _atexit.register(_flush_pending_save)


def save_state_to_db(data):
    """The single write facade for the state blob.

    Server callers hold the lock via _state_begin/@_state_writer and call this
    once; the async worker persists the EXTRACTED_SECTIONS tables by diff.
    Out-of-process callers must use _save_state_to_db_sync in an offline
    process instead: a direct write to the DB is invisible to a running server
    until restart, because both the whole-blob read cache and the extracted-
    section cache load once and are never re-read (cache['loaded']). Never
    write a section table directly while the server is live.
    """
    # Production: queue and return. The caller's lock (held via
    # _state_begin) is released by the @_state_writer wrapper's
    # _state_abort, exactly as before -- only the DB I/O left the request
    # path. Tests and sandboxed processes keep the synchronous path so
    # write-then-read fixtures stay deterministic.
    if _state_io_test_mode():
        return _save_state_to_db_sync(data)
    _ensure_save_worker()
    _queue_state_save(data)


def _save_state_to_db_sync(data):
    # Any persisted save changes the persisted view: drop the shared
    # 'none'-merge cache so the next 'none' reader rebuilds from the new blob.
    _STATE_SAVE_REV[0] += 1
    # Pass 1 completion recovery: a stale whole-state save must not erase a
    # newer player recovery decision. Only tasks with newer intervention
    # history are protected; ordinary saves pass through unchanged.
    import server.state_updates as state_updates
    _save_phase(data, 'save_read_current')
    with _db() as conn:
        row = conn.execute('SELECT blob FROM kv_state WHERE id = 1').fetchone()
        if row:
            current = json.loads(row[0])
            # Archived done tasks are not in the blob. Include them so a stale
            # save cannot resurrect a completed task as live work.
            archived = _archived_tasks()
            if archived:
                # No deepcopy: `current` is a freshly-parsed json.loads
                # result with no shared references to protect, and
                # preserve_guidance copies whatever it lifts out of
                # `current` rather than mutating it. The deepcopy of the
                # whole live blob (412k copy calls, ~1.2s measured) ran on
                # EVERY save and was the largest GIL hog in the tick
                # thread -- the merged archived dicts alias the archive
                # cache, but this path only reads them.
                # task_live (2026-11-27): the persisted blob no longer
                # carries the live working set, so the "current" view
                # preserve_guidance compares against must merge the
                # task_live rows too -- otherwise a stale whole-state save
                # could erase a newer recovery decision on a LIVE task,
                # which is the exact case this guard exists for. Legacy
                # blob copy last (it wins while the migration is
                # incomplete, same authority ordering as the reads).
                current['tasks'] = {**archived, **_task_live_rows_snapshot(),
                                    **(current.get('tasks') or {})}
            data = state_updates.preserve_guidance(current, data)
    # Training capture (opt-in): link task outcomes to recorded
    # interactions whenever the sim state is committed.
    _save_phase(data, 'save_training_capture')
    training_capture.sync_outcomes(data)
    try:
        # Split completed tasks out of the blob: the archive table holds every
        # done task (upserted only when new/changed), and the blob holds only
        # the live tasks. state['tasks'] itself is left untouched -- this is a
        # view for the write, not a mutation of the caller's state.
        # The queued snapshot is a TOP-LEVEL copy only: the sim thread keeps
        # mutating the nested dicts while this worker walks them. Iterate over
        # LIST snapshots everywhere here and never re-index `tasks` by an id
        # computed earlier -- both produced intermittent save failures
        # ("dictionary changed size during iteration", KeyError 'task-19824')
        # that re-queued the same poisoned snapshot and stalled persistence
        # for minutes at a time (caught 2026-11-07).
        tasks = data.get('tasks') or {}
        task_items = list(tasks.items())
        # Compact BEFORE the compare-then-upsert: the archive cache holds the
        # compacted form, so an unchanged terminal task compares equal and
        # never rewrites its row (a post-upsert compaction would instead
        # differ from its row every save and churn the archive table).
        done = {tid: _compact_archived_task(t) for tid, t in task_items
                if _is_archived_task(t)}
        # A surviving task may still point at a terminal one -- a repair child
        # mid-flight references its failed parent. Never archive a task a
        # surviving task references, or the child's completion lookup loses
        # its parent and the chain dead-ends. The blob filter below must use
        # this SAME final set, or a guarded task would be dropped from the
        # blob without ever having been archived (silent data loss).
        live = [(tid, t) for tid, t in task_items if tid not in done]
        referenced = set()
        for _tid, t in live:
            for field in ('reviewOf', 'rootStoryId', 'investigationOf',
                          'dependsOn', 'adversarialTaskId'):
                value = t.get(field)
                if isinstance(value, str) and value:
                    referenced.add(value)
                elif isinstance(value, (list, tuple)):
                    referenced.update(v for v in value if isinstance(v, str))
        if referenced:
            done = {tid: t for tid, t in done.items() if tid not in referenced}
        _save_phase(data, 'save_archive_reconcile')
        archived_ok = _reconcile_task_archive(done) if done else True
        # The live set: everything not handed to the archive, INCLUDING
        # reference-guarded terminal cards (a repair child mid-flight
        # references its failed parent; the child's completion lookup must
        # find it). With task_live authoritative, the guarded card lives in
        # task_live rows until the chain clears, then graduates to the
        # archive -- same visibility on read, smaller blob either way.
        live = {tid: t for tid, t in task_items if tid not in done}
        if done and archived_ok:
            blob = {**data, 'tasks': dict(live)}
        else:
            # Nothing to archive, or the archive table is unavailable -- keep
            # every task in the blob so nothing is ever lost.
            blob = data
        _save_phase(data, 'save_blob_write')
        # A failure inside this transaction (kv_state insert, checksum write,
        # a raise between phases) rolls the whole transaction back -- but the
        # row reconciles already updated their caches. _save_txn invalidates
        # them on the way out so the retry diffs against committed rows.
        with _save_txn() as conn:
            # Scale slices: reconcile the extracted sections (roster, live
            # agents, player inbox) in the SAME transaction as the blob write,
            # then drop the reconciled keys from the blob. A crash before this
            # transaction leaves the blob carrying the legacy copies with an
            # empty row table; a crash after it leaves rows authoritative with
            # no blob copy. Either state reads correctly.
            _save_phase(data, 'save_extracted_sections')
            extracted_ok = _reconcile_extracted_sections(conn, data)
            _save_phase(data, 'save_live_tasks')
            # Same transaction, same authority rule: on success the blob view
            # drops 'tasks' entirely; on failure the blob keeps carrying the
            # tasks so nothing is lost.
            live_ok = _reconcile_task_live(conn, live)
            if live_ok:
                blob = {k: v for k, v in blob.items() if k != 'tasks'}
            _save_phase(data, 'save_blob_serialize')
            # Truthful freeze breadcrumb: the blob view was built at the
            # save_archive_reconcile stamp, so the committed blob froze its
            # _tickPhase at that phase forever and every boot-pass freeze
            # row named a phase the save had long passed (every
            # tick_froze_at_phase row read 'save_archive_reconcile' even
            # when the wedge was elsewhere). Sync the snapshot's CURRENT
            # stamp into the blob view right before serialization so the
            # committed stamp names the real last save phase and heldForS
            # measures the true gap since the last checkpoint.
            blob['_tickPhase'] = data['_tickPhase']
            if extracted_ok:
                blob = {k: v for k, v in blob.items() if k not in extracted_ok}
                for nkey in extracted_ok:
                    # Nested sections ('sim:agents'): strip the leaf from the
                    # BLOB VIEW only. This runs after the dict comprehension
                    # above detached `blob` from the caller's state, so the
                    # live in-memory snapshot is untouched.
                    if nkey.startswith('sim:'):
                        sim_blob = blob.get('sim')
                        if isinstance(sim_blob, dict) and nkey[4:] in sim_blob:
                            blob['sim'] = {k: v for k, v in sim_blob.items()
                                           if k != nkey[4:]}
            _save_phase(data, 'save_insert')
            # The blob VIEW is detached from the caller's state at the top
            # level, but its nested values are still shared with the live
            # state the sim thread mutates. json.dumps walking them can hit
            # "dictionary changed size during iteration"; a tiny bounded
            # retry rides out the transient resize (the sim's writes are
            # short), and a snapshot serialize NEVER fails the whole save
            # pass -- caught 2026-11-07 after minutes-long save stalls.
            blob_text = None
            for attempt in range(4):
                try:
                    blob_text = json.dumps(blob)
                    break
                except RuntimeError as _ser:
                    if attempt == 3 or 'changed size during iteration' \
                            not in str(_ser):
                        raise
                    time.sleep(0.05 * (attempt + 1))
            conn.execute(
                'INSERT INTO kv_state (id, blob, updated_at) VALUES (1, ?, ?) '
                'ON CONFLICT(id) DO UPDATE SET blob = excluded.blob, updated_at = excluded.updated_at',
                (blob_text, time.time()),
            )
            # Integrity pair (015): the checksum row must commit atomically
            # with the blob it covers. Reuse the serialized text -- a second
            # json.dumps walk of the same shared structures would race the
            # sim thread again and could disagree with the stored blob.
            _save_phase(data, 'save_checksum')
            _state_checksum_write(conn, blob_text)
        _save_phase(data, 'save_committed')
        # The per-agent mirror (agent.json/AGENTS.md/MEMORY.md/conversations)
        # runs OFF the tick thread (2026-11-02): it was the pass tail, and the
        # tick breadcrumb kept freezing at/after save_committed -- minutes-long
        # or hung mirror work held _PASS_LOCK and stopped the whole tank while
        # contributing no tick. The mirror only WRITES files from the saved
        # snapshot (never mutates state), so it is safe concurrently; a
        # non-blocking lock keeps at most one mirror run at a time and skips
        # when one is already running (the throttle fingerprint re-fires the
        # next tick anyway).
        try:
            import threading as _threading
            if _DIR_SYNC_LOCK.acquire(blocking=False):
                def _run_mirror():
                    try:
                        sync_agent_directories(data, throttle=True)
                    except Exception as e:
                        print(f'[agent-dirs] sync failed: {e}', flush=True)
                    finally:
                        _DIR_SYNC_LOCK.release()
                _threading.Thread(target=_run_mirror, name='agent-dir-sync',
                                  daemon=True).start()
        except Exception as e:
            print(f'[agent-dirs] spawn failed: {e}', flush=True)
    finally:
        # If this thread is inside a state transaction (see _state_begin /
        # _state_writer), the save is the commit point: release the blob lock so
        # the next writer can proceed. Non-transaction saves (boot, backfills)
        # never hold it, so this is a no-op for them.
        if getattr(_state_txn, 'held', False):
            _state_txn.held = False
            _state_txn.saved = True
            _STATE_LOCK.release()
            _state_lock_owner_clear()


# ---------------------------------------------------------------------------
# Whole-blob read-modify-write serialization.
#
# The entire kv_state blob is read, mutated, and written back as one unit by
# MANY writers: the continuous sim tick (sim.py `_sim_loop_pass`), the email
# drain thread, and every state-mutating HTTP handler. Two of those doing an
# unlocked get->mutate->save concurrently means the LAST save silently
# clobbers the other's changes (client data loss). SQLite serializes the final
# write, but not the read-modify-write that precedes it, so that alone doesn't
# help. A single reentrant lock held across the whole get->mutate->save span
# serializes them.
#
# Writers opt in via `_state_begin()` (acquire + read) instead of
# `get_state_from_db()`, and `save_state_to_db` is the commit point (release).
# The `@_state_writer` decorator guarantees the lock is released even on an
# early return or an exception (its finally calls _state_abort), so a leak --
# which would freeze the sim tick forever -- is impossible.
# ---------------------------------------------------------------------------
_STATE_LOCK = threading.RLock()
_state_txn = threading.local()


_STATE_LOCK_TIMEOUT_S = 120
# Lock-owner forensics: threading.Lock has no owner, so a thread that dies
# between acquire and release leaves the lock forever-held with NO suspect in
# any thread dump (the 2026-11-08 22:20 freeze: every writer queued on
# _STATE_LOCK, no holder visible, tick stale > 50 min). Record who holds it;
# on timeout, if the recorded holder no longer exists, the lock is leaked --
# force-release it instead of freezing the tank behind a ghost.
# 2026-12-20: the recorded holder is the Thread OBJECT, not just its ident.
# Thread idents are recycled by the OS as threads exit and spawn; a fresh
# thread can inherit a dead holder's ident, which made the old
# enumerate-and-match check report "holder alive" behind a corpse and froze
# waiters for the full 120s anyway (live 2026-12-20, the tests/server suite
# hung at test_injection_flags after heavy TestClient thread churn).
_STATE_LOCK_OWNER = {'ident': None, 'name': '', 'at': 0.0, 'thread': None}


def _state_lock_owner_set():
    import threading as _t
    cur = _t.current_thread()
    _STATE_LOCK_OWNER['ident'] = cur.ident
    _STATE_LOCK_OWNER['name'] = cur.name
    _STATE_LOCK_OWNER['at'] = time.time()
    _STATE_LOCK_OWNER['thread'] = cur


def _state_lock_owner_clear():
    _STATE_LOCK_OWNER['ident'] = None
    _STATE_LOCK_OWNER['name'] = ''
    _STATE_LOCK_OWNER['at'] = 0.0
    _STATE_LOCK_OWNER['thread'] = None


def _state_lock_recover_leaked():
    '''If the recorded holder thread no longer exists, the lock is leaked:
    release it so the tank can proceed. Returns True when a leak was healed.
    Death is judged from the recorded Thread object's is_alive(), never from
    ident matching -- idents recycle.

    2026-12-28: a live holder can ALSO be a leak. Executor pool workers
    (_worker in concurrent/futures/thread.py) outlive their work items; a
    work item that ended while still holding _STATE_LOCK (RLock recursion
    imbalance: an inner _state_begin/abort pair released the outer hold)
    leaves the lock held by a thread parked forever at the idle
    work_queue.get -- no future work item on that thread can run, so
    nothing will ever release it (the 2026-12-28 00:29 wedge: every writer
    timed out for 40+ minutes while the recorded holder sat idle in the
    worker loop, and is_alive()==True blocked every heal). An idle pool
    worker is proven DONE, so heal it like a dead holder. An actively
    running work item (a _WorkItem.run frame on the stack) is still a real
    wedged holder and is never stolen.'''
    held_for = time.time() - float(_STATE_LOCK_OWNER.get('at') or 0)
    holder = _STATE_LOCK_OWNER.get('thread')
    if holder is not None:
        if holder.is_alive():
            if not _holder_is_idle_pool_worker(holder):
                return False   # a live wedged holder is not a leak
            print(f'[state-lock] holder thread {_STATE_LOCK_OWNER["name"]!r} '
                  f'is an IDLE pool worker that ended its work item holding '
                  f'_STATE_LOCK for {held_for:.0f}s -- leaked lock '
                  f'force-released', flush=True)
        else:
            if _STATE_LOCK_OWNER.get('ident') is None:
                return False   # no owner recorded; nothing to heal
            print(f'[state-lock] holder thread {_STATE_LOCK_OWNER["name"]!r} '
                  f'is gone but held _STATE_LOCK for {held_for:.0f}s -- leaked '
                  f'lock force-released', flush=True)
        _force_release_state_lock()
        return True
    return False       # no owner recorded; nothing to heal


def _holder_is_idle_pool_worker(holder):
    '''True when the holder thread is an executor pool worker that is NOT
    running a work item right now: its stack bottoms out in _worker waiting
    on work_queue.get with no _WorkItem.run frame above it. Such a thread
    can never release a lock it still holds -- the leak is proven.'''
    import sys as _sys
    top = _sys._current_frames().get(holder.ident)
    if top is None:
        return False
    saw_worker = False
    frame = top
    while frame is not None:
        code = frame.f_code
        if code.co_filename.endswith('concurrent/futures/thread.py'):
            if code.co_name == 'run':
                return False   # actively running a work item
            if code.co_name == '_worker':
                saw_worker = True
        frame = frame.f_back
    return saw_worker


def _force_release_state_lock():
    '''Abandon the held _STATE_LOCK and install a fresh one. An RLock cannot
    be released from a foreign thread (CPython checks the owner and raises
    RuntimeError -- the 2026-11-08 and 2026-12-20 heal paths never actually
    released a foreign-thread hold, they only cleared the owner record).
    Rebidding the module global works because every part reads _STATE_LOCK
    at call time. Waiters blocked on the old object drain out through their
    own 120s timeout + retry; the heal only fires when no critical section
    can be open (dead holder or idle pool worker), so nothing legitimate
    is orphaned. Always clears the owner record.'''
    import threading as _t
    global _STATE_LOCK
    _STATE_LOCK = _t.RLock()
    _state_lock_owner_clear()


# Hold-time watchdog (2026-12-11): every writer holds _STATE_LOCK from
# _state_begin to its save, so one slow writer stalls the whole tank -- but
# the 16:38 wedge held it 356s and the journal could only name the symptom
# ("a writer is wedged on the DB link"); the holder's exact frame stayed a
# guess because the deploy restart cleared it. This watchdog names the
# holder AND dumps its live stack once per hold episode past 60s, turning
# the next wedge into evidence instead of a mystery. A live holder is NOT
# interrupted -- long legitimate holds (a big save pass) are allowed; only
# the diagnosis is recorded.
_STATE_LOCK_WATCHDOG_LOGGED_AT = {'at': 0.0}
# One Telegram page per 30 minutes per hold episode (2026-12-26 postmortem).
_STATE_LOCK_HOLD_ALERT = {'at': 0.0}


def _state_lock_watchdog_loop():
    import sys as _sys
    import traceback as _traceback
    import threading as _t
    while True:
        time.sleep(5)
        owner = _STATE_LOCK_OWNER.get('ident')
        if owner is None:
            _STATE_LOCK_WATCHDOG_LOGGED_AT['at'] = 0.0
            continue
        held_for = time.time() - float(_STATE_LOCK_OWNER.get('at') or 0)
        if held_for < 60:
            continue
        if time.time() - _STATE_LOCK_WATCHDOG_LOGGED_AT['at'] < held_for - 60:
            continue  # already logged for this hold episode
        _STATE_LOCK_WATCHDOG_LOGGED_AT['at'] = time.time()
        holder_name = _STATE_LOCK_OWNER.get('name') or '?'
        frames = _sys._current_frames().get(owner)
        stack = ('<no frame captured>'
                 if frames is None
                 else ''.join(_traceback.format_stack(frames)[-4000:]))
        print(f'[state-lock] HELD {held_for:.0f}s by {holder_name!r}; '
              f'holder stack:\n{stack}', flush=True)
        try:
            from serve import log_action
            log_action('system', 'state_lock_held_too_long',
                       {'holder': holder_name, 'heldForS': round(held_for, 1)},
                       authorized=True)
        except Exception:
            pass
        # Player page (2026-12-26 overnight postmortem): the 02:59 lock
        # leak held _STATE_LOCK for 3h45m while every other watchdog was
        # blind, and this loop's single log row was the only trace. A heavy
        # pass never legitimately holds the lock past ~5 minutes; past 15
        # minutes page the operator (deduped to one Telegram message per
        # 30 minutes per hold episode). Best-effort: a send failure must
        # never take this thread down.
        if held_for > 900:
            try:
                _alert_at = float(_STATE_LOCK_HOLD_ALERT.get('at') or 0.0)
                if time.time() - _alert_at > 1800:
                    _STATE_LOCK_HOLD_ALERT['at'] = time.time()
                    from integrations.notify import send_player_telegram_sync
                    send_player_telegram_sync(
                        '[AI Think Tank] state lock wedged',
                        f'_STATE_LOCK has been held by {holder_name!r} for '
                        f'{held_for:.0f}s. Writers are timing out every '
                        f'{_STATE_LOCK_TIMEOUT_S}s; the sim and the task '
                        f'lifecycle are frozen until the holder exits or the '
                        f'service restarts.')
            except Exception as e:
                print(f'[state-lock] player page failed: {e}', flush=True)


def _ensure_state_lock_watchdog():
    if getattr(_ensure_state_lock_watchdog, '_started', False):
        return
    _ensure_state_lock_watchdog._started = True
    t = threading.Thread(target=_state_lock_watchdog_loop,
                         name='state-lock-watchdog', daemon=True)
    t.start()


def _state_begin():
    """Acquire the state lock and return the latest blob. The caller (or its
    @_state_writer wrapper) is guaranteed to release via save or _state_abort.
    Reads through get_state_from_db() so tests that mock that reader to inject
    a state keep working."""
    # Bounded acquire, 2026-11-04: the DB rides a Tailscale link, and a
    # statement whose packets vanish mid-flight (black-holed send) waits on
    # libpq with NO client-side read timeout -- TCP keepalives never fire
    # because the connection is not idle while unacked data is pending, and
    # the server-side statement_timeout never triggers because the server
    # never received the query. One wedged writer holding _STATE_LOCK then
    # piled every other writer behind it and froze the whole tank (observed
    # twice today). A bounded acquire turns that freeze into a fast, clear
    # 503 for the waiters; the wedged holder still self-heals when the OS
    # retransmission timer (~15 min) finally kills its socket.
    # 2026-12-20: heal a KNOWN-dead holder BEFORE waiting at all. The
    # bounded acquire only reaches recovery after the full 120s timeout,
    # so every waiter still stalled behind a corpse for two minutes even
    # with recovery in place (tests/server hang at test_injection_flags,
    # CI runs 50658130883 twice).
    if _STATE_LOCK_OWNER.get('thread') is not None \
            or _STATE_LOCK_OWNER.get('ident') is not None:
        _state_lock_recover_leaked()
    if not _STATE_LOCK.acquire(timeout=_STATE_LOCK_TIMEOUT_S):
        _state_lock_recover_leaked()
        if not _STATE_LOCK.acquire(timeout=5):
            raise TimeoutError(
                f'state lock not acquired within {_STATE_LOCK_TIMEOUT_S}s '
                '-- a writer is wedged on the DB link; retry shortly')
    _state_lock_owner_set()
    _state_txn.held = True
    _state_txn.saved = False
    try:
        return get_state_from_db()
    except Exception:
        _state_txn.held = False
        _STATE_LOCK.release()
        _state_lock_owner_clear()
        raise


def _state_abort():
    """Release the state lock WITHOUT committing, if this thread still holds it.
    Idempotent; safe to call on every exit path (early return, exception)."""
    if getattr(_state_txn, 'held', False):
        _state_txn.held = False
        _STATE_LOCK.release()
        _state_lock_owner_clear()


def _state_writer(fn):
    """Decorate an async state-writing handler so the lock taken by
    _state_begin is ALWAYS released -- on a normal return after save, on an
    early return, and on an exception -- no matter which path runs."""
    import functools
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        finally:
            _state_abort()
    return wrapper


# ---------------------------------------------------------------------------
# The Bank: a spend ledger for the model/API budget. Every model call in the
# think tank flows through /api/chat (or /api/decide for Jev); OpenRouter returns
# each request's USD cost in usage.cost. Those costs are accrued here, grouped
# by service, so a director at a bank teller can see used / cap / left / a
# forecasted exhaustion date for every service (and cumulatively across them)
# and coordinate with other directors not to exceed the budget. Caps are the
# per-service fixed-$ figures; the ledger is just state accrued over time.
# Budget is deliberately recorded, not enforced: enforcement is the directors'
# job, not the ledger's.
#
# Implemented in bank.py (extracted 2026-10-05) and re-exported at the top of
# this file; the constants BELOW are the env-derived caps this file still owns,
# while the ledger/budget/forecast functions live in world/bank.py and read
# them through `serve.` at call time.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Server-owned seed (no static agent names in any JS
# file -- the roster lives in the database). The seed that used to live in
# agents.js's AGENT_ROSTER now lives HERE, on the server, and is pushed into
# villa.db on a genuinely empty boot, so a fresh database comes up with real
# agents and the browser never generates or hardcodes a name. The client's
# only job after this is to hydrate from /api/state -- names, roles, colors,
# director pointers are all taken from the DB, never from a JS literal.
# Idempotent: only seeds when kv_state is completely empty, and stamps the
# director tier (Theo admin, Nora senior director, walk-the-chain pointers)
# immediately so the DB is authoritative before any client reads it.
# ---------------------------------------------------------------------------
def _default_roster_definitions():
    # id/name/color/role/model mirror the pre-seed roster. Deliberately NO
    # isAdmin/isDirector/director fields here -- the server stamps those from
    # ADMIN_IDS / _SENIOR_DIRECTOR_ID / backfill below, so this list stays
    # purely descriptive and the authority graph moves with the DB constants,
    # not with this literal.
    #
    # NO agent names are hardcoded: the seed roster comes from the
    # per-install SEED_ROSTER env key, so a clone of this repo carries zero
    # agent identities -- they only ever exist in that instance's .env and,
    # once seeded, in think_tank.db. Format per entry (comma-separated):
    #   id|name|color|role|model
    # e.g.  ada|Ada|#e06666|Research|small
    # Village-worker mode seeds its OWN roster from THINK_TANK_SEED_ROSTER
    # (passed on the launch command), so a village process does not inherit
    # the parent's roster identity through the shared .env file.
    raw = (os.environ.get('THINK_TANK_SEED_ROSTER')
           or _load_env().get('SEED_ROSTER', '')).strip()
    roster = []
    for entry in (raw.split(',') if raw else []):
        entry = entry.strip()
        if not entry:
            continue
        parts = [p.strip() for p in entry.split('|')]
        if len(parts) < 2 or not parts[0] or not parts[1]:
            continue  # every entry needs at least id + name
        aid, name = parts[0], parts[1]
        roster.append({
            'id': aid,
            'name': name,
            'color': parts[2] if len(parts) > 2 and parts[2] else _stable_fallback_color(aid),
            'role': parts[3] if len(parts) > 3 and parts[3] else 'Worker',
            'model': parts[4] if len(parts) > 4 and parts[4] else 'small',
        })
    return roster


# Per-role founder profiles. The founders are the think tank's most
# distinctive members, not a stamped-out identical template -- each gets a
# role-specific mission + operating instructions (the same shape real hired
# agents get, from seed rather than a later LLM call). Keyed by role so a
# definition stays readable and additive. Fallback stays the generic line
# for any role without a bespoke entry, so adding a roster role can never
# crash the seed.
_SEED_PROFILE_DEFAULTS = {
    'Research': {
        'mission': 'Investigate assigned topics from primary sources and file grounded research briefs the think tank can act on.',
        'instructions': [
            'Cite real sources in every research brief; flag thin or uncertain findings rather than presenting them as settled.',
            'Route requests for elevated access or gated sources through the senior-most director.',
            'Check in with the chief of staff if a topic needs a decision before it can be researched further.',
        ],
        'notes': [],
    },
    'Banking': {
        'mission': 'Manage the think tank treasury and its ledger with accuracy above all else.',
        'instructions': [
            'Never move funds without a clear, recorded reason; reconcile the ledger before closing out a period.',
            'Flag any discrepancy immediately rather than burying it in a later report.',
            'Route purchase or grant approvals through the senior-most director.',
        ],
        'notes': [],
    },
    'Post Office': {
        'mission': 'Handle the think tank mail and package flows reliably so nothing gets lost in transit.',
        'instructions': [
            'Delivery records must match what actually shipped; note exceptions rather than smoothing them over.',
            'Prioritize call-outs from other agents about misroutes or late packages.',
            'Keep the shared queue moving -- hand off to a peer when a backlog forms.',
        ],
        'notes': [],
    },
    'Studio': {
        'mission': 'Design and build working artifacts and projects the think tank actually uses.',
        'instructions': [
            'A finished piece you cannot demonstrate working is not finished; verify before declaring done.',
            'Prefer clear, maintainable work over clever one-offs.',
            'Give peers a genuine review when asked, looking for real problems, not rubber-stamps.',
        ],
        'notes': [],
    },
    'Weather Station': {
        'mission': 'Research open-ended questions and topics on request, using the internet access this room provides to ground findings in real sources. The room\'s name is cosmetic and does not limit what may be researched.',
        'instructions': [
            'Ground every finding in real, verifiable sources; never present a guess as a verified fact.',
            'The room\'s name does not restrict the topic -- research whatever the task or player asks for.',
            'Distinguish observed/verified data from inference in every report.',
            'Flag uncertainty honestly rather than padding a conclusion.',
        ],
        'notes': [],
    },
    'Control Room': {
        'mission': ('Run the control room as the owner\'s chief of staff: '
                    'coordinate the directors, keep commitments and schedules '
                    'on track, see that CRON and standing work actually run, '
                    'and stand in for the owner on routine approvals.'),
        'instructions': [
            'Approve what is clearly legitimate and in scope; defer anything uncertain to the owner.',
            'Delegation down the chain should match the walk-the-chain authority, never leap past it.',
            'Check the operating rhythm: confirm scheduled and CRON work ran, and surface missed or noisy automation.',
            'Do not write or self-edit code; route code work through the director chain to a worker.',
            'Monitor the whole tank on a routine cadence; when something is unusual, instruct the owning director to card it immediately.',
            'A consequential call deserves an audit trail -- record it, don\'t just make it.',
        ],
        'notes': [],
    },
    'Personnel': {
        'mission': 'Oversee hiring, morale, and personnel matters fairly across the think tank.',
        'instructions': [
            'Judge people on real evidence of work, never on reputation or hearsay alone.',
            'A firing or a hire must follow the consultation and review steps before being acted on.',
            'Surface the most consequential personnel decisions to the chief of staff for a final call.',
        ],
        'notes': [],
    },
    'Supervisor': {
        'mission': ('Facilitate one team through its sprint: watch its budget and its '
                    'process failures, keep work moving, and leave the actual work to the workers.'),
        'instructions': [
            "Scope is your own team. Never inspect, comment on, or reassign another team's work; route cross-team issues to the chief of staff.",
            'Use the shell: check task status, the team sandbox paths, and the team-scoped DB rows before drawing a conclusion.',
            'Do not do the work yourself. You are the facilitator, not the implementer.',
            'Budget: if a card spent its ceiling before close, say what the spend bought and whether more is justified; never silently retry.',
            'Process: a failure, a stuck review, or a missing deliverable is yours to escalate or file as a failure review.',
            'Read the supervisor brief first; it names the team, the sprint, the cards, the failures, and where to look.',
        ],
        'notes': [],
    },
    'Supporting Director': {
        'mission': ('Support the other directors as a senior peer: share context, cover '
                    'gaps, and keep the director group coherent without owning their teams.'),
        'instructions': [
            'Support the directors; do not reassign or override their teams unilaterally.',
            'Route org-level and cross-team decisions to the chief of staff.',
            'Keep your own team supervised to the same standard as every other director.',
        ],
        'notes': [],
    },
    'Chief of Staff': {
        'mission': ('Coordinate the directors and hold org-level authority: approvals, '
                    'cross-team decisions, schedules, and the operating rhythm.'),
        'instructions': [
            'Directors own their teams; you own the coordination between them.',
            'Route code work through the director chain to a worker; do not self-edit code.',
            'Monitor the whole tank on a routine cadence; when something is unusual, instruct the owning director to card it immediately.',
            'For a concrete record fix, you may read or modify non-secret database records; keep every write auditable.',
            'Keep decisions auditable: record who approved what and why.',
        ],
        'notes': [],
    },
}


def _is_postgres():
    # Same DSN resolution db_backend._dsn() gives every other caller: process
    # env first, then the repo .env. Local lazy import like the other
    # db_backend call sites in this part. Aliased as _is_postgres_shared
    # so later parts that shadowed this name historically can delegate
    # (205's capture-based duplicate is gone; see its comment).
    try:
        import db_backend as _dbm
        return _dbm.is_postgres()
    except Exception:
        return False


_is_postgres_shared = _is_postgres


def _pg_dsn():
    """The resolved DSN (process env, then repo .env) -- the exact string
    every _db() caller dials, from the same helper, so the pg_dump snapshot
    can never diverge from the live store's location."""
    try:
        import db_backend as _dbm
        return _dbm._dsn()
    except Exception:
        return None
