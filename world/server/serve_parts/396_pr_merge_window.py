"""PR merge-window manager (2026-12-25, updated 2027-01-01).

The operator is NOT a required approver for public-repo pull requests.
The tank's own approval chain reviews and approves a PR (chief of
staff), and the tank merges it itself -- subject to three gates:

1. CI green on the PR head (GitHub's required checks).
2. At least one hour between the internal approval and the merge (the
   operator's minimum notice; the approval timestamp starts the clock).
3. The merge lands OUTSIDE the operator's blackout window: 08:00-17:00
   Eastern, Monday-Friday (OPERATOR_BLACKOUT_START / _END override),
   EXCEPT on days the US equity markets are closed -- on an NYSE
   holiday there is no blackout and the sweep may merge any time.

A PR that is green but unapproved gets a review card for the chief of
staff, minted once per PR (the book remembers). Merges are squash with
branch deletion, logged as `pr_merged` with the PR number and title.
"""
import asyncio
import functools
import json
import os
import subprocess
import time

from fastapi import Request
from fastapi.responses import JSONResponse

# The operator's minimum notice: approval -> merge must span at least
# this long, so a same-instant approve+merge is impossible even at 2am.
_PR_MERGE_NOTICE_S = 60 * 60

# The chief of staff reviews and approves; the sweep mints their card.
_PR_REVIEWER_AGENT = 'theo'

# One sweep per ~10 minutes is plenty: the gates are hourly/overnight.
_PR_MERGE_SWEEP_INTERVAL_S = 600

_BOOK_KEY = 'pr_merge_book'


def _pr_book():
    try:
        raw = _get_setting(_BOOK_KEY, '{}')
        book = json.loads(raw) if isinstance(raw, str) else {}
        return book if isinstance(book, dict) else {}
    except Exception:
        return {}


def _pr_save_book(book):
    _set_setting(_BOOK_KEY, json.dumps(book))


def _pr_blackout_bounds():
    """(start_hour_float, end_hour_float) of the blackout window,
    Eastern time."""
    try:
        start = float(os.environ.get('OPERATOR_BLACKOUT_START') or 8)
        end = float(os.environ.get('OPERATOR_BLACKOUT_END') or 17)
    except (TypeError, ValueError):
        return 8.0, 17.0
    start = min(24.0, max(0.0, start))
    end = min(24.0, max(0.0, end))
    if end <= start:
        # Degenerate config: treat the whole day as blackout (never
        # merge) rather than guessing an inverse window.
        return 0.0, 24.0
    return start, end


def _pr_et_now(now=None):
    """The given (or current) POSIX timestamp as an aware Eastern-time
    datetime. Falls back to a fixed -05:00 offset if zoneinfo is not
    available (an hour off during DST, but never a crash)."""
    dt = datetime.datetime.fromtimestamp(
        now if now is not None else time.time(), datetime.timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        return dt.astimezone(ZoneInfo('America/New_York'))
    except Exception:
        return dt.astimezone(
            datetime.timezone(datetime.timedelta(hours=-5)))


# Days the US equity markets are closed (NYSE holidays). On these days
# the operator is not watching markets, so the blackout does not apply
# and the sweep may merge at any hour. The dates are COMPUTED from the
# NYSE's published rules -- no annual table refresh needed: fixed-date
# holidays roll weekend observations to the adjacent weekday (Sat ->
# observed Fri, Sun -> observed Mon), movable holidays follow their
# rule, and Good Friday is two days before computable Easter. One
# documented exception: a Saturday New Year's Day is NOT observed on
# the preceding Dec 31 (the NYSE keeps year-end open for accounting;
# Friday 2021-12-31 traded normally ahead of Sat Jan 1 2022).
def _pr_easter(year):
    """Easter Sunday (Gregorian) via the anonymous Gregorian algorithm;
    the basis for Good Friday."""
    a = year % 19
    b, c = year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (a + 11 * h + 22 * ((32 + 2 * e + 2 * i - h - k) % 7)) // 451
    month = (h + ((32 + 2 * e + 2 * i - h - k) % 7) - 7 * m + 114) // 31
    day = ((h + ((32 + 2 * e + 2 * i - h - k) % 7) - 7 * m + 114) % 31) + 1
    return datetime.date(year, month, day)


def _pr_weekend_roll(day):
    """Sat -> observed Fri, Sun -> observed Mon."""
    if day.weekday() == 5:
        return day - datetime.timedelta(days=1)
    if day.weekday() == 6:
        return day + datetime.timedelta(days=1)
    return day


@functools.lru_cache(maxsize=8)
def _pr_market_holidays(year):
    """The NYSE full-day closures for `year`, as a set of dates."""
    def nth_weekday(month, weekday, n):
        first = datetime.date(year, month, 1)
        return first + datetime.timedelta(
            days=(weekday - first.weekday()) % 7 + 7 * (n - 1))

    jan1 = datetime.date(year, 1, 1)
    may1 = datetime.date(year, 5, 1)
    holidays = set()
    if jan1.weekday() != 5:  # Saturday New Year's is NOT observed
        holidays.add(_pr_weekend_roll(jan1))
    holidays.add(nth_weekday(1, 0, 3))  # MLK Day: 3rd Monday of January
    holidays.add(nth_weekday(2, 0, 3))  # Washington's Birthday: 3rd Mon Feb
    holidays.add(may1 + datetime.timedelta(  # Memorial Day: last Mon of May
        days=(0 - may1.weekday()) % 7 + 28))
    holidays.add(_pr_weekend_roll(datetime.date(year, 6, 19)))  # Juneteenth
    holidays.add(_pr_weekend_roll(datetime.date(year, 7, 4)))   # Independence
    holidays.add(nth_weekday(9, 0, 1))  # Labor Day: 1st Monday of September
    holidays.add(nth_weekday(11, 3, 4))  # Thanksgiving: 4th Thu of November
    holidays.add(_pr_weekend_roll(datetime.date(year, 12, 25)))  # Christmas
    holidays.add(_pr_easter(year) - datetime.timedelta(days=2))  # Good Friday
    return holidays


def _pr_market_closed(et=None):
    """True when the NYSE is closed all day (weekend or computed holiday)."""
    et = et if et is not None else _pr_et_now()
    if et.weekday() >= 5:
        return True
    return et.date() in _pr_market_holidays(et.year)


def _pr_in_blackout(now=None):
    """True when a merge would land inside the operator's blackout
    window: 08:00-17:00 Eastern, Monday-Friday, unless the market is
    closed that day (weekend or NYSE holiday). Merges are deferred out
    of the hours the operator is watching."""
    et = _pr_et_now(now)
    if _pr_market_closed(et):
        return False
    start, end = _pr_blackout_bounds()
    hour = et.hour + et.minute / 60.0
    return start <= hour < end


def _gh_token():
    """The GitHub token for the gh subprocess: process env first, then
    the repo .env (the heartbeat's parent-token convention -- a key
    added to .env after boot still counts without a restart). The
    server container does not carry the host's gh credentials."""
    tok = os.environ.get('GH_TOKEN')
    if tok:
        return tok
    try:
        return _load_env().get('GH_TOKEN', '') or None
    except Exception:
        return None


def _gh(argv, timeout=30):
    """The one subprocess seam (tests stub this). argv list, no shell.
    GH_TOKEN is injected explicitly: the server container has no gh
    credentials of its own."""
    env = dict(os.environ)
    tok = _gh_token()
    if tok:
        env['GH_TOKEN'] = tok
        env['GH_HOST'] = env.get('GH_HOST') or 'github.com'
    return subprocess.run(['gh'] + argv, capture_output=True,
                          timeout=timeout, env=env)


def _pr_list_open():
    """Open PRs with their CI rollup, or [] on any failure (a broken gh
    invocation defers to the next sweep, never crashes the loop)."""
    proc = _gh(['pr', 'list', '--json', 'number,title,statusCheckRollup'])
    if proc.returncode != 0:
        return []
    try:
        rows = json.loads(proc.stdout.decode())
    except (ValueError, UnicodeDecodeError):
        return []
    return [r for r in rows
            if isinstance(r, dict) and isinstance(r.get('number'), int)]


def _pr_ci_green(pr):
    rollup = pr.get('statusCheckRollup')
    if not isinstance(rollup, list) or not rollup:
        return False  # no checks recorded: not provably green
    # gh's rollup entries carry `state` (check contexts) or `conclusion`
    # (check runs) depending on the check kind -- accept either.
    def _ok(check):
        if not isinstance(check, dict):
            return False
        state = str(check.get('state') or check.get('conclusion')
                    or '').upper()
        return state in ('SUCCESS', 'NEUTRAL')
    return all(_ok(c) for c in rollup)


def _pr_merge_decision(pr, book, now=None):
    """('merge'|'announce'|'wait:<reason>'|'skip') for one open PR."""
    number = pr['number']
    approved_at = (book.get('approved') or {}).get(str(number))
    if approved_at is None:
        if _pr_ci_green(pr):
            return 'announce'
        return 'skip'  # red or pending CI: nothing to do this sweep
    age = (now if now is not None else time.time()) - float(approved_at)
    if age < _PR_MERGE_NOTICE_S:
        return f'wait:notice {int(_PR_MERGE_NOTICE_S - age)}s'
    if _pr_in_blackout(now):
        return 'wait:blackout-hours'
    if not _pr_ci_green(pr):
        return 'wait:ci-red-since-approval'
    return 'merge'


# DEV-561 (live 2026-12-31, PR #139): a review card whose model call died
# was converted by the completion-recovery path into a fix chain, no verdict
# was ever recorded, and the `announced` dedup then suppressed every re-mint
# for 8+ hours -- a green PR parked indefinitely by one agent failure.
# Re-mint when the PR's most recent review card finished without the
# approval landing, bounded so a permanently failing reviewer cannot mint
# cards in a loop.
_PR_REVIEW_ACTIVE_STATUSES = frozenset({
    'queued', 'assigned', 'in_progress', 'working', 'running',
    'needs_review', 'in_review'})
_PR_REVIEW_REMINT_CAP = 2


def _pr_task_seq(task):
    import re
    m = re.search(r'(\d+)$', str(task.get('id') or ''))
    return int(m.group(1)) if m else 0


def _pr_review_card_died(state, number):
    """True when the PR's most recent review card is no longer running and
    the approval verdict never landed (the PR is still open and unapproved:
    this helper is only consulted on the announce path)."""
    prefix = 'Review PR #%d:' % number
    latest = None
    for task in (state.get('tasks') or {}).values():
        if not isinstance(task, dict):
            continue
        if not str(task.get('title') or '').startswith(prefix):
            continue
        if latest is None or _pr_task_seq(task) > _pr_task_seq(latest):
            latest = task
    if latest is None:
        # 2027-01-01 (live, PR #166): an announced PR whose review card is
        # MISSING entirely used to read as "not died" here, so the sweep
        # never re-minted -- the PR parked forever behind the announced
        # dedup with zero cards (its minted card had been eaten elsewhere,
        # e.g. by the CI-premise staleness gate). Announced + cardless =
        # died without a trace; remint it (the caller's cap still bounds
        # the churn).
        return True
    return str(latest.get('status') or '') not in _PR_REVIEW_ACTIVE_STATUSES


def _pr_mint_review_card(number, title, book):
    """One review card per PR for the chief of staff (the book's
    `announced` map keeps the sweep from re-minting every 10 minutes)."""
    announced = book.setdefault('announced', {})
    remints = book.setdefault('reviewRemints', {})
    was_announced = bool(announced.get(str(number)))
    if was_announced:
        count = int(remints.get(str(number)) or 0)
        if count >= _PR_REVIEW_REMINT_CAP:
            if not book.setdefault('remintCapped', {}).get(str(number)):
                book['remintCapped'][str(number)] = True
                try:
                    from serve import log_action
                    log_action('theo', 'pr_review_remint_capped',
                               {'pr': number}, authorized=True)
                except Exception:
                    pass
            return False
    try:
        # Lazy import: the parts namespace does not bind sim at module
        # level (observed live 2026-12-25 -- the bare name raised
        # NameError that the except swallowed into a silent no-mint).
        import sim
        # The card must land in the LIVE state, not a throwaway dict:
        # begin the state transaction, mint, and save (the same
        # begin/mutate/save contract every state writer follows).
        from serve import _state_begin, _state_abort, save_state_to_db
        state = _state_begin()
        try:
            if not state:
                return False
            if was_announced and not _pr_review_card_died(state, number):
                return False
            sim.queue_work(state, [{
                'title': f'Review PR #{number}: {str(title)[:80]}',
                'instructions': (
                    'Review pull request #%d on AustTP/ai-think-tank '
                    '(`gh pr view %d` / `gh pr diff %d`). You are the '
                    'approval chain for public-repo merges: check the diff '
                    'against the codebase standards, run the reasoning, and '
                    'if it is sound approve it via POST '
                    '/api/ops/pr/%d/approve (the merge then waits out the '
                    "operator's one-hour notice and the blackout window). "
                    'If it is not sound, close the PR or request changes and '
                    'log why.' % (number, number, number, number)),
                'room': 'observatory',
                'taskType': 'report',
                'deliverable': 'report',
                'assignedTo': _PR_REVIEWER_AGENT,
            }])
            save_state_to_db(state)
        finally:
            # 2026-12-26, overnight postmortem: the SUCCESS path never
            # released _STATE_LOCK. The sweep minted three cards in one
            # pass; each _state_begin re-entered the RLock on the same
            # thread and none was released, so after the sweep the loop
            # thread held the lock with nobody left to release it. Every
            # writer then timed out on the bounded acquire every 120s and
            # the tank froze for 3h45m (02:59-06:43) while the sim
            # heartbeat looked healthy to every external watchdog. The
            # except path below had _state_abort; only the success path
            # leaked. _state_abort is idempotent and checks _state_txn,
            # so calling it here on every path is safe: after a failed
            # _state_begin it no-ops, after a held begin it releases.
            _state_abort()
    except Exception:
        try:
            from serve import log_action, _state_abort
            _state_abort()
            log_action('theo', 'pr_review_card_failed',
                       {'pr': number}, authorized=True)
        except Exception:
            pass
        return False
    announced[str(number)] = time.time()
    if was_announced:
        remints[str(number)] = int(remints.get(str(number)) or 0) + 1
        try:
            from serve import log_action
            log_action('theo', 'pr_review_reminted',
                       {'pr': number, 'attempt': remints[str(number)]},
                       authorized=True)
        except Exception:
            pass
    return True


async def _pr_merge_sweep():
    """One pass over open PRs: announce for review, and merge what has
    cleared approval + notice + the work-hours window. Every state
    transition is logged; failures defer to the next sweep."""
    book = _pr_book()
    changed = False
    for pr in _pr_list_open():
        number, title = pr['number'], str(pr.get('title') or '')
        decision = _pr_merge_decision(pr, book)
        if decision == 'announce':
            if _pr_mint_review_card(number, title, book):
                changed = True
                try:
                    log_action('theo', 'pr_merge_review_requested',
                               {'pr': number, 'title': title[:120]},
                               authorized=True)
                except Exception:
                    pass
        elif decision == 'merge':
            proc = _gh(['pr', 'merge', str(number), '--squash',
                        '--delete-branch'], timeout=120)
            if proc.returncode == 0:
                approved = book.get('approved') or {}
                approved.pop(str(number), None)
                announced = book.get('announced') or {}
                announced.pop(str(number), None)
                book['approved'], book['announced'] = approved, announced
                changed = True
                try:
                    log_action('theo', 'pr_merged',
                               {'pr': number, 'title': title[:120]},
                               authorized=True)
                except Exception:
                    pass
            else:
                try:
                    log_action('theo', 'pr_merge_failed',
                               {'pr': number,
                                'stderr': proc.stderr.decode()[:200]},
                               authorized=True)
                except Exception:
                    pass
        elif decision.startswith('wait:'):
            try:
                log_action('theo', 'pr_merge_deferred',
                           {'pr': number, 'reason': decision[5:]},
                           authorized=True)
            except Exception:
                pass
    if changed:
        _pr_save_book(book)


async def _pr_merge_loop():
    while True:
        try:
            await _pr_merge_sweep()
        except Exception:
            pass  # a sweep failure never takes the loop down
        await asyncio.sleep(_PR_MERGE_SWEEP_INTERVAL_S)


@app.post('/api/ops/pr/{number}/approve')
async def pr_merge_approve(number: int, request: Request):
    """The approval chain's verdict on one PR (chief of staff or the
    operator). The timestamp recorded here starts the operator's
    one-hour notice; the merge sweep does the rest."""
    from serve import SESSION_COOKIE_NAME, verify_session
    from serve import _is_admin as _serve_is_admin
    # Live 2027-01-01: the endpoint read the agent ID out of the
    # X-Agent-Key HEADER, so an agent approval could never resolve (the
    # roster matches ids, not keys) and every sandbox review verdict died
    # here as 401 -- the operator flow was the only path left. Resolve the
    # key's OWNER like every other agent-authenticated endpoint does
    # (_agent_id_for_key, 280), then check admin on the resolved id.
    actor = None
    requester = _agent_id_for_key(request.headers.get('X-Agent-Key'))
    if requester:
        state = _state_begin()
        try:
            if state and _serve_is_admin(state, requester):
                actor = requester
        finally:
            _state_abort()
    if actor is None and verify_session(
            request.cookies.get(SESSION_COOKIE_NAME)):
        actor = 'player'
    if actor is None:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    book = _pr_book()
    book.setdefault('approved', {})[str(number)] = time.time()
    _pr_save_book(book)
    try:
        log_action(actor, 'pr_merge_approved', {'pr': number},
                   authorized=True)
    except Exception:
        pass
    return JSONResponse({'ok': True, 'pr': number,
                         'note': 'merge waits out the one-hour notice '
                                 'and the blackout window'})
