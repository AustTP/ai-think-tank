"""Vote-service quorum machinery: the screener, the two-rubric quorum
ballot with its id mapping and retry, the decided-status aggregation, model
resolution, JSON parsing, and the weekly publish/execute/summary helpers
(432_vote_service.py)."""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-vote-quorum-')
    _PATCHER = unittest.mock.patch.object(
        serve, 'DB_PATH', os.path.join(_TMP, 'votes.db'))
    _PATCHER.start()
    with serve._vote_db() as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS model_tiers ('
                     ' band TEXT PRIMARY KEY, slug TEXT)')
        conn.execute('INSERT OR REPLACE INTO model_tiers (band, slug)'
                     ' VALUES ("low", "paid-low")')
        conn.execute('INSERT OR REPLACE INTO model_tiers (band, slug)'
                     ' VALUES ("low2", "@freepool:low:x")')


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


def _seed(p, conn=None):
    with serve._vote_db() as c:
        c.execute(
            'INSERT OR REPLACE INTO vote_proposals (id, source, title,'
            ' claim, action, est_cost, confidence, cluster_hash, status,'
            ' ballot_week, decided_ts, created_ts)'
            ' VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
            (p['id'], p['source'], p['title'], p['claim'], p['action'],
             p['est_cost'], p['confidence'], p['cluster_hash'],
             p['status'], p['ballot_week'], p['decided_ts'],
             p['created_ts']))


def _db_row_count(sql, args=()):
    with serve._vote_db() as conn:
        return conn.execute(sql, args).fetchone()[0]


class ParseJson(unittest.TestCase):
    def test_fenced_bare_and_embedded(self):
        self.assertEqual(serve._vote_parse_json('```json\n{"a": 1}\n```'),
                         {'a': 1})
        self.assertEqual(serve._vote_parse_json('{"a": 1}'), {'a': 1})
        self.assertEqual(serve._vote_parse_json(
            'prefix text [{"a": 1}] suffix'), [{'a': 1}])

    def test_none_and_junk_and_scalar(self):
        self.assertIsNone(serve._vote_parse_json(None))
        self.assertIsNone(serve._vote_parse_json(''))
        self.assertIsNone(serve._vote_parse_json('no brackets here'))
        self.assertIsNone(serve._vote_parse_json('{broken['))
        # a scalar inside braces-parse substrings still fails closed
        self.assertIsNone(serve._vote_parse_json('["half-open'))


class VoteModel(unittest.TestCase):
    def test_paid_slug_wins_and_free_overlay_falls_through(self):
        self.assertEqual(serve._vote_model('low'), 'paid-low')
        self.assertEqual(serve._vote_model('low2'), 'low2')
        self.assertEqual(serve._vote_model('no-such-band'), 'no-such-band')


class ChatOn(unittest.TestCase):
    def _chat(self, result):
        return unittest.mock.patch.object(serve, '_http_json',
                                          return_value=result)

    def test_reply_variants(self):
        with self._chat({'reply': ' hi there '}), \
            unittest.mock.patch.object(serve, '_vote_theo_key',
                                       return_value='k'):
            self.assertEqual(serve._vote_chat_on('low', [], 10), 'hi there')
        with self._chat({'error': 'bad'}), \
            unittest.mock.patch.object(serve, '_vote_theo_key',
                                       return_value='k'):
            self.assertIsNone(serve._vote_chat_on('low', [], 10))
        with self._chat('not a dict'), \
            unittest.mock.patch.object(serve, '_vote_theo_key',
                                       return_value='k'):
            self.assertIsNone(serve._vote_chat_on('low', [], 10))
        with self._chat({}), \
            unittest.mock.patch.object(serve, '_vote_theo_key',
                                       return_value='k'):
            self.assertIsNone(serve._vote_chat_on('low', [], 10))


class Screen(unittest.TestCase):
    def test_transport_failure_returns_none_without_ballot(self):
        with unittest.mock.patch.object(serve, '_vote_chat_on',
                                        return_value=None), \
            unittest.mock.patch.object(
                serve, '_vote_store_ballot') as store:
            self.assertIsNone(serve._vote_screen(_proposal()))
            store.assert_not_called()

    def test_verdict_pass_stores_a_noise_ballot(self):
        reply = json.dumps({'verdict': ' PASS ', 'reason': ''})
        with unittest.mock.patch.object(serve, '_vote_chat_on',
                                        return_value=reply), \
            unittest.mock.patch.object(
                serve, '_vote_store_ballot') as store:
            result = serve._vote_screen(_proposal('p9'))
        self.assertEqual(result, ('pass', 'no reason given'))
        store.assert_called_once_with('p9', 'screen', 'noise', 'pass',
                                      'no reason given')

    def test_junk_and_non_pass_verdicts_fail_closed(self):
        for reply in ('not json', json.dumps({'verdict': 'maybe'})):
            with unittest.mock.patch.object(serve, '_vote_chat_on',
                                            return_value=reply), \
                unittest.mock.patch.object(
                    serve, '_vote_store_ballot') as store:
                self.assertIsNone(serve._vote_screen(_proposal()))
                store.assert_not_called()
        # a non-string verdict raises inside _vote_screen itself; in
        # production the process pipeline's try/except defers the proposal
        with unittest.mock.patch.object(
                serve, '_vote_chat_on',
                return_value=json.dumps({'verdict': 42})), \
            unittest.mock.patch.object(
                serve, '_vote_store_ballot') as store:
            self.assertRaises(AttributeError, serve._vote_screen,
                              _proposal())
            store.assert_not_called()


class QuorumBallot(unittest.TestCase):
    def _run(self, reply, batch):
        with unittest.mock.patch.object(serve, '_vote_chat_on',
                                        return_value=reply):
            return serve._vote_quorum_ballot('novelty', 'N rubric', batch)

    def test_transport_and_shape_failures_return_none(self):
        batch = [_proposal('p1')]
        self.assertIsNone(self._run(None, batch))
        self.assertIsNone(self._run('"scalar"', batch))
        self.assertIsNone(self._run('{"a": 1}', batch))

    def test_numeric_ids_map_back_through_the_batch(self):
        batch = [_proposal('p1'), _proposal('p2')]
        reply = json.dumps([
            {'id': 2, 'vote': 'approve', 'reason': 'cheap'},
            {'id': 1, 'vote': 'reject', 'reason': 'done before'}])
        out = self._run(reply, batch)
        self.assertEqual(out, {'p1': ('reject', 'done before'),
                               'p2': ('approve', 'cheap')})

    def test_invalid_entries_are_skipped_and_blanks_default(self):
        batch = [_proposal('p1'), _proposal('p2'), _proposal('p3')]
        reply = json.dumps([
            {'id': 1, 'vote': 'Abstain', 'reason': 'x'},       # bad vote
            {'id': 99, 'vote': 'approve', 'reason': 'x'},      # no fallback
            {'id': 2, 'vote': 'approve'},                      # blank reason
            {'id': 3, 'vote': 'approve', 'reason': 'r' * 400}])
        out = self._run(reply, batch)
        self.assertEqual(list(out.keys()), ['p2', 'p3'])
        self.assertEqual(out['p2'], ('approve', 'no reason given'))
        self.assertEqual(len(out['p3'][1]), 300)

    def test_string_ids_fall_back_to_a_batch_id_match(self):
        batch = [_proposal('p7')]
        reply = json.dumps([{'id': 'p7', 'vote': 'reject',
                            'reason': 'dup'}])
        out = self._run(reply, batch)
        self.assertEqual(out, {'p7': ('reject', 'dup')})

    def test_all_invalid_yields_none(self):
        batch = [_proposal('p1')]
        reply = json.dumps([{'id': 1, 'vote': 'maybe', 'reason': 'x'}])
        self.assertIsNone(self._run(reply, batch))


class RunQuorum(unittest.TestCase):
    def _run(self, ballot_side_effect, passing):
        calls = []
        with unittest.mock.patch.object(
                serve, '_VOTE_RUBRICS',
                (('novelty', 'N rubric'), ('cost', 'C rubric'))), \
            unittest.mock.patch.object(
                serve, '_vote_quorum_ballot',
                side_effect=ballot_side_effect), \
            unittest.mock.patch.object(
                serve, '_vote_store_ballot',
                side_effect=lambda *a: calls.append(a)):
            return serve._vote_run_quorum(passing), calls

    def test_both_approve_files_the_proposal(self):
        def ballots(rubric, text, chunk):
            return {p['id']: ('approve', 'ok') for p in chunk}
        decided, calls = self._run(ballots, [_proposal('p1')])
        self.assertEqual(decided, [(_proposal('p1'), 'filed',
                                    'quorum approved (ok / ok)')])
        voters = sorted(f'{r}-voter' for r, _ in
                        (('novelty', 'N'), ('cost', 'C')))
        recorded = sorted(c[1] for c in calls)
        self.assertEqual(recorded, voters)

    def test_both_reject_and_split(self):
        def both_reject(rubric, text, chunk):
            return {p['id']: ('reject', 'no') for p in chunk}
        decided, _ = self._run(both_reject, [_proposal('p1')])
        self.assertEqual(decided[0][1], 'rejected')
        self.assertIn('quorum rejected', decided[0][2])

        def split(rubric, text, chunk):
            vote = 'approve' if rubric == 'novelty' else 'reject'
            return {p['id']: (vote, f'note-{rubric}') for p in chunk}
        decided, _ = self._run(split, [_proposal('p1')])
        self.assertEqual(decided[0][1], 'escalated')
        self.assertIn('novelty approve (note-novelty)', decided[0][2])
        self.assertIn('cost reject (note-cost)', decided[0][2])

    def test_missing_rubric_defers_after_the_transport_retry(self):
        def only_novelty(rubric, text, chunk):
            return ({p['id']: ('approve', 'ok') for p in chunk}
                    if rubric == 'novelty' else None)
        attempts = []
        with unittest.mock.patch.object(
                serve, '_VOTE_RUBRICS',
                (('novelty', 'N'), ('cost', 'C'))), \
            unittest.mock.patch.object(
                serve, '_vote_quorum_ballot',
                side_effect=lambda *a, _n=only_novelty:
                    (attempts.append(a[0]) or _n(*a))), \
            unittest.mock.patch.object(serve, '_vote_store_ballot'):
            decided = serve._vote_run_quorum([_proposal('p1')])
        self.assertEqual(attempts.count('cost'), 2)   # one retry
        self.assertEqual(decided[0][1], 'deferred')
        self.assertIn('cost voter unavailable', decided[0][2])

    def test_empty_passing_and_batch_chunking(self):
        decided, calls = self._run(
            lambda *a: {}, [])
        self.assertEqual((decided, calls), ([], []))
        batch = [_proposal('p%d' % i) for i in range(1, 4)]
        with unittest.mock.patch.object(serve, '_VOTE_BATCH', 2), \
            unittest.mock.patch.object(
                serve, '_VOTE_RUBRICS', (('novelty', 'N'), ('cost', 'C'))):
            self.assertEqual(serve._VOTE_BATCH, 2)

    def test_chunking_maps_rubrics_across_two_batches(self):
        batch = [_proposal('p%d' % i) for i in range(1, 4)]
        sizes = []

        def ballots(rubric, text, chunk):
            sizes.append((rubric, len(chunk)))
            return {p['id']: ('approve', 'ok') for p in chunk}

        with unittest.mock.patch.object(serve, '_VOTE_BATCH', 2), \
            unittest.mock.patch.object(
                serve, '_VOTE_RUBRICS',
                (('novelty', 'N'), ('cost', 'C'))), \
            unittest.mock.patch.object(
                serve, '_vote_quorum_ballot', side_effect=ballots), \
            unittest.mock.patch.object(serve, '_vote_store_ballot'):
            decided = serve._vote_run_quorum(batch)
        self.assertEqual(sizes, [('novelty', 2), ('novelty', 1),
                                 ('cost', 2), ('cost', 1)])
        self.assertEqual([d[1] for d in decided], ['filed'] * 3)


class WeekHelpers(unittest.TestCase):
    def test_week_key_shape(self):
        self.assertRegex(serve._vote_week_key(0.0), r'^\d{4}-W\d{2}$')

    def test_publish_moment_is_monday_nine_local(self):
        moment = serve._vote_publish_moment()
        lt = time.localtime(moment)
        self.assertEqual(lt.tm_wday, 0)
        self.assertEqual(lt.tm_hour, 9)

    def test_get_week_creates_then_returns(self):
        with serve._vote_db() as conn:
            conn.execute('DELETE FROM vote_weeks WHERE week_key = "wk-h"')
        first = serve._vote_get_week('wk-h')
        self.assertEqual(first['week_key'], 'wk-h')
        self.assertIsNone(first['published_ts'])
        again = serve._vote_get_week('wk-h')
        self.assertEqual(again['week_key'], 'wk-h')

    def test_ballot_paper_orders_by_created_ts(self):
        for pid, ts in (('b1', 3.0), ('b2', 1.0), ('b3', 2.0)):
            _seed(_proposal(pid, status='balloted', ballot_week='wk-p',
                            created_ts=ts, decided_ts=None))
        paper = serve._vote_ballot_paper('wk-p')
        self.assertEqual([p['id'] for p in paper], ['b2', 'b3', 'b1'])

    def test_week_summary_lines_and_empty(self):
        _seed(_proposal('s1', status='filed', ballot_week='wk-s'))
        summary = serve._vote_week_summary('wk-s')
        self.assertIn('[filed] Fix the thing', summary)
        with serve._vote_db() as conn:
            conn.execute('DELETE FROM vote_proposals WHERE ballot_week ='
                         ' "wk-empty"')
        self.assertEqual(serve._vote_week_summary('wk-empty'), '(no items)')


class Publish(unittest.TestCase):
    def setUp(self):
        self.delivered = []
        patcher = unittest.mock.patch.object(
            serve, '_vote_deliver',
            side_effect=lambda body, note: self.delivered.append(
                (body, note)))
        patcher.start()
        self.addCleanup(patcher.stop)
        with serve._vote_db() as conn:
            conn.execute('DELETE FROM vote_proposals')
            conn.execute('DELETE FROM vote_weeks')

    def _week(self, key):
        return serve._vote_get_week(key)

    def test_fresh_publish_moves_pendings_and_delivers(self):
        self._week('wk-a')
        _seed(_proposal('f1', status='pending', created_ts=1.0))
        rows = serve._vote_publish('wk-a', 'chief')
        self.assertEqual([r['id'] for r in rows], ['f1'])
        with serve._vote_db() as conn:
            status = conn.execute(
                'SELECT status, ballot_week FROM vote_proposals WHERE'
                ' id = "f1"').fetchone()
        self.assertEqual((status['status'], status['ballot_week']),
                         ('balloted', 'wk-a'))
        body, note = self.delivered[0]
        self.assertIn('Weekly vote ballot wk-a -- 1 item(s)', body)
        self.assertIn('published (1 item(s)); vote runs', note)

    def test_publish_with_no_pendings_still_announces(self):
        self._week('wk-a')
        rows = serve._vote_publish('wk-a', 'chief')
        self.assertEqual(rows, [])
        self.assertIn('no proposals were queued', self.delivered[0][0])

    def test_amendment_joins_the_open_ballot(self):
        self._week('wk-a')
        # f1 already went out with the first publish
        _seed(_proposal('f1', status='balloted', ballot_week='wk-a',
                        created_ts=1.0))
        with serve._vote_db() as conn:
            conn.execute('UPDATE vote_weeks SET published_ts = 1.0 WHERE'
                         ' week_key = "wk-a"')
        _seed(_proposal('f2', status='pending', created_ts=2.0))
        rows = serve._vote_publish('wk-a', 'chief')
        self.assertEqual([r['id'] for r in rows], ['f2'])
        self.assertIn('AMENDED -- 1 new item(s)', self.delivered[0][0])

    def test_amendment_with_nothing_new_returns_empty(self):
        self._week('wk-a')
        with serve._vote_db() as conn:
            conn.execute('UPDATE vote_weeks SET published_ts = 1.0 WHERE'
                         ' week_key = "wk-a"')
        self.assertEqual(serve._vote_publish('wk-a', 'chief'),
                         [])
        self.assertEqual(self.delivered, [])

    def test_week_closed_after_vote(self):
        self._week('wk-a')
        with serve._vote_db() as conn:
            conn.execute('UPDATE vote_weeks SET voted_ts = 1.0 WHERE'
                         ' week_key = "wk-a"')
        self.assertIsNone(serve._vote_publish('wk-a', 'chief'))


class Execute(unittest.TestCase):
    def setUp(self):
        self.delivered = []
        patcher = unittest.mock.patch.object(
            serve, '_vote_deliver',
            side_effect=lambda body, note: self.delivered.append(
                (body, note)))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.processed = []
        proc_patcher = unittest.mock.patch.object(
            serve, '_vote_process_items',
            side_effect=lambda rows: self.processed.append(list(rows)))
        proc_patcher.start()
        self.addCleanup(proc_patcher.stop)
        with serve._vote_db() as conn:
            conn.execute('DELETE FROM vote_proposals')
            conn.execute('DELETE FROM vote_weeks')
        serve._vote_get_week('wk-e')

    def _wait_closed(self, deadline=5.0):
        # voted_ts lands before the results mail, so wait on delivery
        end = time.time() + deadline
        while time.time() < end:
            if any('Vote results for wk-e' in body
                   for body, _note in self.delivered):
                return True
            time.sleep(0.05)
        return False

    def test_unpublished_week_refuses_to_execute(self):
        self.assertIsNone(serve._vote_execute('wk-e', 'chief'))

    def test_claim_moves_balloted_rows_and_closes_the_week(self):
        _seed(_proposal('e1', status='balloted', ballot_week='wk-e',
                        created_ts=1.0))
        with serve._vote_db() as conn:
            conn.execute('UPDATE vote_weeks SET published_ts = 1.0 WHERE'
                         ' week_key = "wk-e"')
        claimed = serve._vote_execute('wk-e', 'chief')
        self.assertEqual(claimed, 1)
        self.assertTrue(self._wait_closed())
        self.assertEqual(len(self.processed), 1)
        self.assertEqual(self.processed[0][0]['id'], 'e1')
        body, _note = self.delivered[-1]
        self.assertIn('Vote results for wk-e', body)
        with serve._vote_db() as conn:
            status = conn.execute('SELECT status FROM vote_proposals WHERE'
                                  ' id = "e1"').fetchone()
        self.assertEqual(status['status'], 'processing')
        # the week is closed: a second execute claims nothing
        self.assertIsNone(serve._vote_execute('wk-e', 'chief'))

    def test_execute_with_an_open_but_empty_ballot_claims_zero(self):
        with serve._vote_db() as conn:
            conn.execute('UPDATE vote_weeks SET published_ts = 1.0 WHERE'
                         ' week_key = "wk-e"')
        claimed = serve._vote_execute('wk-e', 'chief')
        self.assertEqual(claimed, 0)
        self.assertTrue(self._wait_closed())
        self.assertEqual(self.processed, [[]])
        self.assertIn('(no items)', self.delivered[-1][0])


if __name__ == '__main__':
    unittest.main()
