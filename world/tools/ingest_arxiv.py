#!/usr/bin/env python3
"""arXiv ingest for the think tank (operator, 2026-12-15).

Pulls paper metadata (id, title, abstract, authors, categories, dates) from
the arXiv Atom API for a caller-configured set of categories and a date
window on `submittedDate`. Works from datacenter IPs (unlike Reddit): no
credentials, plain HTTPS, arXiv's published politeness is ~3s between
requests.

Everything caller-specific lives in a JSON config file (the tool is
generic; the JSON is the operator's knob). Shape:

  {
    "categories": ["cs.AI", "cs.MA", "cs.CL"],  // required
    "mode": "backfill",                          // "backfill" (default)
    "start": "2026-09-01",                       // window start (UTC date)
    "end": "2026-12-15",                         // window end; default: now
    "output_dir": "..."                          // optional; default derived
  }

"mode": "daily" means papers submitted the previous UTC day (the arXiv
announcement cadence), into library/ingested/sources/arxiv/<date>.jsonl.

Output is JSONL, one trimmed paper per line, deduped by arXiv id. Relevance
ranking and distillation are downstream work -- ingest stays raw and
deterministic.
"""
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
LIBRARY_DIR = os.path.join(os.path.dirname(os.path.dirname(TOOLS_DIR)),
                           'library')

UA = 'think-tank-ingest/1.0 (operator tooling)'
API_URL = 'https://export.arxiv.org/api/query'

ATOM_NS = 'http://www.w3.org/2005/Atom'
ARXIV_NS = 'http://arxiv.org/schemas/atom'
OS_NS = 'http://a9.com/-/spec/opensearch/1.1/'

PAGE_SIZE = 100
REQUEST_DELAY_S = 10.0     # arXiv 429-throttles under its nominal 3s window
MAX_TRIES = 6
PAGE_RETRY_CAP = 4         # walk-level retries of one offset after _fetch_page
PAGE_RETRY_WAIT_S = 300.0
SEGMENT_DAYS = 14  # shallow offsets only: arXiv's endpoint 500s on deep
# `start` values (measured 2026-12-15: pages past ~10k 500 in storms,
# shallow pages are fine)

SUMMARY_MAX = 2000

USAGE = ('usage: ingest_arxiv.py <config.json>\n'
         'config keys: categories (required), mode backfill|daily, start, '
         'end, output_dir')


def _existing_ids(out_path):
    """arXiv ids already on file, so a relaunched run resumes by appending."""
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


def _utc_date(text):
    return datetime.datetime.fromisoformat(text).replace(
        tzinfo=datetime.timezone.utc)


def _query(category, seg_start, seg_end):
    """One shallow 14-day segment: cat + a submittedDate window, walked
    ascending from offset 0 so no query ever pages deep into the index."""
    window = (f'submittedDate:[{seg_start:%Y%m%d%H%M} '
              f'TO {seg_end:%Y%m%d%H%M}]')
    return urllib.parse.quote(f'cat:{category} AND {window}')


def _walk_pages(sq, out, seen, label):
    """One segment's page walk, ascending, until the segment's results are
    exhausted. Returns the number of papers written. A page that keeps
    failing is retried in place with growing waits before the walk aborts;
    a relaunch resumes from the file (id-deduped)."""
    written = 0
    start_offset = 0
    while True:
        body = None
        for attempt in range(1, PAGE_RETRY_CAP + 1):
            body = _fetch_page(sq, start_offset, sort='ascending')
            if body is not None:
                break
            wait = PAGE_RETRY_WAIT_S * attempt
            print(f'  .. page failed; retry in {wait:.0f}s '
                  f'({attempt}/{PAGE_RETRY_CAP})', flush=True)
            time.sleep(wait)
        if body is None:
            print(f'  !! {label}: page stayed unavailable; aborting the '
                  'walk (relaunching resumes from here)', flush=True)
            break
        try:
            root = ET.fromstring(body)
        except ET.ParseError as exc:
            print(f'  !! {label}: unparseable response: {exc}; aborting',
                  flush=True)
            break
        entries = root.findall(f'{{{ATOM_NS}}}entry')
        if not entries:
            break
        for entry in entries:
            paper = _entry_paper(entry)
            pid = paper['id']
            if not pid or pid in seen:
                continue
            seen.add(pid)
            out.write(json.dumps(paper, ensure_ascii=False) + '\n')
            written += 1
        out.flush()
        if len(entries) < PAGE_SIZE:
            break            # segment exhausted (ascending, filtered window)
        start_offset += PAGE_SIZE
        time.sleep(REQUEST_DELAY_S)
    return written


def _fetch_page(search_query, start_offset, tries=MAX_TRIES, sort='descending'):
    url = (f'{API_URL}?search_query={search_query}'
           f'&start={start_offset}&max_results={PAGE_SIZE}'
           f'&sortBy=submittedDate&sortOrder={sort}')
    for attempt in range(1, tries + 1):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA})
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.read()
        except (urllib.error.HTTPError, urllib.error.URLError,
                TimeoutError, OSError) as exc:
            code = getattr(exc, 'code', None)
            if attempt == tries:
                print(f'  !! giving up after {attempt} tries: {exc}',
                      flush=True)
                return None
            # 429 and 5xx are server-side pressure: wait in minutes, not
            # seconds -- arXiv recovers, aborting loses the whole walk.
            wait = (60.0 * attempt if code and (code == 429 or code >= 500)
                    else REQUEST_DELAY_S * 2 * attempt)
            print(f'  .. {exc}; retry in {wait:.0f}s', flush=True)
            time.sleep(wait)
    return None


def _entry_paper(entry):
    def _t(tag, ns=ATOM_NS):
        node = entry.find(f'{{{ns}}}{tag}')
        return (node.text or '').strip() if node is not None else ''

    def _dt(tag):
        raw = _t(tag)
        try:
            return datetime.datetime.fromisoformat(
                raw.replace('Z', '+00:00')).isoformat() if raw else None
        except ValueError:
            return raw or None

    primary = entry.find(f'{{{ARXIV_NS}}}primary_category')
    cats = [c.get('term') for c in entry.findall(f'{{{ATOM_NS}}}category')]
    pdf = next((l.get('href') for l in entry.findall(f'{{{ATOM_NS}}}link')
                if l.get('title') == 'pdf'), None)
    return {
        'id': _t('id'),
        'title': ' '.join(_t('title').split()),
        'summary': ' '.join(_t('summary').split())[:SUMMARY_MAX],
        'authors': [a.find(f'{{{ATOM_NS}}}name').text
                    for a in entry.findall(f'{{{ATOM_NS}}}author')
                    if a.find(f'{{{ATOM_NS}}}name') is not None],
        'primary_category': primary.get('term') if primary is not None
        else (cats[0] if cats else None),
        'categories': cats,
        'published': _dt('published'),
        'updated': _dt('updated'),
        'pdf': pdf,
    }


def run(cfg):
    categories = cfg.get('categories') or []
    if not categories:
        print(USAGE)
        return 2
    end = (_utc_date(cfg['end']) if cfg.get('end') else
           datetime.datetime.now(datetime.timezone.utc))
    if cfg.get('mode', 'backfill') == 'daily':
        # The day before: yesterday 00:00 UTC .. today 00:00 UTC.
        end = end.replace(hour=0, minute=0, second=0, microsecond=0)
        start = end - datetime.timedelta(days=1)
    else:
        start = _utc_date(cfg['start']) if cfg.get('start') else \
            end - datetime.timedelta(days=7)
    if cfg.get('output_dir'):
        out_dir = cfg['output_dir']
    else:
        out_dir = os.path.join(
            LIBRARY_DIR, 'ingested', 'sources', 'arxiv',
            end.strftime('%Y-%m-%d') if cfg.get('mode', 'backfill') == 'daily'
            else f'backfill_{start:%Y-%m-%d}__{end:%Y-%m-%d}')
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, 'papers.jsonl')

    seen = _existing_ids(out_path)   # resume: reruns append, never rewrite
    if seen:
        print(f'resuming: {len(seen)} papers already on file', flush=True)
    written = 0
    with open(out_path, 'a', encoding='utf-8') as out:
        # One category per query AND one shallow 14-day segment per query:
        # arXiv's endpoint 500s in storms on deep `start` offsets and on
        # multi-category OR queries (measured 2026-12-15), while shallow
        # single-cat date-windowed pages are reliable. Cross-listed papers
        # dedupe through `seen`.
        for category in categories:
            seg = start
            while seg < end:
                seg_end = min(seg + datetime.timedelta(days=SEGMENT_DAYS),
                              end)
                sq = _query(category, seg, seg_end)
                label = f'{category} {seg:%m-%d}..{seg_end:%m-%d}'
                n = _walk_pages(sq, out, seen, label)
                print(f'-- {label}: {n} papers written', flush=True)
                written += n
                seg = seg_end
    print(f'== {written} papers -> {out_path}', flush=True)
    return 0


def main():
    if len(sys.argv) != 2 or sys.argv[1] in ('-h', '--help'):
        print(USAGE)
        return 0 if len(sys.argv) == 2 else 2
    with open(sys.argv[1], encoding='utf-8') as f:
        cfg = json.load(f)
    return run(cfg)


if __name__ == '__main__':
    sys.exit(main())
