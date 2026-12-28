"""The forum API (server/serve_parts/468_forum_api.py): identity-bound
writes, credential-village scoping, and delegation to the sim rules.

Worker keys act inside their own village; the player and the admin cross the
boundary. A worker naming another village is refused before state is
touched. State is persisted to a throwaway temp DB (the a2a-protocol test
pattern -- no get_state_from_db mocking, so the write path runs for real).
"""
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve  # noqa: E402
import sim  # noqa: E402

_TMP_DIR = None
_PATCHER = None


def setUpModule():
    global _TMP_DIR, _PATCHER
    _TMP_DIR = tempfile.mkdtemp(prefix='think-tank-forum-api-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP_DIR, 'test.db'),
        THINK_TANK_DIR=_TMP_DIR,
        AGENTS_DIR=os.path.join(_TMP_DIR, 'agents'),
        LIBRARY_DIR=os.path.join(_TMP_DIR, 'library'),
        PASSPORT_PATH=os.path.join(_TMP_DIR, 'library', '.passport.json'),
        BROWSE_TRAIL_PATH=os.path.join(_TMP_DIR, 'browse_trail.json'),
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP_DIR, ignore_errors=True)


ROSTER = [
    {'id': 'theo', 'name': 'Theo', 'role': 'admin', 'isAdmin': True},
    {'id': 'ada', 'name': 'Ada', 'villageId': 'main'},
    {'id': 'vera', 'name': 'Vera', 'villageId': 'south'},
]


def _persist(**over):
    state = {
        'agentRoster': ROSTER,
        'agents': {a['id']: {'id': a['id'], 'name': a['name'],
                             'villageId': a.get('villageId') or 'main',
                             'mailbox': []} for a in ROSTER},
        'forum': {'threads': {}},
        'forumSeq': 0,
        'tasks': {},
        'memoryLedger': [],
        'wiki': {},
    }
    state.update(over)
    serve.save_state_to_db(state)
    return state


def _client():
    from starlette.testclient import TestClient
    return TestClient(serve.app)


class ForumApiBase(unittest.TestCase):
    def setUp(self):
        _persist()
        self.client = _client()
        self.keys = {a: serve.get_or_create_agent_key(a) for a in
                     ('ada', 'vera', 'theo')}

    def _as(self, agent_id):
        self.client.headers['X-Agent-Key'] = self.keys[agent_id]


class ReadScoping(ForumApiBase):
    def test_worker_reads_only_own_village(self):
        self._as('vera')
        r = self.client.get('/api/forum/threads?status=all')
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['villages'], ['south'])

    def test_player_and_admin_cross_villages(self):
        self.client.cookies.set(serve.SESSION_COOKIE_NAME,
                                serve.create_session())
        r = self.client.get('/api/forum/threads?status=all')
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.json()['villages'])
        self.client.headers.pop('X-Agent-Key', None)
        self.client.headers['X-Agent-Key'] = self.keys['theo']
        r = self.client.get('/api/forum/threads?status=all')
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.json()['villages'])

    def test_anonymous_read_is_refused(self):
        self.client.headers.pop('X-Agent-Key', None)
        r = self.client.get('/api/forum/threads')
        self.assertEqual(r.status_code, 401)


class ThreadWriteScoping(ForumApiBase):
    def test_worker_cannot_name_another_village(self):
        self._as('ada')
        r = self.client.post('/api/forum/thread', json={
            'title': 'T', 'body': 'B', 'villageId': 'south'})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(r.json()['error'], 'thread is in another village')

    def test_worker_creates_in_own_village_and_provenance_lands(self):
        self._as('ada')
        r = self.client.post('/api/forum/thread', json={
            'title': 'Router placement', 'body': 'One rack, both uplinks.',
            'board': 'commons', 'audience': ['Teller', 'Teller']})
        self.assertEqual(r.status_code, 200, r.text)
        thread = r.json()['thread']
        self.assertEqual(thread['villageId'], 'main')
        self.assertEqual(thread['audience'], ['Teller'])
        self.assertEqual(thread['author'], 'ada')
        state = serve.get_state_from_db()
        entries = [e for e in state['memoryLedger']
                   if e['pageId'] == f'{thread["id"]}#p1']
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]['actor'], 'ada')
        self.assertEqual(entries[0]['scope'], 'village')

    def test_reply_works_and_foreign_village_reply_refused(self):
        self._as('ada')
        r = self.client.post('/api/forum/thread', json={
            'title': 'T', 'body': 'Opening'})
        tid = r.json()['thread']['id']
        r2 = self.client.post('/api/forum/reply', json={
            'threadId': tid, 'body': 'Agreed, with a caveat.'})
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertEqual(len(r2.json()['thread']['posts']), 2)
        self._as('vera')
        r3 = self.client.post('/api/forum/reply', json={
            'threadId': tid, 'body': 'Hi from south'})
        self.assertEqual(r3.status_code, 400)
        self.assertEqual(r3.json()['error'], 'thread is in another village')

    def test_close_and_graduate(self):
        self._as('ada')
        r = self.client.post('/api/forum/thread', json={'title': 'T',
                                                        'body': 'B'})
        tid = r.json()['thread']['id']
        state = serve.get_state_from_db()
        state['tasks'] = {'task-7': {'id': 'task-7'}}
        serve.save_state_to_db(state)
        r2 = self.client.post('/api/forum/graduate', json={
            'threadId': tid, 'targetKind': 'task', 'targetId': 'task-7'})
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertEqual(r2.json()['thread']['status'], 'graduated')
        self.assertEqual(r2.json()['thread']['graduatedTo'],
                         {'kind': 'task', 'id': 'task-7'})
        # A graduated thread refuses further posts.
        r3 = self.client.post('/api/forum/reply', json={
            'threadId': tid, 'body': 'after'})
        self.assertEqual(r3.status_code, 400)
        self.assertEqual(r3.json()['error'], 'thread is graduated -- no further posts')
        # ---------------------------------------------------------------
        r4 = self.client.post('/api/forum/thread', json={'title': 'T2',
                                                         'body': 'B2'})
        tid2 = r4.json()['thread']['id']
        # A graduate target must exist, fail closed, BEFORE the thread is
        # spent -- the refusal leaves it open.
        self._as('ada')
        r6 = self.client.post('/api/forum/graduate', json={
            'threadId': tid2, 'targetKind': 'wiki', 'targetId': 'page-nope'})
        self.assertEqual(r6.status_code, 400)
        self.assertIn('not found', r6.json()['error'])
        state = serve.get_state_from_db()
        state['wiki'] = {'pages': {'page-x': {'id': 'page-x'}}}
        serve.save_state_to_db(state)
        r7 = self.client.post('/api/forum/graduate', json={
            'threadId': tid2, 'targetKind': 'wiki', 'targetId': 'page-x'})
        self.assertEqual(r7.status_code, 200, r7.text)
        self.assertEqual(r7.json()['thread']['graduatedTo']['id'], 'page-x')
        r8 = self.client.post('/api/forum/thread', json={'title': 'T3',
                                                         'body': 'B3'})
        tid3 = r8.json()['thread']['id']
        self._as('vera')
        self.assertEqual(self.client.post('/api/forum/close', json={
            'threadId': tid3, 'outcome': 'no'}).status_code, 400)
        self._as('ada')
        r5 = self.client.post('/api/forum/close', json={
            'threadId': tid3, 'outcome': 'verdict: no'})
        self.assertEqual(r5.status_code, 200)
        self.assertEqual(r5.json()['thread']['outcome'], 'verdict: no')
        self.assertEqual(r5.json()['thread']['closedBy'], 'ada')

    def test_malformed_and_auth_cases(self):
        self.client.headers.pop('X-Agent-Key', None)
        r = self.client.post('/api/forum/thread', json={'title': 'x',
                                                        'body': 'y'})
        self.assertEqual(r.status_code, 401)
        self._as('ada')
        r2 = self.client.post('/api/forum/thread', json={'title': 'x'})
        self.assertEqual(r2.status_code, 400)
        self.assertEqual(r2.json()['error'], 'title and body are required')
        self.assertEqual(sim.forum_threads(serve.get_state_from_db()), {})


class BoardCreationAndClearance(ForumApiBase):
    def test_worker_mints_a_custom_board_open_by_default(self):
        self._as('ada')
        r = self.client.post('/api/forum/board', json={
            'board': 'vault staff', 'label': 'Vault staff drills',
            'forRoles': ['Teller']})
        self.assertEqual(r.status_code, 200, r.text)
        board = r.json()['board']
        self.assertEqual(board['name'], 'vault_staff')
        self.assertEqual(board['minPost'], 0)
        self.assertIsNone(board['requiredClearance'])
        self.assertFalse(board['confidential'])
        # The minted board immediately accepts a worker thread.
        r2 = self.client.post('/api/forum/thread', json={
            'title': 'Rotation plan', 'body': 'B', 'board': 'vault_staff'})
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertEqual(r2.json()['thread']['board'], 'vault_staff')

    def test_worker_cannot_mint_a_gated_board(self):
        self._as('ada')
        r = self.client.post('/api/forum/board', json={
            'board': 'sneaky', 'minRead': 'admin'})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn('only the player or an admin', r.json()['error'])

    def test_board_catalog_lists_all_with_readability(self):
        self._as('theo')
        r = self.client.get('/api/forum/threads?status=all')
        self.assertEqual(r.status_code, 200)
        boards = {b['name']: b for b in r.json()['boards']}
        self.assertIn('commons', boards)
        self.assertIn('exec', boards)
        self.assertTrue(boards['commons']['readable'])

    def test_clearance_grant_and_revoke_are_operator_gated(self):
        from unittest import mock
        self._as('ada')
        r = self.client.post('/api/forum/clearance', json={
            'agentId': 'ada', 'clearance': 'grant-holders',
            'level': 'grant'})
        self.assertEqual(r.status_code, 401, r.text)
        with mock.patch.object(serve, '_operator_gate',
                               return_value=(True, 'player')):
            r2 = self.client.post('/api/forum/clearance', json={
                'agentId': 'ada', 'clearance': 'grant-holders',
                'level': 'grant'})
            self.assertEqual(r2.status_code, 200, r2.text)
            self.assertIn('grant-holders', r2.json()['forumClearances'])
            state = serve.get_state_from_db()
            entry = next(d for d in state['agentRoster']
                         if d.get('id') == 'ada')
            self.assertEqual(entry['forumClearances'], ['grant-holders'])
            # Unknown thread id: 400 (identity handled, refusals fail closed).
            r3 = self.client.post('/api/forum/reply', json={
                'threadId': 'none', 'body': 'x'})
            self.assertEqual(r3.status_code, 400)
            r4 = self.client.post('/api/forum/clearance', json={
                'agentId': 'ada', 'clearance': 'grant-holders',
                'level': 'revoke'})
            self.assertEqual(r4.status_code, 200)
            self.assertEqual(r4.json()['forumClearances'], [])
            r5 = self.client.post('/api/forum/clearance', json={
                'agentId': 'ghost', 'clearance': 'x', 'level': 'grant'})
            self.assertEqual(r5.status_code, 404)


if __name__ == '__main__':
    unittest.main()


class GlobalThreadScoping(unittest.TestCase):
    """Global boards (2026-12-28): a thread on a 'global': True board is
    readable by every village's worker through the API; a village thread
    stays invisible outside its village."""

    def setUp(self):
        _persist()
        self.client = _client()
        self.keys = {a: serve.get_or_create_agent_key(a) for a in
                     ('ada', 'vera')}
        import time as _time
        now = int(_time.time() * 1000)
        state = serve.get_state_from_db()
        threads = sim.forum_threads(state)
        threads['thread-g'] = {
            'id': 'thread-g', 'title': 'Model transport class', 'board': 'infra',
            'villageId': 'main', 'author': 'ada', 'createdAt': now,
            'status': 'open', 'global': True, 'confidential': False,
            'minRead': 0, 'posts': [{'n': 1, 'by': 'ada', 'at': now,
                                     'body': 'evidence'}], 'postSeq': 1,
            'audience': [],
        }
        threads['thread-v'] = {
            'id': 'thread-v', 'title': 'Village workflow', 'board': 'errors',
            'villageId': 'main', 'author': 'ada', 'createdAt': now,
            'status': 'open', 'confidential': False,
            'minRead': 0, 'posts': [{'n': 1, 'by': 'ada', 'at': now,
                                     'body': 'body'}], 'postSeq': 1,
            'audience': [],
        }
        serve.save_state_to_db(state)

    def test_global_thread_crosses_villages_in_the_api(self):
        self.client.headers['X-Agent-Key'] = self.keys['vera']
        r = self.client.get('/api/forum/threads?status=all')
        self.assertEqual(r.status_code, 200, r.text)
        ids = [t['id'] for t in r.json()['threads']]
        self.assertIn('thread-g', ids)
        self.assertNotIn('thread-v', ids)
        boards = {b['name']: b for b in r.json()['boards']}
        self.assertTrue(boards['infra']['global'])

    def test_global_board_reply_crosses_villages(self):
        self.client.headers['X-Agent-Key'] = self.keys['vera']
        r = self.client.post('/api/forum/reply', json={
            'threadId': 'thread-g', 'body': 'Same class in south.'})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.client.post('/api/forum/reply', json={
            'threadId': 'thread-v', 'body': 'Should not land.'})
        self.assertEqual(r.status_code, 400, r.text)
