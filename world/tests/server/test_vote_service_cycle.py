"""Vote-service cycle tests: the propose/weekly/publish/run/veto/
ballots endpoints, the process_items pipeline branches, and execute's
background-thread claim (432_vote_service.py)."""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-vote-cycle-')
    _PATCHER = unittest.mock.patch.object(
        serve, 'DB_PATH', os.path.join(_TMP, 'votes.db'))
    _PATCHER.start()
    with serve._vote_db() as conn:
        # real schema comes from _vote_db itself; only the tier seed is ours
        conn.execute('CREATE TABLE IF NOT EXISTS model_tiers ('
                     ' band TEXT PRIMARY KEY, slug TEXT)')
        conn.execute('INSERT OR REPLACE INTO model_tiers (band, slug)'
                     ' VALUES ("low", "paid-low")')


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


def _proposal(pid='p1', **over):
    p = {'id': pid, 'source': 'reddit/r/x', 'title': 'Fix the thing',
         'claim': 'It is broken', 'action': 'Patch it',
         'est_cost': 1.5, 'confidence': 0.6,
         'cluster_hash': serve._vote_cluster_hash('Fix the thing',
                                                  'It is broken'),
         'status': 'pending', 'ballot_week': None, 'decided_ts': None,
         'created_ts': 1.0}
    p.update(over)
    return p


def _seed(p):
    with serve._vote_db() as conn:
        conn.execute(
            'INSERT OR REPLACE INTO vote_proposals (id, source, title,'
            ' claim, action, est_cost, confidence, cluster_hash, status,'
            ' ballot_week, decided_ts, created_ts)'
            ' VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
            (p['id'], p['source'], p['title'], p['claim'], p['action'],
             p['est_cost'], p['confidence'], p['cluster_hash'],
             p['status'], p['ballot_week'], p['decided_ts'],
             p['created_ts']))


def _status(pid):
    with serve._vote_db() as conn:
        return conn.execute('SELECT status FROM vote_proposals WHERE'
                            ' id = ?', (pid,)).fetchone()['status']


class Endpoints(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(serve.app)
        self.actor = unittest.mock.patch.object(serve, '_vote_actor',
                                                return_value='theo')
        self.actor.start()
        self.addCleanup(self.actor.stop)
        # the deny-by-default middleware gates before the handler runs
        self.mid = unittest.mock.patch.object(serve, 'verify_session',
                                              return_value=True)
        self.mid.start()
        self.addCleanup(self.mid.stop)
        with serve._vote_db() as conn:
            conn.execute('DELETE FROM vote_proposals')
            conn.execute('DELETE FROM vote_weeks')

    def test_propose_validations(self):
        res = self.client.post('/api/vote/propose',
                               json={'title': '', 'action': ''})
        self.assertEqual(res.status_code, 400)
        bad = self.client.post('/api/vote/propose', content=b'{bad',
                               headers={'content-type': 'application/json'})
        self.assertEqual(bad.status_code, 400)

    def test_propose_duplicate_window(self):
        res = self.client.post('/api/vote/propose', json={
            'title': 'Fix the thing', 'claim': 'It is broken',
            'action': 'Patch it'})
        self.assertEqual(res.status_code, 200)
        pid = res.json()['proposalId']
        dup = self.client.post('/api/vote/propose', json={
            'title': 'Fix the thing', 'claim': 'It is broken',
            'action': 'Patch it'})
        self.assertEqual(dup.json()['duplicateOf'], pid)
        self.assertEqual(_status(pid), 'pending')

    def test_propose_clamps_cost_and_confidence(self):
        res = self.client.post('/api/vote/propose', json={
            'title': 'T', 'action': 'A', 'estCost': 5000,
            'confidence': 9})
        body = res.json()
        self.assertTrue(body['ok'])
        with serve._vote_db() as conn:
            row = conn.execute('SELECT est_cost, confidence FROM'
                               ' vote_proposals WHERE id = ?',
                               (body['proposalId'],)).fetchone()
        self.assertEqual(row['est_cost'], 1000.0)
        self.assertEqual(row['confidence'], 1.0)

    def test_weekly_collecting_then_publishing(self):
        week = serve._vote_week_key()
        # a future publish moment (Monday is almost always past already)
        with unittest.mock.patch.object(serve, '_vote_publish_moment',
                                        return_value=time.time() + 100000):
            res = self.client.post('/api/vote/weekly')
        self.assertEqual(res.json()['phase'], 'collecting')
        with unittest.mock.patch.object(serve, '_vote_publish_moment',
                                        return_value=time.time() - 10), \
                unittest.mock.patch.object(serve, '_vote_publish',
                                           return_value=[]) as pub:
            res = self.client.post('/api/vote/weekly')
        self.assertEqual(res.json()['phase'], 'published')
        pub.assert_called_once()
        self.assertEqual(pub.call_args[0][0], week)

    def test_weekly_ballot_open_then_voting(self):
        week = serve._vote_week_key()
        with serve._vote_db() as conn:
            conn.execute('INSERT OR REPLACE INTO vote_weeks (week_key,'
                         ' published_ts, voted_ts) VALUES (?, ?, ?)',
                         (week, time.time() - 3600, None))
        res = self.client.post('/api/vote/weekly')
        self.assertEqual(res.json()['phase'], 'ballot-open')
        with serve._vote_db() as conn:
            conn.execute('UPDATE vote_weeks SET published_ts = ? WHERE'
                         ' week_key = ?', (time.time() - 200000, week))
        with unittest.mock.patch.object(
                serve, '_vote_execute', return_value=3) as ex:
            res = self.client.post('/api/vote/weekly')
        self.assertEqual(res.json()['phase'], 'voting')
        ex.assert_called_once_with(week, 'scheduled')
        with serve._vote_db() as conn:
            conn.execute('UPDATE vote_weeks SET voted_ts = ? WHERE'
                         ' week_key = ?', (time.time(), week))
        res = self.client.post('/api/vote/weekly')
        self.assertEqual(res.json()['phase'], 'done')

    def test_publish_requires_authority(self):
        with unittest.mock.patch.object(serve, '_vote_authority',
                                        return_value=('theo', False)):
            res = self.client.post('/api/vote/publish')
        self.assertEqual(res.status_code, 403)

    def test_publish_early(self):
        _seed(_proposal('p9'))
        week = serve._vote_week_key()
        # Pinned: publishing does NOT create the week row; _vote_get_week
        # (the weekly tick) materializes it, and only then does publish
        # stamp published_ts on it.
        serve._vote_get_week(week)
        with unittest.mock.patch.object(serve, '_vote_authority',
                                        return_value=('theo', True)):
            res = self.client.post('/api/vote/publish')
            self.assertEqual(res.json()['published'], 1)
            self.assertIsNotNone(serve._vote_get_week(week)['published_ts'])
            # second publish is an AMENDMENT (empty -> 0 new items)
            again = self.client.post('/api/vote/publish')
        self.assertEqual(again.json()['published'], 0)
        # after the week has voted, publishing is refused with a note
        with serve._vote_db() as conn:
            conn.execute('UPDATE vote_weeks SET voted_ts = ? WHERE'
                         ' week_key = ?', (time.time(), week))
        with unittest.mock.patch.object(serve, '_vote_authority',
                                        return_value=('theo', True)):
            res = self.client.post('/api/vote/publish')
        self.assertIn('already published',
                      str(res.json()), res.text)

    def test_run_requires_authority_and_guards(self):
        _seed(_proposal('p1'))
        week = serve._vote_week_key()
        with serve._vote_db() as conn:
            conn.execute('INSERT OR REPLACE INTO vote_weeks (week_key,'
                         ' published_ts, voted_ts) VALUES (?, ?, ?)',
                         (week, time.time() - 10, None))
        with unittest.mock.patch.object(serve, '_vote_authority',
                                        return_value=('theo', False)):
            res = self.client.post('/api/vote/run')
        self.assertEqual(res.status_code, 403)
        with unittest.mock.patch.object(serve, '_vote_authority',
                                        return_value=('theo', True)), \
                unittest.mock.patch.object(serve, '_vote_execute',
                                           return_value=None):
            res = self.client.post('/api/vote/run')
        self.assertEqual(res.status_code, 200)
        self.assertIn('nothing left', res.json().get('note', ''))

    def test_veto_happy_and_guards(self):
        week = serve._vote_week_key()
        _seed(_proposal('pv', status='balloted', ballot_week=week))
        _seed(_proposal('pw', status='pending', ballot_week=week))
        mailed = []
        with unittest.mock.patch.object(serve, '_vote_authority',
                                        return_value=('theo', True)), \
                unittest.mock.patch.object(
                    serve, '_vote_mail',
                    side_effect=lambda to, text: mailed.append(to)):
            # not on ballot
            res = self.client.post('/api/vote/veto',
                                   json={'proposalId': 'ghost'})
            self.assertEqual(res.status_code, 404)
            # wrong status
            res = self.client.post('/api/vote/veto',
                                   json={'proposalId': 'pw'})
            self.assertEqual(res.status_code, 409)
            # happy
            res = self.client.post('/api/vote/veto',
                                   json={'proposalId': 'pv',
                                         'reason': 'done already'})
        self.assertEqual(res.json()['status'], 'vetoed')
        self.assertEqual(_status('pv'), 'vetoed')
        self.assertEqual(mailed, ['ruth'])

    def test_ballots_endpoint(self):
        with serve._vote_db() as conn:
            conn.execute('INSERT INTO vote_ballots (proposal_id, voter,'
                         ' rubric, vote, reason, ts)'
                         ' VALUES (?, ?, ?, ?, ?, ?)',
                         ('p1', 'voter1', 'novelty', 'yes', 'ok', 1.0))
        res = self.client.get('/api/vote/ballots?proposalId=p1')
        self.assertEqual(res.json()['ballots'][0]['voter'], 'voter1')
        res = self.client.get('/api/vote/ballots')
        self.assertEqual(res.status_code, 400)


class ProcessItems(unittest.TestCase):
    def _run(self, rows):
        statuses, mails = [], []
        with unittest.mock.patch.object(
                serve, '_vote_mail',
                side_effect=lambda to, text: mails.append((to, text))), \
                unittest.mock.patch.object(
                    serve, '_vote_decide',
                    side_effect=lambda p, status, note:
                    statuses.append((p['id'], status, note))):
            serve._vote_process_items(rows)
        return statuses, mails

    def test_expensive_escalates_without_voting(self):
        statuses, mails = self._run([_proposal('pe', est_cost=25.0)])
        self.assertEqual(statuses[0][1], 'escalated')
        self.assertIn('VOTE ESCALATION', mails[0][1])

    def test_high_confidence_auto_files(self):
        statuses, mails = self._run([_proposal(
            'pf', confidence=0.9, est_cost=1.0)])
        self.assertEqual(statuses[0][1], 'filed')
        self.assertIn('FILE (high-confidence', mails[0][1])

    def test_screen_reject(self):
        with unittest.mock.patch.object(
                serve, '_vote_screen', return_value=('reject', 'spam')):
            statuses, _ = self._run([_proposal('pr')])
        self.assertEqual(statuses[0][1], 'screened_out')
        self.assertIn('spam', statuses[0][2])

    def test_quorum_passing_files(self):
        with unittest.mock.patch.object(
                serve, '_vote_screen', return_value=('pass', 'ok')), \
                unittest.mock.patch.object(
                    serve, '_vote_run_quorum',
                    return_value=[(_proposal('pq'), 'filed', 'yes 2/2')]):
            statuses, mails = self._run([_proposal('pq')])
        self.assertEqual(statuses[0][1], 'filed')
        self.assertIn('quorum approved', mails[0][1])

    def test_bad_row_defers_without_killing_batch(self):
        with unittest.mock.patch.object(
                serve, '_vote_screen',
                side_effect=RuntimeError('boom')):
            statuses, _ = self._run([_proposal('px')])
        self.assertEqual(statuses[0][1], 'deferred')
        self.assertIn('processing error', statuses[0][2])


class Execute(unittest.TestCase):
    def test_execute_claims_week_and_runs_background(self):
        week = serve._vote_week_key()
        with serve._vote_db() as conn:
            conn.execute('INSERT OR REPLACE INTO vote_weeks (week_key,'
                         ' published_ts, voted_ts) VALUES (?, ?, ?)',
                         (week, time.time(), None))
        _seed(_proposal('pb', status='balloted', ballot_week=week))
        done = threading.Event()

        def fake_process(rows):
            done.set()
        with unittest.mock.patch.object(
                serve, '_vote_process_items',
                side_effect=fake_process):
            n = serve._vote_execute(week, 'theo')
        self.assertEqual(n, 1)
        self.assertTrue(done.wait(timeout=5))
        with serve._vote_db() as conn:
            row = conn.execute('SELECT voted_ts FROM vote_weeks WHERE'
                               ' week_key = ?', (week,)).fetchone()
        self.assertIsNotNone(row['voted_ts'])


if __name__ == '__main__':
    unittest.main()
