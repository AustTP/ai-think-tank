"""Convert usage_receipts to monthly range partitions (80k redesign S5).

Why: every priced model call inserts a receipt, so the table is the
tank's highest-rate write surface and the one that grows with tenant
count. Monthly range partitions make retention a DROP (instant, no
delete bloat) instead of a million-row DELETE, and keep every index
pruned to one month's data as history accumulates.

PostgreSQL 10+ range partitioning; this server runs 18.7. The migration
is idempotent and postgres-only (a sqlite deployment just keeps the
flat table): if usage_receipts is already partitioned, or the DSN is
absent, the tool exits without touching anything.

Shape:
  * PK becomes (id, created_at) -- a partitioned table's PK must include
    the partition key. Receipt lookups are by id, and the write path's
    dedupe is a SELECT-then-INSERT on idempotency_key (20_receipts.py),
    never an ON CONFLICT on that column, so nothing in the app depends
    on a single-table PK.
  * Indexes keep their names (idx_usage_receipts_task / _applied) so
    _ensure_usage_receipts's CREATE INDEX IF NOT EXISTS stays a no-op
    after the swap.
  * A DEFAULT partition catches any row whose month partition does not
    exist yet, so inserts never fail while the maintenance loop is
    between its month-boundary passes.
  * The old flat table is kept as usage_receipts_old_flat until the
    operator confirms, then droppable by hand -- the migration never
    destroys the only copy.

Usage:  python3 tools/receipts_partition.py [--dsn postgresql://...]
        (DSN resolves from THINK_TANK_DB_URL env, else the repo .env)
"""
import argparse
import datetime
import os
import sys
import time
import urllib.parse

_COLS = ('id, service, village_id, agent_id, task_id, cost_usd, status,'
         ' idempotency_key, applied, resolved, created_at, applied_at')


def _resolve_dsn(explicit):
    if explicit:
        return explicit
    dsn = os.environ.get('THINK_TANK_DB_URL', '').strip()
    if dsn:
        return dsn
    env_path = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), '.env')
    try:
        with open(env_path, encoding='utf-8') as fh:
            for line in fh:
                line = line.strip()
                if line.startswith('THINK_TANK_DB_URL='):
                    return line.split('=', 1)[1].strip()
    except OSError:
        pass
    return ''


def _month_bounds(prefix):
    """(start_ts, end_ts) for a YYYY-MM prefix, epoch seconds."""
    year, month = int(prefix[:4]), int(prefix[5:7])
    start = datetime.datetime(year, month, 1, tzinfo=datetime.timezone.utc)
    if month == 12:
        nxt = datetime.datetime(year + 1, 1, 1, tzinfo=datetime.timezone.utc)
    else:
        nxt = datetime.datetime(year, month + 1, 1,
                                tzinfo=datetime.timezone.utc)
    return start.timestamp(), nxt.timestamp()


def _month_prefix(ts):
    return time.strftime('%Y-%m', time.gmtime(ts))


def _month_add(prefix, n):
    year, month = int(prefix[:4]), int(prefix[5:7])
    total = year * 12 + (month - 1) + n
    return f'{total // 12:04d}-{total % 12 + 1:02d}'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dsn', default=None)
    ap.add_argument('--apply', action='store_true',
                    help='actually perform the swap; without it the tool '
                         'only reports the current state and plan')
    args = ap.parse_args()
    dsn = _resolve_dsn(args.dsn)
    if not dsn:
        sys.exit('no DSN: pass --dsn or set THINK_TANK_DB_URL')
    parsed = urllib.parse.urlparse(dsn)
    if not parsed.scheme.startswith('postgres'):
        sys.exit(f'not a postgres DSN ({parsed.scheme}); sqlite needs no '
                 'partitioning')
    import psycopg2
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("SELECT relkind FROM pg_class WHERE relname ="
                    " 'usage_receipts'")
        row = cur.fetchone()
        if not row:
            sys.exit('usage_receipts does not exist on this server')
        if row[0] == 'p':
            cur.execute("SELECT count(*) FROM pg_partitioned_table"
                        " WHERE partrelid = 'usage_receipts'::regclass")
            print('already partitioned; nothing to do')
            return
        cur.execute('SELECT count(*), min(created_at) FROM usage_receipts')
        count, min_ts = cur.fetchone()
        first = _month_prefix(min_ts or time.time())
        current = _month_prefix(time.time())
        months = []
        m = first
        while m <= _month_add(current, 1):
            months.append(m)
            m = _month_add(m, 1)
        print(f'{count} rows, first month {first}; will create partitions '
              f'{months[0]}..{months[-1]} plus DEFAULT')
        if not args.apply:
            print('dry run (pass --apply to perform the swap)')
            return
        # Recovery from an interrupted earlier attempt: the staging table
        # is disposable by definition (the source table was never touched).
        cur.execute('DROP TABLE IF EXISTS usage_receipts_new CASCADE')
        # Index names are schema-wide: the canonical names the app's
        # CREATE INDEX IF NOT EXISTS expects must be freed from the old
        # table's indexes before the new table claims them.
        for ix in ('idx_usage_receipts_task', 'idx_usage_receipts_applied'):
            cur.execute(f'ALTER INDEX IF EXISTS {ix} RENAME TO'
                        f' {ix}_old_flat')
        cur.execute('''CREATE TABLE usage_receipts_new (
            id TEXT NOT NULL,
            service TEXT NOT NULL,
            village_id TEXT,
            agent_id TEXT,
            task_id TEXT,
            cost_usd TEXT NOT NULL,
            status TEXT NOT NULL,
            idempotency_key TEXT,
            applied INTEGER NOT NULL DEFAULT 0,
            resolved INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            applied_at REAL,
            PRIMARY KEY (id, created_at)
        ) PARTITION BY RANGE (created_at)''')
        cur.execute('''CREATE INDEX idx_usage_receipts_task
            ON usage_receipts_new (task_id, status, resolved)''')
        cur.execute('''CREATE INDEX idx_usage_receipts_applied
            ON usage_receipts_new (applied)''')
        cur.execute('''CREATE INDEX idx_usage_receipts_idem
            ON usage_receipts_new (idempotency_key)''')
        cur.execute('''CREATE INDEX idx_usage_receipts_created
            ON usage_receipts_new (created_at)''')
        cur.execute('''CREATE TABLE usage_receipts_p_default
            PARTITION OF usage_receipts_new DEFAULT''')
        for month in months:
            start, end = _month_bounds(month)
            cur.execute(
                f'CREATE TABLE usage_receipts_p_{month.replace("-", "")}'
                f' PARTITION OF usage_receipts_new'
                f' FOR VALUES FROM ({start}) TO ({end})')
        cur.execute(f'INSERT INTO usage_receipts_new ({_COLS})'
                    f' SELECT {_COLS} FROM usage_receipts')
        cur.execute('SELECT count(*) FROM usage_receipts_new')
        copied = cur.fetchone()[0]
        if copied != count:
            sys.exit(f'count mismatch: {count} source vs {copied} copied;'
                     ' nothing swapped')
        cur.execute('ALTER TABLE usage_receipts RENAME TO'
                    ' usage_receipts_old_flat')
        cur.execute('ALTER TABLE usage_receipts_new RENAME TO'
                    ' usage_receipts')
        print(f'swapped: {copied} rows now in partitioned usage_receipts;'
              f' old flat table kept as usage_receipts_old_flat'
              f' (droppable by hand once verified)')
    conn.close()


if __name__ == '__main__':
    main()
