"""Coverage-gap tests for serve_parts/432_vote_service.py.

The service-local vote database is a plain SQLite handle on serve.DB_PATH,
so this module redirects DB_PATH into a throwaway file and exercises the
pure helpers plus the screen/ballot/publish paths with the model chat
mocked. No live HTTP, no real model calls.
"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import serve  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-cov-b1-432-')
    _PATCHER = unittest.mock.patch.object(
        serve, 'DB_PATH', os.path.join(_TMP, 'votes.db'))
    _PATCHER.start()
    with serve._vote_db() as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS model_tiers ('
                     ' band TEXT PRIMARY KEY, slug TEXT)')
        conn.execute('INSERT INTO model_tiers (band, slug) VALUES'
                     ' ("sublow", "paid-small")')
        conn.execute('INSERT INTO model_tiers (band, slug) VALUES'
                     ' ("low", "@free-pool-overlay")')


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


def _proposal(pid='p1', **overrides):
    p = {'id': pid, 'source': 'reddit/r/x', 'title': 'Fix the thing',
         'claim': 'It is broken', 'action': 'Patch it',
         'est_cost': 1.5, 'confidence': 0.9,
         'cluster_hash': serve._vote_cluster_hash('Fix the thing',
                                                  'It is broken'),
         'status': 'pending', 'decided_ts': None, 'created_ts': 1.0}
    p.update(overrides)
    return p


def _seed_proposal(p):
    with serve._vote_db() as conn:
        conn.execute(
            'INSERT OR REPLACE INTO vote_proposals (id, source, title,'
            ' claim, action, est_cost, confidence, cluster_hash, status,'
            ' decided_ts, created_ts) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
            (p['id'], p['source'], p['title'], p['claim'], p['action'],
             p['est_cost'], p['confidence'], p['cluster_hash'],
             p['status'], p['decided_ts'], p['created_ts']))


# ---- pure helpers ----

def test_parse_json_variants():
    assert serve._vote_parse_json('{"verdict": "pass"}') == {'verdict': 'pass'}
    assert serve._vote_parse_json('```json\n{"verdict": "pass"}\n```') == {
        'verdict': 'pass'}
    assert serve._vote_parse_json('The verdict: [{"id": 1}] and more prose'
                                  ) == [{'id': 1}]
    assert serve._vote_parse_json('') is None
    assert serve._vote_parse_json(None) is None
    assert serve._vote_parse_json('no json here at all') is None
    assert serve._vote_parse_json('[{"id": broken]') is None


def test_cluster_hash_normalizes_and_is_stable():
    a = serve._vote_cluster_hash('Fix the Thing!', 'it  is broken')
    b = serve._vote_cluster_hash('FIX THE THING', 'ITISBROKEN')
    assert a == b
    assert len(a) == 16
    assert a != serve._vote_cluster_hash('Other', 'claim')


def test_proposal_text_format():
    text = serve._vote_proposal_text(_proposal(), 3)
    assert text.startswith('3. [p1] Fix the thing')
    assert 'claim: It is broken' in text
    assert 'estimated cost: $1.50' in text
    assert 'confidence: 0.90' in text


def test_week_key_and_publish_moment():
    ts = time.mktime((2026, 12, 14, 10, 0, 0, 0, 0, -1))  # a Monday
    assert serve._vote_week_key(ts) == '2026-W51'
    moment = serve._vote_publish_moment()
    lt = time.localtime(moment)
    assert lt.tm_wday == 0
    assert lt.tm_hour == serve._VOTE_PUBLISH_HOUR
    assert lt.tm_min == 0


# ---- service-local DB helpers ----

def test_vote_model_prefers_paid_slug():
    assert serve._vote_model('sublow') == 'paid-small'
    assert serve._vote_model('low') == 'low'      # @ overlay skipped
    assert serve._vote_model('unknown') == 'unknown'


def test_vote_get_week_is_idempotent():
    w1 = serve._vote_get_week('2030-W01')
    w2 = serve._vote_get_week('2030-W01')
    assert w1['week_key'] == '2030-W01'
    assert w1 == w2
    assert w1['published_ts'] is None


def test_vote_ballot_paper_filters_by_week():
    for pid, week in (('b1', '2031-W02'), ('b2', '2031-W02'),
                      ('b3', '2031-W03')):
        _seed_proposal(_proposal(pid, status='balloted'))
        with serve._vote_db() as conn:
            conn.execute('UPDATE vote_proposals SET ballot_week = ?'
                         ' WHERE id = ?', (week, pid))
    paper = serve._vote_ballot_paper('2031-W02')
    assert [p['id'] for p in paper] == ['b1', 'b2']


def test_vote_decide_and_store_ballot():
    p = _proposal('p2')
    _seed_proposal(p)
    serve._vote_decide(p, 'deferred', 'no quorum this time')
    with serve._vote_db() as conn:
        row = conn.execute('SELECT status FROM vote_proposals WHERE id = ?',
                           ('p2',)).fetchone()
    assert row['status'] == 'deferred'
    serve._vote_store_ballot('p2', 'novelty', 'novelty', 'approve', 'fine')
    with serve._vote_db() as conn:
        rows = conn.execute(
            'SELECT voter, rubric, vote FROM vote_ballots WHERE proposal_id'
            ' = "p2"').fetchall()
    assert [(r['voter'], r['vote']) for r in rows] == [('novelty', 'approve')]


def test_vote_week_summary_lines():
    _seed_proposal(_proposal('s1', status='approved'))
    with serve._vote_db() as conn:
        conn.execute('UPDATE vote_proposals SET ballot_week = ?'
                     ' WHERE id = "s1"', ('2032-W01',))
    summary = serve._vote_week_summary('2032-W01')
    assert '[approved]' in summary and 'Fix the thing' in summary
    assert serve._vote_week_summary('2032-W99') == '(no items)'


# ---- screen + quorum ballot (model mocked) ----

def test_screen_pass_stores_ballot():
    p = _proposal('sc1')
    with unittest.mock.patch.object(
            serve, '_vote_chat_on',
            return_value='```json\n{"verdict": "pass", "reason": "real"}'
                         '\n```') as chat:
        result = serve._vote_screen(p)
    assert result == ('pass', 'real')
    assert chat.call_count == 1
    with serve._vote_db() as conn:
        row = conn.execute('SELECT voter, vote FROM vote_ballots WHERE'
                           ' proposal_id = "sc1"').fetchone()
    assert (row['voter'], row['vote']) == ('screen', 'pass')


def test_screen_reject_and_bad_verdicts():
    p = _proposal('sc2')
    with unittest.mock.patch.object(
            serve, '_vote_chat_on',
            return_value='{"verdict": "REJECT", "reason": "noise"}'):
        assert serve._vote_screen(p) == ('reject', 'noise')
    with unittest.mock.patch.object(
            serve, '_vote_chat_on',
            return_value='{"verdict": "maybe"}'):
        assert serve._vote_screen(p) is None
    with unittest.mock.patch.object(
            serve, '_vote_chat_on', return_value=None):
        assert serve._vote_screen(p) is None


def test_quorum_ballot_maps_numeric_and_string_ids():
    batch = [_proposal('q1'), _proposal('q2')]
    reply = json.dumps([
        {'id': 1, 'vote': 'approve', 'reason': 'ok'},
        {'id': 'q2', 'vote': 'reject', 'reason': 'cost'},
        {'id': 3, 'vote': 'approve', 'reason': 'out of range'},
        {'id': 2, 'vote': 'maybe', 'reason': 'bad vote'},
        'not a dict',
    ])
    with unittest.mock.patch.object(serve, '_vote_chat_on',
                                    return_value=reply):
        out = serve._vote_quorum_ballot('novelty', 'rubric text', batch)
    assert out == {'q1': ('approve', 'ok'), 'q2': ('reject', 'cost')}
    with unittest.mock.patch.object(serve, '_vote_chat_on',
                                    return_value=None):
        assert serve._vote_quorum_ballot('novelty', 'rubric', batch) is None
    with unittest.mock.patch.object(serve, '_vote_chat_on',
                                    return_value='{"not": "a list"}'):
        assert serve._vote_quorum_ballot('novelty', 'rubric', batch) is None
    with unittest.mock.patch.object(serve, '_vote_chat_on',
                                    return_value='[{"id": 1, "vote": "x"}]'):
        assert serve._vote_quorum_ballot('novelty', 'rubric', batch) is None


# ---- publish / execute paths ----

def test_publish_moves_pendings_and_delivers():
    serve._vote_get_week('2033-W01')
    _seed_proposal(_proposal('pb1'))
    _seed_proposal(_proposal('pb2', status='approved'))
    with unittest.mock.patch.object(serve, '_vote_deliver') as delivered:
        rows = serve._vote_publish('2033-W01', 'player')
    assert [r['id'] for r in rows] == ['pb1']
    assert delivered.call_count == 1
    with serve._vote_db() as conn:
        week = dict(conn.execute('SELECT * FROM vote_weeks WHERE week_key'
                                 ' = "2033-W01"').fetchone())
    assert week['published_ts'] is not None
    # Second publish with nothing pending = amendment with no additions.
    with unittest.mock.patch.object(serve, '_vote_deliver') as delivered:
        rows = serve._vote_publish('2033-W01', 'player')
    assert rows == []
    assert delivered.call_count == 0
    # Publishing a closed week returns None.
    with serve._vote_db() as conn:
        conn.execute('UPDATE vote_weeks SET voted_ts = 99 WHERE week_key'
                     ' = "2033-W01"')
    assert serve._vote_publish('2033-W01', 'player') is None


def test_publish_empty_week_reports_no_vote():
    serve._vote_get_week('2034-W01')
    with unittest.mock.patch.object(serve, '_vote_deliver') as delivered:
        rows = serve._vote_publish('2034-W01', 'player')
    assert rows == []
    body = delivered.call_args[0][0]
    assert 'no proposals were queued' in body


def test_vote_authority_paths():
    request = unittest.mock.MagicMock()
    request.headers = {}
    request.cookies = {}
    with unittest.mock.patch.object(serve, 'verify_session',
                                    return_value=False), \
            unittest.mock.patch.object(serve, '_agent_id_for_key',
                                       return_value=None):
        assert serve._vote_actor(request) is None
        assert serve._vote_authority(request) == (None, False)
    with unittest.mock.patch.object(serve, 'verify_session',
                                    return_value=True), \
            unittest.mock.patch.object(serve, '_agent_id_for_key',
                                       return_value=None):
        assert serve._vote_actor(request) == 'player'
        assert serve._vote_authority(request) == ('player', True)
    with unittest.mock.patch.object(serve, 'verify_session',
                                    return_value=False), \
            unittest.mock.patch.object(serve, '_agent_id_for_key',
                                       return_value='ruth'), \
            unittest.mock.patch.object(
                serve, '_is_director_or_admin', return_value=True), \
            unittest.mock.patch.object(serve, 'get_state_from_db',
                                       return_value={'x': 1}):
        assert serve._vote_actor(request) == 'ruth'
        assert serve._vote_authority(request) == ('ruth', True)
    with unittest.mock.patch.object(serve, '_agent_id_for_key',
                                    return_value='ben'), \
            unittest.mock.patch.object(serve, 'get_state_from_db',
                                       side_effect=RuntimeError('boom')):
        assert serve._vote_authority(request) == ('ben', False)
