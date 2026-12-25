"""Usage-receipts partition maintenance (80k redesign S5, 2026-12-24).

usage_receipts is RANGE-partitioned by month (tools/receipts_partition.py
migrated the flat table). This part keeps the partition set current and
offers retention:

  * _ensure_receipt_partitions: CREATE TABLE IF NOT EXISTS ... PARTITION
    OF for the current and next month. The monthly partitions must exist
    before a month's first insert, or the row lands in the DEFAULT
    partition (correct, but unprunable) -- so the maintenance runs at
    every midnight pass, which is exactly a month boundary.
  * _prune_old_receipt_partitions: with THINK_TANK_RECEIPTS_RETENTION_
    MONTHS set (>0), DROP month partitions older than the cutoff -- but
    ONLY when the month holds no unapplied or unpriced receipt (dropping
    those would break the replay that resolves them, and unpriced
    receipts hold the task budget by default). Default retention is 0:
    keep everything until the operator decides.

Postgres-only by construction: on sqlite every helper returns without
touching anything (the flat table needs no maintenance).
"""
import calendar
import datetime
import time


def _is_postgres():
    # The parts share one namespace: this definition SHADOWED 020's
    # lazy-importing helper with a part-exec-time module capture, so a
    # test (or any runtime) patching sys.modules['db_backend'] after
    # boot was invisible (CI red since 2026-12-24 17:32). Delegate to
    # 020's shared helper instead: one implementation, one behavior.
    return _is_postgres_shared()


def _month_bounds(prefix):
    """(start_ts, end_ts) for a YYYY-MM prefix, epoch seconds. Shared
    semantics with tools/receipts_partition.py's migration bounds."""
    year, month = int(prefix[:4]), int(prefix[5:7])
    start = datetime.datetime(year, month, 1, tzinfo=datetime.timezone.utc)
    if month == 12:
        nxt = datetime.datetime(year + 1, 1, 1, tzinfo=datetime.timezone.utc)
    else:
        nxt = datetime.datetime(year, month + 1, 1,
                                tzinfo=datetime.timezone.utc)
    return start.timestamp(), nxt.timestamp()


def _month_add(prefix, n):
    year, month = int(prefix[:4]), int(prefix[5:7])
    total = year * 12 + (month - 1) + n
    return f'{total // 12:04d}-{total % 12 + 1:02d}'


def _receipts_retention_months():
    try:
        return max(0, int(_config('THINK_TANK_RECEIPTS_RETENTION_MONTHS')
                          or 0))
    except (TypeError, ValueError):
        return 0


def _ensure_receipt_partitions(months_ahead=1):
    """Create the current and next month's partitions when missing.
    Returns the partition names created (empty on sqlite or when
    nothing was needed)."""
    if not _is_postgres():
        return []
    created = []
    current = time.strftime('%Y-%m', time.gmtime())
    with _db() as conn:
        for month in [current, _month_add(current, months_ahead)]:
            start, end = _month_bounds(month)
            name = f'usage_receipts_p_{month.replace("-", "")}'
            try:
                conn.execute(
                    f'CREATE TABLE IF NOT EXISTS {name} PARTITION OF'
                    f' usage_receipts FOR VALUES FROM ({start})'
                    f' TO ({end})')
                created.append(name)
            except Exception as exc:
                # An existing partition makes CREATE ... PARTITION OF
                # fail on postgres (unlike sqlite's IF NOT EXISTS): an
                # already-present month is the normal case.
                if 'already exists' not in str(exc):
                    raise
    return [c for c in created if c]


def _prune_old_receipt_partitions():
    """Drop month partitions past the retention cutoff, but never a
    month holding unapplied or unpriced receipts. Returns the dropped
    partition names."""
    retention = _receipts_retention_months()
    if not _is_postgres() or retention <= 0:
        return []
    cutoff = time.time() - retention * 30 * 24 * 3600
    dropped = []
    with _db() as conn:
        rows = conn.execute(
            "SELECT c.relname, pg_get_expr(c.relpartbound, c.oid)"
            " FROM pg_class c JOIN pg_inherits i ON i.inhrelid = c.oid"
            " WHERE i.inhparent = 'usage_receipts'::regclass").fetchall()
        for name, bound in rows:
            if 'DEFAULT' in (bound or '').upper():
                continue  # never drop the catch-all
            # Parse FOR VALUES FROM (<start>) TO (<end>) out of the bound
            # expression; both are epoch seconds for this table.
            try:
                nums = [float(tok) for tok in
                        (bound or '').replace('(', ' ').replace(')', ' ')
                        .replace(',', ' ').split() if _is_number(tok)]
            except ValueError:
                continue
            if len(nums) < 2 or nums[1] > cutoff:
                continue  # not fully past the cutoff
            start, end = nums[0], nums[1]
            pending = conn.execute(
                'SELECT count(*) FROM usage_receipts WHERE created_at >= ?'
                ' AND created_at < ? AND (applied = 0'
                " OR status = 'unpriced')", (start, end)).fetchone()[0]
            if pending:
                print(f'[receipts-maint] keep {name}: {pending} unapplied'
                      ' or unpriced receipts inside', flush=True)
                continue
            conn.execute(f'DROP TABLE {name}')
            dropped.append(name)
    if dropped:
        print(f'[receipts-maint] dropped partitions: {dropped}', flush=True)
    return dropped


def _is_number(tok):
    try:
        float(tok)
        return True
    except ValueError:
        return False


def _receipts_maintenance_once():
    """One maintenance pass: ensure current+next partitions, then apply
    retention. Returns (created, dropped) for tests and logs."""
    created = _ensure_receipt_partitions()
    dropped = _prune_old_receipt_partitions()
    return created, dropped
