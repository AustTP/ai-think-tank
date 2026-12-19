"""News Desk (426, 2026-12-18): contract tests for the three channels.

1. A vote moves taste and NOTHING else (no card minted, no library write).
2. 'Work on' is the only path that mints, and the card carries the honesty
   instruction that the tank decides applicability.
3. Scoring honors taste weights; judge failure degrades to 'unjudged'.
"""
import asyncio
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402


class _FakeRequest:
    """Just enough of FastAPI's Request for the desk handlers: cookies,
    headers, and an async json()."""
    def __init__(self, body, cookies=None, headers=None):
        self._body = body
        self.cookies = cookies or {}
        self.headers = headers or {}

    async def json(self):
        return self._body


def _req(body, **kw):
    return _FakeRequest(body, **kw)


def _tmp_db_ctx(tmp_path):
    """Point serve.DB_PATH at a fresh sqlite file for the duration."""
    db_file = os.path.join(tmp_path, 'news_test.db')
    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    conn.execute('CREATE TABLE IF NOT EXISTS news_items '
                 '(id TEXT PRIMARY KEY, url TEXT, title TEXT, excerpt TEXT, '
                 'feed_id TEXT, topics TEXT, item_class TEXT, confidence REAL, '
                 'cost REAL, score REAL, first_seen REAL, status TEXT, '
                 'vote TEXT, assigned_task_id TEXT)')
    conn.execute('CREATE TABLE IF NOT EXISTS news_taste '
                 '(key TEXT PRIMARY KEY, weight REAL)')
    conn.execute('CREATE TABLE IF NOT EXISTS settings '
                 '(key TEXT PRIMARY KEY, value TEXT, updated_at REAL)')
    conn.commit()
    return db_file, conn


def _item(**over):
    base = {'id': 'u1', 'url': 'https://example.test/a', 'title': 'A paper',
            'excerpt': 'We show X', 'feed_id': 'arxiv_cs_cr',
            'topics': ['post-quantum'], 'item_class': 'signal',
            'confidence': 0.9, 'cost': 0.001, 'score': 0.0,
            'first_seen': serve.time.time(), 'status': 'new', 'vote': None,
            'assigned_task_id': None}
    base.update(over)
    return base


class NewsDeskTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_file, self.conn = _tmp_db_ctx(self.tmp.name)
        ctx = mock.patch.object(serve, 'DB_PATH', self.db_file)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.addCleanup(self.conn.close)
        self.addCleanup(self.tmp.cleanup)

    def _insert(self, item):
        self.conn.execute(
            'INSERT INTO news_items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (item['id'], item['url'], item['title'], item['excerpt'],
             item['feed_id'], serve.json.dumps(item['topics']),
             item['item_class'], item['confidence'], item['cost'],
             item['score'], item['first_seen'], item['status'], None, None))
        self.conn.commit()

    def _read(self, sql, *params):
        return self.conn.execute(sql, params).fetchall()

    def test_vote_moves_taste_and_no_mint(self):
        self._insert(_item())
        minted = []
        with mock.patch.object(serve, 'log_action'), \
                mock.patch.object(serve, '_news_assign_item',
                                  side_effect=lambda *a: minted.append(a)):
            serve._news_apply_vote(_item(), 'like')
        taste = {r['key']: r['weight'] for r in
                 self._read('SELECT key, weight FROM news_taste')}
        self.assertGreater(taste.get('topic:post-quantum', 0.0), 0.0)
        self.assertGreater(taste.get('source:arxiv_cs_cr', 0.0), 0.0)
        self.assertEqual(minted, [], 'a vote must never mint work')
        status, vote = self._read(
            'SELECT status, vote FROM news_items WHERE id = ?', 'u1')[0]
        self.assertEqual((status, vote), ('liked', 'like'))

    def test_dismiss_moves_taste_down(self):
        self._insert(_item(id='u2'))
        with mock.patch.object(serve, 'log_action'):
            serve._news_apply_vote(_item(id='u2'), 'dismiss')
        weight = self._read(
            "SELECT weight FROM news_taste WHERE key = 'topic:post-quantum'"
        )[0]['weight']
        self.assertLess(weight, 0.0)

    def test_assign_mints_one_card_with_honesty_instruction(self):
        import sim as sim_module
        minted = []
        with mock.patch.object(sim_module, 'queue_work',
                               side_effect=lambda state, items:
                               (minted.extend(items), ['task-1'])[1]):
            tasks = serve._news_assign_item({}, _item(), 'check versions')
        self.assertEqual(tasks, ['task-1'])
        self.assertEqual(len(minted), 1)
        card = minted[0]
        self.assertTrue(card['title'].startswith('[NEWS]'))
        self.assertIn('https://example.test/a', card['instructions'])
        self.assertIn('check versions', card['instructions'])
        self.assertTrue(card['feature'].startswith('news-desk:'))
        self.assertIn('Do not change tank configuration',
                      card['instructions'])

    def _cand(self, **over):
        base = {'feed_id': 'arxiv_cs_cr', 'title': 'A paper',
                'link': 'https://example.test/a', 'summary': 'We show X',
                'topics': ['post-quantum'],
                'ts': serve.time.time() * 1000}
        base.update(over)
        return base

    def test_scoring_honors_taste(self):
        item = self._cand()
        base = serve._news_score(item, 'signal', 0.9, {})
        boosted = serve._news_score(item, 'signal', 0.9,
                                    {'topic:post-quantum': 2.0})
        self.assertGreater(boosted, base)
        unjudged = serve._news_score(item, 'unjudged', 0.0, {})
        self.assertGreater(base, unjudged)

    def test_judge_failure_degrades_to_unjudged(self):
        with mock.patch.object(serve, '_call_openrouter_decision_sync',
                               side_effect=RuntimeError('model down')), \
                mock.patch.object(serve, 'log_action'):
            item_class, confidence, cost = serve._news_judge(self._cand())
        self.assertEqual((item_class, confidence, cost),
                         ('unjudged', 0.0, 0.0))

    def test_desk_pass_dedupes_across_feeds(self):
        # Same link in two feeds: one judged row, not two.
        now_ms = serve.time.time() * 1000
        feed = {'feed_a': [
            {'ts': now_ms, 'title': 'Same story', 'link': 'https://x/1',
             'summary': 's', 'matchedTopics': ['post-quantum']}],
            'feed_b': [
            {'ts': now_ms, 'title': 'Same story again', 'link': 'https://x/1',
             'summary': 's2', 'matchedTopics': []}]}
        with mock.patch.object(serve, '_RSS_BUFFER', feed), \
                mock.patch.object(serve, '_rss_recent',
                                  side_effect=lambda fid, max_items=10:
                                  feed[fid]), \
                mock.patch.object(serve, '_news_judge',
                                  side_effect=lambda it:
                                  ('signal', 0.8, 0.001)), \
                mock.patch.object(serve, 'log_action'), \
                mock.patch.object(serve, '_news_prune'):
            out = serve._news_desk_pass()
        self.assertEqual(out['judged'], 1, 'deduped: one decision for one story')
        self.assertEqual(out['kept'], 1)
        rows = self._read('SELECT id, item_class, confidence FROM news_items')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['item_class'], 'signal')

    def test_pin_writes_top_scored_item_and_double_taste(self):
        minted = []
        with mock.patch.object(serve, 'log_action'), \
                mock.patch.object(serve, 'verify_session', return_value=True), \
                mock.patch.object(serve, '_news_assign_item',
                                  side_effect=lambda *a: minted.append(a)), \
                mock.patch.object(serve, '_news_judge',
                                  side_effect=lambda it:
                                  ('signal', 0.8, 0.001)):
            serve.asyncio.run(serve.news_pin(_req({'url': 'https://x.test/p',
                                                   'note': 'from X',
                                                   'topics': ['rust']})))
        rows = self._read('SELECT * FROM news_items WHERE feed_id = ?',
                          'pinned')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['item_class'], 'signal')
        self.assertEqual(rows[0]['status'], 'new')
        self.assertGreater(rows[0]['score'], 1.0,
                           'pinned items must outrank plain signal')
        taste = {r['key']: r['weight'] for r in
                 self._read('SELECT key, weight FROM news_taste')}
        self.assertEqual(taste.get('topic:rust'), serve.NEWS_TASTE_STEP * 2)
        self.assertEqual(minted, [], 'pinning must not mint work')
        # Duplicate pin: no second row.
        with mock.patch.object(serve, 'log_action'), \
                mock.patch.object(serve, 'verify_session', return_value=True), \
                mock.patch.object(serve, '_news_judge',
                                  side_effect=AssertionError('rejudged')):
            out = serve.asyncio.run(
                serve.news_pin(_req({'url': 'https://x.test/p'})))
        self.assertTrue(out.body and b'alreadyPinned' in out.body)
        rows = self._read('SELECT * FROM news_items WHERE feed_id = ?',
                          'pinned')
        self.assertEqual(len(rows), 1)

    def test_pin_requires_session_or_token(self):
        with mock.patch.object(serve, 'verify_session', return_value=False):
            out = serve.asyncio.run(
                serve.news_pin(_req({'url': 'https://x.test/q'})))
        self.assertEqual(out.status_code, 403)

    def test_pin_authorized_by_token_header(self):
        with mock.patch.object(serve, 'verify_session', return_value=False), \
                mock.patch.object(serve, '_news_pin_token',
                                  return_value='tok-123'), \
                mock.patch.object(serve, 'log_action'), \
                mock.patch.object(serve, '_news_judge',
                                  side_effect=lambda it:
                                  ('signal', 0.8, 0.001)):
            req = _req({'url': 'https://x.test/t'})
            req.headers = {'x-operator-token': 'tok-123'}
            out = serve.asyncio.run(serve.news_pin(req))
        self.assertEqual(out.status_code, 200)

    def test_pin_rejects_non_http_url(self):
        with mock.patch.object(serve, 'verify_session', return_value=True):
            out = serve.asyncio.run(
                serve.news_pin(_req({'url': 'ftp://x'})))
        self.assertEqual(out.status_code, 400)

    def test_prune_retention_daily_river(self):
        now = serve.time.time()
        old_new = _item(id='old-new', first_seen=now - 25 * 3600,
                        item_class='signal', score=0.9)
        fresh_new = _item(id='fresh-new', first_seen=now - 2 * 3600,
                          item_class='signal', score=0.9)
        old_liked = _item(id='old-liked', first_seen=now - 30 * 3600,
                          status='liked', vote='like',
                          item_class='signal', score=0.9)
        dismissed = _item(id='dis', first_seen=now - 3600,
                          status='dismissed', vote='dismiss',
                          item_class='signal', score=0.9)
        for item in (old_new, fresh_new, old_liked, dismissed):
            self._insert(item)
        serve._news_prune()
        left = {r['id'] for r in
                self._read('SELECT id FROM news_items')}
        self.assertNotIn('old-new', left,
                         'unliked feed items expire after 24h')
        self.assertNotIn('dis', left,
                         'dismissed rows are deleted at once')
        self.assertIn('fresh-new', left)
        self.assertIn('old-liked', left, 'liked items persist')

    def test_prune_keeps_pinned_and_assigned_past_24h(self):
        now = serve.time.time()
        old_pinned = _item(id='old-pin', first_seen=now - 40 * 3600,
                           feed_id='pinned', item_class='pinned', score=2.0)
        old_assigned = _item(id='old-assign', first_seen=now - 30 * 3600,
                             status='assigned',
                             assigned_task_id='["task-9"]',
                             item_class='signal', score=0.9)
        for item in (old_pinned, old_assigned):
            self._insert(item)
        # A pin the judge called junk must STILL survive: the model may
        # disagree with the operator's explicit capture.
        self._insert(_item(id='pin-junk', first_seen=now - 3600,
                           feed_id='pinned', item_class='junk', score=0.0))
        self._insert(_item(id='feed-junk', first_seen=now - 3600,
                           feed_id='arxiv_cs_cr', item_class='junk',
                           score=0.0))
        serve._news_prune()
        left = {r['id'] for r in self._read('SELECT id FROM news_items')}
        self.assertIn('old-pin', left, 'pinned items persist')
        self.assertIn('old-assign', left,
                      'assigned items persist while work is in flight')
        self.assertIn('pin-junk', left,
                      'a pinned row is never auto-deleted as junk')
        self.assertNotIn('feed-junk', left,
                         'junk from feeds is deleted')

    def test_prune_cap_keeps_liked_beyond_limit(self):
        now = serve.time.time()
        # NEWS_KEEP_LIMIT + 10 low-scoring fresh feed items, one liked item
        # with a LOW score older than all of them.
        liked_low = _item(id='liked-low', first_seen=now - 3600,
                          status='liked', vote='like',
                          item_class='hype', confidence=0.4, score=0.1)
        self._insert(liked_low)
        for i in range(serve.NEWS_KEEP_LIMIT + 10):
            self._insert(_item(id=f'b{i}', first_seen=now,
                               item_class='facts', score=0.5 + i / 1000.0))
        serve._news_prune()
        left = {r['id'] for r in self._read('SELECT id FROM news_items')}
        self.assertIn('liked-low', left,
                      'the score cap must never drop liked items')
        self.assertEqual(
            len([i for i in left if i.startswith('b')]),
            serve.NEWS_KEEP_LIMIT)


if __name__ == '__main__':
    unittest.main()
