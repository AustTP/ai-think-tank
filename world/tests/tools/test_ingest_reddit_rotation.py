"""Rotation retirement: an empty subs list retires the daily Reddit scan
cleanly (operator, 2026-12-19: Muse/GrokBot dropped from the news-desk
rotation). The cron keeps exiting 0 so the run stays green; nothing is
fetched and no network call is attempted.

The fetch/walk machinery is covered in-process with urllib and sleeps
patched, so the whole tool runs offline and instantly."""
from __future__ import annotations

import datetime
import io
import json
import os
import urllib.error

import pytest

import tools.ingest_reddit as ir


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(ir.time, 'sleep', lambda *_a, **_k: None)
    monkeypatch.setattr(ir, 'PULLPUSH_DELAY_S', 0.0)
    monkeypatch.setattr(ir, 'ARCTIC_DELAY_S', 0.0)
    monkeypatch.setattr(ir, 'PAGE_RETRY_WAIT_S', 0.0)


class _Resp:
    def __init__(self, payload):
        self._raw = payload if isinstance(payload, bytes) \
            else json.dumps(payload).encode('utf-8')

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


def _post(pid, created):
    return {'id': pid, 'created_utc': created, 'title': f't{pid}',
            'selftext': 'x' * 5000, 'score': 1, 'num_comments': 0,
            'author': 'a', 'permalink': f'/p{pid}', 'over_18': False,
            'link_flair_text': None}


def test_trim_and_dates():
    dt = ir._utc_date('2026-12-15')
    assert dt.tzinfo is datetime.timezone.utc
    assert ir._epoch(dt) == int(dt.timestamp())
    out = ir._trim(_post('p1', 1000))
    assert len(out['selftext']) == ir.SELFTEXT_MAX
    assert ir._trim({'id': 'p2'})['selftext'] is None


def test_fetch_json_retries_then_succeeds(monkeypatch):
    calls = {'n': 0}

    def flaky(*_a, **_k):
        calls['n'] += 1
        if calls['n'] == 1:
            raise urllib.error.HTTPError('u', 500, 'oops', {},
                                         io.BytesIO(b''))
        if calls['n'] == 2:
            return _Resp(b'not json')      # torn body -> JSONDecodeError
        return _Resp({'ok': True})

    monkeypatch.setattr(ir.urllib.request, 'urlopen', flaky)
    assert ir._fetch_json('https://x.test') == {'ok': True}
    assert calls['n'] == 3


def test_fetch_json_gives_up(monkeypatch):
    def down(*_a, **_k):
        raise urllib.error.URLError('down')

    monkeypatch.setattr(ir.urllib.request, 'urlopen', down)
    assert ir._fetch_json('https://x.test', tries=2, delay=0.0) is None


def test_pullpush_page(monkeypatch):
    monkeypatch.setattr(ir, '_fetch_json',
                        lambda _u, **_k: {'data': [_post('a', 5)]})
    posts, ok = ir._pullpush_page('s', 0, 10)
    assert ok and posts[0]['id'] == 'a'
    monkeypatch.setattr(ir, '_fetch_json', lambda _u, **_k: None)
    assert ir._pullpush_page('s', 0, 10) == ([], False)


def test_arctic_page_success_error_loop_and_exhaustion(monkeypatch):
    monkeypatch.setattr(ir, '_fetch_json',
                        lambda _u, **_k: {'data': [_post('b', 5)]})
    posts, ok = ir._arctic_page('s', 0, 10)
    assert ok and posts[0]['id'] == 'b'

    seq = [{'error': 'Timeout. Maybe slow down a bit'}] \
        * (ir.ARCTIC_MAX_TRIES - 1)
    seq.append({'data': [_post('c', 5)]})
    it = iter(seq)
    monkeypatch.setattr(ir, '_fetch_json', lambda _u, **_k: next(it))
    posts, ok = ir._arctic_page('s', 0, 10)
    assert ok and posts[0]['id'] == 'c'

    monkeypatch.setattr(ir, '_fetch_json',
                        lambda _u, **_k: {'error': 'Timeout'})
    assert ir._arctic_page('s', 0, 10) == ([], False)


class _FakeOut:
    def __init__(self):
        self.lines = []

    def write(self, line):
        self.lines.append(line)

    def flush(self):
        pass


def test_walk_source_flow_and_dedup():
    pages = [([_post('a', 500), _post('b', 400)], True), ([], True)]

    def source(_sub, _after, _before):
        return pages.pop(0)

    out, seen = _FakeOut(), set()
    written, ok = ir._walk_source(source, 's', 100, 1000, out, seen,
                                  log_every=1)
    assert ok and written == 2 and seen == {'a', 'b'}
    assert {json.loads(line)['id'] for line in out.lines} == {'a', 'b'}


def test_walk_source_no_progress_stops():
    def source(_sub, _after, _before):
        return ([_post('a', 500)], True)

    out, seen = _FakeOut(), {'a'}
    written, ok = ir._walk_source(source, 's', 100, 1000, out, seen)
    assert ok and written == 0


def test_walk_source_oldest_at_or_below_after_stops():
    def source(_sub, _after, _before):
        return ([_post('a', 50)], True)

    out, seen = _FakeOut(), set()
    written, ok = ir._walk_source(source, 's', 100, 1000, out, seen)
    assert ok and written == 1


def test_walk_source_retries_then_reports_incomplete(monkeypatch):
    monkeypatch.setattr(ir, 'PAGE_RETRY_CAP', 2)
    calls = {'n': 0}

    def source(_sub, _after, _before):
        calls['n'] += 1
        return ([], False)

    out, seen = _FakeOut(), set()
    written, ok = ir._walk_source(source, 's', 100, 1000, out, seen)
    assert not ok and written == 0 and calls['n'] == 3


def test_sub_out_path(tmp_path, monkeypatch):
    monkeypatch.setattr(ir, 'LIBRARY_DIR', str(tmp_path))
    end = ir._utc_date('2026-12-15')
    assert ir._sub_out_path({'output_dir': str(tmp_path / 'custom')},
                            's', end).endswith('custom/s.jsonl')
    assert (tmp_path / 'custom').is_dir()
    assert '2026-12-15' in ir._sub_out_path({'mode': 'daily'}, 's', end)
    assert 'backfill_2026-09-01__2026-12-15' in ir._sub_out_path(
        {'start': '2026-09-01'}, 's', end)


def test_existing_ids(tmp_path):
    p = tmp_path / 'out.jsonl'
    assert ir._existing_ids(str(p)) == set()
    p.write_text('{"id": "a"}\n{broken\n\n{"id": "b"}\n', encoding='utf-8')
    assert ir._existing_ids(str(p)) == {'a', 'b'}


def test_run_sub_daily_backfill_and_incomplete(tmp_path, monkeypatch):
    monkeypatch.setattr(ir, 'LIBRARY_DIR', str(tmp_path))
    calls = []

    def fake_walk(source_page, *_a, **_k):
        calls.append(source_page.__name__)
        return 3, True

    monkeypatch.setattr(ir, '_walk_source', fake_walk)
    n, ok = ir._run_sub('s', {'mode': 'daily'},
                        ir._utc_date('2026-12-14'),
                        ir._utc_date('2026-12-15'), None)
    assert n == 3 and ok and calls == ['_arctic_page']
    n, ok = ir._run_sub('s', {'start': '2026-12-14'},
                        ir._utc_date('2026-12-14'),
                        ir._utc_date('2026-12-15'),
                        ir._utc_date('2026-12-14'))
    assert n == 6 and calls[-2:] == ['_pullpush_page', '_arctic_page']
    monkeypatch.setattr(ir, '_walk_source', lambda *a, **k: (0, False))
    _n, ok = ir._run_sub('s', {'mode': 'daily'},
                         ir._utc_date('2026-12-14'),
                         ir._utc_date('2026-12-15'), None)
    assert not ok


def test_run_sub_resumes_from_existing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(ir, 'LIBRARY_DIR', str(tmp_path))
    out_path = tmp_path / 'ingested' / 'sources' / 'reddit' / \
        '2026-12-15' / 's.jsonl'
    out_path.parent.mkdir(parents=True)
    out_path.write_text('{"id": "old"}\n', encoding='utf-8')
    monkeypatch.setattr(ir, '_walk_source',
                        lambda *a, **k: (0, True))
    n, ok = ir._run_sub('s', {'mode': 'daily'},
                        ir._utc_date('2026-12-14'),
                        ir._utc_date('2026-12-15'), None)
    assert n == 0 and ok


def test_main_dispatch(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(ir, 'LIBRARY_DIR', str(tmp_path))
    monkeypatch.setattr(ir.sys, 'argv', ['ingest_reddit.py'])
    assert ir.main() == 2
    assert 'usage' in capsys.readouterr().out.lower()
    monkeypatch.setattr(ir.sys, 'argv', ['ingest_reddit.py', '-h'])
    assert ir.main() == 0
    capsys.readouterr()

    cfgp = tmp_path / 'c.json'
    cfgp.write_text('{"subs": []}', encoding='utf-8')
    monkeypatch.setattr(ir.sys, 'argv', ['x', str(cfgp)])
    assert ir.main() == 0
    assert 'rotation empty' in capsys.readouterr().out

    monkeypatch.setattr(ir, '_run_sub', lambda *a, **k: (7, True))
    cfgp.write_text('{"subs": ["s"]}', encoding='utf-8')
    assert ir.main() == 0
    assert '7 posts' in capsys.readouterr().out

    cfgp.write_text(json.dumps({'subs': ['s'], 'start': '2026-12-14',
                                'end': '2026-12-15',
                                'pullpush_until': '2026-12-14'}),
                    encoding='utf-8')
    assert ir.main() == 0
    monkeypatch.setattr(ir, '_run_sub', lambda *a, **k: (2, False))
    assert ir.main() == 3


def test_daily_config_carries_no_retired_subs():
    cfg_path = os.path.join(os.path.dirname(ir.__file__),
                            'ingest_reddit.daily.json')
    with open(cfg_path, encoding='utf-8') as f:
        cfg = json.load(f)
    retired = {s.lower() for s in ('muse', 'grokbot')}
    assert not retired.intersection(s.lower() for s in cfg.get('subs', []))
