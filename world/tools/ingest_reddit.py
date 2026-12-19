#!/usr/bin/env python3
"""Reddit ingest for the think tank (operator, 2026-12-15).

Pulls subreddit submissions from the two public Reddit archives that serve
data without Reddit's own credentials (Reddit 403s datacenter IPs on every
direct endpoint):

  - PullPush  (https://api.pullpush.io)  -- Pushshift's successor. Permissive
    pacing, but its index currently lags months, so on a backfill it only
    covers the old half. Its coverage end is CONFIG, not code: pass
    "pullpush_until" in the JSON config with the measured date, or omit it
    to walk PullPush over the whole range and let it run dry naturally.
  - Arctic Shift (https://arctic-shift.photon-reddit.com) -- current to the
    hour, but pace-bound: 25 posts per request and roughly one request per
    60-90s before it answers 422 "Timeout".

Everything caller-specific lives in a JSON config file (the tool is
generic; the JSON is the operator's knob). Shape:

  {
    "subs": ["example_sub"],               // required; [] = rotation empty
    "mode": "backfill",                    // "backfill" (default) or "daily"
    "start": "2026-09-01",                 // backfill: window start (UTC date)
    "end": "2026-12-15",                   // window end; default: now
    "pullpush_until": "2026-10-13",        // optional split date (see above)
    "output_dir": "..."                    // optional; default derived
  }

"mode": "daily" fetches the last 24h of each subreddit from Arctic Shift
only, into library/ingested/sources/reddit/<UTC-date>/<sub>.jsonl.

Output is JSONL, one trimmed post per line. No credentials, no model calls:
ingest is pure deterministic fetch. Distillation (weekly prospecting
digests) is separate downstream work.
"""
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.request

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
LIBRARY_DIR = os.path.join(os.path.dirname(os.path.dirname(TOOLS_DIR)),
                           'library')

UA = 'think-tank-ingest/1.0 (operator tooling)'
PULLPUSH_URL = ('https://api.pullpush.io/reddit/search/submission/'
                '?subreddit={sub}&size=100&after={after}&before={before}')
ARCTIC_URL = ('https://arctic-shift.photon-reddit.com/api/posts/search'
              '?subreddit={sub}&limit=25&after={after}&before={before}')

PULLPUSH_DELAY_S = 5.0
ARCTIC_DELAY_S = 75.0          # measured: 422 under ~60s pacing at limit>10
ARCTIC_MAX_TRIES = 4

TRIM_FIELDS = ('id', 'created_utc', 'title', 'selftext', 'score',
               'num_comments', 'author', 'permalink', 'over_18',
               'link_flair_text')
SELFTEXT_MAX = 4000

USAGE = ('usage: ingest_reddit.py <config.json>\n'
         'config keys: subs (required; [] retires the rotation), '
         'mode backfill|daily, start, end, pullpush_until, output_dir')


def _utc_date(text):
    return datetime.datetime.fromisoformat(text).replace(
        tzinfo=datetime.timezone.utc)


def _epoch(dt):
    return int(dt.timestamp())


def _trim(post):
    out = {k: post.get(k) for k in TRIM_FIELDS}
    if out.get('selftext'):
        out['selftext'] = str(out['selftext'])[:SELFTEXT_MAX]
    return out


def _fetch_json(url, tries=3, delay=8.0):
    for attempt in range(1, tries + 1):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA})
            with urllib.request.urlopen(req, timeout=60) as resp:  # nosec B310  # https URL built from the tool s own config constants
                return json.load(resp)
        except (urllib.error.HTTPError, urllib.error.URLError,
                TimeoutError, OSError, json.JSONDecodeError) as exc:
            if attempt == tries:
                print(f'  !! giving up after {attempt} tries: {exc}',
                      flush=True)
                return None
            wait = delay * attempt
            print(f'  .. {exc}; retry in {wait:.0f}s', flush=True)
            time.sleep(wait)
    return None


def _pullpush_page(sub, after, before):
    """Returns (posts, ok): ok=False means the fetch itself failed (the walk
    must retry the same cursor); ok=True with no posts means the source's
    coverage genuinely ends here."""
    url = PULLPUSH_URL.format(sub=sub, after=after, before=before)
    body = _fetch_json(url, delay=PULLPUSH_DELAY_S)
    time.sleep(PULLPUSH_DELAY_S)
    if body is None:
        return [], False
    return (body.get('data') or []), True


def _arctic_page(sub, after, before):
    url = ARCTIC_URL.format(sub=sub, after=after, before=before)
    for _attempt in range(1, ARCTIC_MAX_TRIES + 1):
        body = _fetch_json(url, tries=1)
        if body is None:
            pass             # transport failure -> fall through to backoff
        else:
            data = body.get('data') or []
            if not body.get('error'):
                time.sleep(ARCTIC_DELAY_S)
                return data, True
        # 422 'Timeout. Maybe slow down a bit' or transport failure:
        # back off hard and retry the same page.
        wait = ARCTIC_DELAY_S * _attempt
        print(f'  .. arctic not ready (attempt {_attempt}); '
              f'backing off {wait:.0f}s', flush=True)
        time.sleep(wait)
    print('  !! arctic stayed unavailable after '
          f'{ARCTIC_MAX_TRIES} backoffs', flush=True)
    return [], False


PAGE_RETRY_CAP = 5
PAGE_RETRY_WAIT_S = 180.0


def _walk_source(source_page, sub, after, before, out, seen, log_every=5):
    """Walk `source_page(sub, after, before)` newest-first until the window's
    start or the source runs dry. A failed page is retried with growing
    waits -- a flaky fetch must never masquerade as end-of-coverage.
    Returns (posts_written, completed)."""
    written = 0
    cursor = before          # epoch upper bound; moves backward each page
    requests = 0
    while cursor > after:
        posts, ok = source_page(sub, after, cursor)
        requests += 1
        if not ok:
            # The source is flaky, not done: retry the SAME cursor with
            # growing waits before concluding the walk must stop.
            for attempt in range(1, PAGE_RETRY_CAP + 1):
                wait = PAGE_RETRY_WAIT_S * attempt
                print(f'  .. source unavailable; retry in {wait:.0f}s '
                      f'({attempt}/{PAGE_RETRY_CAP})', flush=True)
                time.sleep(wait)
                posts, ok = source_page(sub, after, cursor)
                if ok:
                    break
            if not ok:
                print('  !! source stayed unavailable; aborting the walk '
                      '(relaunching the run resumes from here)', flush=True)
                return written, False
        if not posts:
            break            # the source's coverage genuinely ends here
        oldest = None
        for post in posts:
            created = int(post.get('created_utc') or 0)
            oldest = created if oldest is None else min(oldest, created)
            pid = post.get('id')
            if not pid or pid in seen:
                continue
            seen.add(pid)
            out.write(json.dumps(_trim(post), ensure_ascii=False) + '\n')
            written += 1
        out.flush()
        if oldest is None or oldest <= after:
            break
        if oldest >= cursor:
            # No backward progress: every post on this page was already
            # on file (a resumed run re-covering its own boundary).
            # Walking further would spin forever.
            break
        cursor = oldest        # slight overlap is safe (dedup by id)
        if requests % log_every == 0:
            print(f'  {requests} requests, {written} posts, at '
                  f'{datetime.datetime.fromtimestamp(oldest, datetime.UTC)}',
                  flush=True)
    return written, True


def _sub_out_path(cfg, sub, end):
    root = cfg.get('output_dir')
    if not root:
        if cfg.get('mode', 'backfill') == 'daily':
            root = os.path.join(LIBRARY_DIR, 'ingested', 'sources', 'reddit',
                                end.strftime('%Y-%m-%d'))
        else:
            start = _utc_date(cfg['start'])
            root = os.path.join(LIBRARY_DIR, 'ingested', 'sources', 'reddit',
                                f'backfill_{start:%Y-%m-%d}__{end:%Y-%m-%d}')
    os.makedirs(root, exist_ok=True)
    return os.path.join(root, f'{sub}.jsonl')


def _existing_ids(out_path):
    """Ids already in the output file, so a relaunched run resumes by
    appending instead of rewriting."""
    ids = set()
    try:
        with open(out_path, encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    pid = json.loads(line).get('id')
                except json.JSONDecodeError:
                    continue       # tolerate a torn final line
                if pid:
                    ids.add(pid)
    except FileNotFoundError:
        pass
    return ids


def _run_sub(sub, cfg, start, end, cutoff):
    out_path = _sub_out_path(cfg, sub, end)
    seen = _existing_ids(out_path)   # resume: reruns append, never rewrite
    if seen:
        print(f'-- r/{sub}: resuming, {len(seen)} posts already on file',
              flush=True)
    daily = cfg.get('mode', 'backfill') == 'daily'
    print(f'== r/{sub} {"daily " if daily else ""}'
          f'{start:%Y-%m-%d} .. {end:%Y-%m-%d}', flush=True)
    complete = True
    n_total = 0
    if not daily and cutoff:
        print(f'-- pullpush leg (to {cutoff:%Y-%m-%d})', flush=True)
        with open(out_path, 'a', encoding='utf-8') as out:
            n_old, ok = _walk_source(_pullpush_page, sub, _epoch(start),
                                     _epoch(cutoff) + 1, out, seen)
        complete = complete and ok
        n_total += n_old
        print(f'   pullpush: {n_old} posts', flush=True)
    with open(out_path, 'a', encoding='utf-8') as out:
        n_new, ok = _walk_source(_arctic_page, sub,
                                 _epoch(start if daily else (cutoff or start)),
                                 _epoch(end) + 1, out, seen)
    complete = complete and ok
    n_total += n_new
    print(f'   arctic: {n_new} posts', flush=True)
    print(f'== r/{sub}: {n_total} posts -> {out_path} '
          f'{"(COMPLETE)" if complete else "(INCOMPLETE -- relaunch resumes)"}',
          flush=True)
    return n_total, complete


def main():
    if len(sys.argv) != 2 or sys.argv[1] in ('-h', '--help'):
        print(USAGE)
        return 0 if len(sys.argv) == 2 else 2
    with open(sys.argv[1], encoding='utf-8') as f:
        cfg = json.load(f)
    if not cfg.get('subs'):
        # An empty rotation retires the daily scan cleanly (operator
        # 2026-12-19: Muse/GrokBot dropped from the news-desk rotation).
        # A cron exit 0 keeps the run green; nothing is fetched.
        print('no subs configured; rotation empty -- nothing to ingest')
        return 0
    end = _utc_date(cfg['end']) if cfg.get('end') else \
        datetime.datetime.now(datetime.timezone.utc)
    start = (_utc_date(cfg['start']) if cfg.get('start') else
             end - datetime.timedelta(hours=24))
    cutoff = _utc_date(cfg['pullpush_until']) if cfg.get('pullpush_until') \
        else None
    total = 0
    complete = True
    for sub in cfg['subs']:
        n, ok = _run_sub(sub, cfg, start, end, cutoff)
        total += n
        complete = complete and ok
    print(f'total: {total} posts '
          f'{"(COMPLETE)" if complete else "(INCOMPLETE -- relaunch resumes)"}',
          flush=True)
    return 0 if complete else 3


if __name__ == '__main__':
    sys.exit(main())
