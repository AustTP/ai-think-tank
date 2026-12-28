"""The agent forum sim helpers (village/sim_parts/125__forum.py).

Contract surface: pure state helpers for durable, village-bound,
provenance-tracked threads of worker deliberation. Village isolation, review
clocks, caps, and exit paths (close / graduate) are the tests that matter --
everything else is plumbing the API/executor lanes prove in their own tests.

Hermetic: pure state mutation only -- no DB, no serve import.
"""
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import sim  # noqa: E402

NOW = 1_800_000_000_000
REVIEW = sim.FORUM_REVIEW_DAYS * 24 * 60 * 60 * 1000


def _seed(**extra):
    state = {
        'agents': {
            'ada': {'id': 'ada', 'name': 'Ada', 'villageId': 'main',
                    'role': 'Teller'},
            'vera': {'id': 'vera', 'name': 'Vera', 'villageId': 'south'},
        },
        'agentRoster': [
            {'id': 'ada', 'name': 'Ada'},
            {'id': 'vera', 'name': 'Vera'},
            {'id': 'theo', 'name': 'Theo', 'isAdmin': True},
            {'id': 'rita', 'name': 'Rita', 'villageChief': True,
             'chiefOfVillage': 'main'},
            {'id': 'deck', 'name': 'Deck',
             'forumClearances': ['grant-holders']},
        ],
    }
    state.update(extra)
    return state


class Boards_Access(unittest.TestCase):
    def test_rank_gates_by_position_facts_only(self):
        state = _seed()
        thread, err = sim.forum_create_thread(
            state, 'Money', 'B', 'ada', now_ms=NOW, board='directors')
        self.assertIsNone(thread)
        self.assertIn('needs position director', err)
        thread, err = sim.forum_create_thread(
            state, 'Money', 'B', 'rita', now_ms=NOW, board='directors')
        # Rita is the village's regional VP (villageChief tier), so she
        # exceeds minPost=director even without a director edge.
        self.assertIsNone(err)
        self.assertEqual(thread['board'], 'directors')

    def test_exec_board_is_admin_only(self):
        state = _seed()
        thread, err = sim.forum_create_thread(
            state, 'X', 'B', 'theo', now_ms=NOW, board='exec')
        self.assertIsNone(err)
        thread, err = sim.forum_create_thread(
            state, 'Y', 'B', 'theo2_noexist', now_ms=NOW, board='exec')
        self.assertIsNone(thread)

    def test_unknown_board_refused(self):
        state = _seed()
        thread, err = sim.forum_create_thread(
            state, 'T', 'B', 'ada', now_ms=NOW, board='vault airy')
        self.assertIsNone(thread)
        self.assertIn('unknown board', err)

    def test_restricted_data_board_sits_outrank(self):
        # The premise: a handful of workers hold the data grant; position
        # and rank grant NOTHING. No agent crosses, admin included.
        state = _seed()
        holder, err = sim.forum_create_thread(
            state, 'Vault numbers', 'B', 'deck', now_ms=NOW,
            board='data-private')
        self.assertIsNone(err)
        self.assertTrue(holder['confidential'])
        for actor in ('ada', 'vera', 'theo'):
            thread, err = sim.forum_create_thread(
                state, 'Try', 'B', actor, now_ms=NOW, board='data-private')
            self.assertIsNone(thread, actor)
            self.assertIn('clearance', err)
            self.assertIn('restricted data', err)
        reply, err = sim.forum_reply(state, holder['id'], 'peek', 'theo',
                                     now_ms=NOW)
        self.assertIsNone(reply)
        self.assertIn('restricted data', err)
        # A grant holder replies fine, and the thread stays theirs.
        post_thread, err = sim.forum_reply(state, holder['id'], 'joint',
                                           'deck', now_ms=NOW)
        self.assertIsNone(err)
        self.assertEqual(len(post_thread['posts']), 2)

    def test_restricted_data_read_filter_in_lists_and_digest(self):
        state = _seed()
        sim.forum_create_thread(state, 'Vault numbers', 'B', 'deck',
                                now_ms=NOW, board='data-private')
        sim.forum_open_threads(state, 'main', NOW)
        ada_rows = sim.forum_open_threads(state, 'main', NOW, actor='ada')
        self.assertEqual(ada_rows, [])
        deck_rows = sim.forum_open_threads(state, 'main', NOW,
                                           actor='deck')
        self.assertEqual([t['id'] for t in deck_rows], ['thread-1'])
        self.assertNotIn('Vault', sim.forum_context_digest(
            state, 'main', NOW, actor='theo') or '')
        self.assertIn('Vault', sim.forum_context_digest(
            state, 'main', NOW, actor='deck'))

    def test_restricted_data_provenance_is_redacted(self):
        state = _seed()
        sim.forum_create_thread(state, 'Vault numbers', 'Very specific claim',
                                'deck', now_ms=NOW, board='data-private')
        entry = [e for e in state['memoryLedger']
                 if e['pageId'] == 'thread-1#p1'][0]
        self.assertNotIn('Vault', entry['title'])
        self.assertNotIn('specific', entry['claim'])
        self.assertIn('confidential board', entry['claim'])

    def test_close_and_graduate_honor_the_batches(self):
        state = _seed()
        holder, _ = sim.forum_create_thread(state, 'Vault numbers', 'B',
                                            'deck', now_ms=NOW,
                                            board='data-private')
        closed, err = sim.forum_close_thread(state, holder['id'], 'ada',
                                             now_ms=NOW)
        self.assertIsNone(closed)
        self.assertIn('restricted data' if 'restricted data' in (err or '')
                      else 'clearance', err)
        closed, err = sim.forum_close_thread(state, holder['id'], 'deck',
                                             now_ms=NOW)
        self.assertIsNone(err)

    def test_expiry_board_beats_old_stamped_thread(self):
        # A thread STAMPS its board + clearance at creation, so a later
        # policy edit never un-hides it. (This test asserts the stamped
        # rank rule: demote the board, the old thread keeps its minRead.)
        state = _seed()
        thread, _ = sim.forum_create_thread(state, 'Money', 'B', 'theo',
                                            now_ms=NOW, board='exec')
        state['forum']['boards']['exec']['minRead'] = 'worker'
        listed = sim.forum_open_threads(state, 'main', NOW, actor='ada')
        self.assertEqual([t['id'] for t in listed], [])





class CustomBoards(unittest.TestCase):
    def test_worker_mints_a_topic_open_by_default(self):
        state = _seed()
        policy, err = sim.forum_create_board(
            state, 'vault staff', 'deck', label='Vault staff drills',
            for_roles=['Teller'], now_ms=NOW)
        self.assertIsNone(err)
        self.assertEqual(policy['name'], 'vault_staff')
        self.assertEqual(policy['label'], 'Vault staff drills')
        self.assertEqual(policy['minRead'], 0)  # open to every worker
        self.assertEqual(policy['minPost'], 0)
        self.assertIsNone(policy['requiredClearance'])
        self.assertFalse(policy['confidential'])
        # Any worker in the village may read AND post it immediately.
        thread, err = sim.forum_create_thread(
            state, 'Rotation plan', 'B', 'ada', now_ms=NOW,
            board='vault_staff')
        self.assertIsNone(err)
        self.assertEqual(thread['audience'], ['Teller'])

    def test_worker_cannot_mint_privilege(self):
        state = _seed()
        for fields in ({'min_read': 'admin'},
                       {'confidential': True},
                       {'required_clearance': 'x'}):
            policy, err = sim.forum_create_board(
                state, 'sneaky', 'ada', now_ms=NOW, **fields)
            self.assertIsNone(policy)
            self.assertIn('only the player or an admin', err)

    def test_admin_mints_a_gated_board(self):
        state = _seed()
        policy, err = sim.forum_create_board(
            state, 'merger', 'theo', min_read='vp', min_post='vp',
            confidential=True, required_clearance='merger-team',
            now_ms=NOW)
        self.assertIsNone(err)
        self.assertEqual(policy['minRead'], sim.FORUM_RANK_POINT['vp'])
        self.assertEqual(policy['requiredClearance'], 'merger-team')
        # Position rules the RANK half, but not the data half: even the
        # admin is refused a restricted-data board until the roster grant
        # exists (position is not possession).
        thread, err = sim.forum_create_thread(
            state, 'Diligence', 'B', 'theo', now_ms=NOW, board='merger')
        self.assertIsNone(thread)
        self.assertIn('clearance', err)
        state['agentRoster'][2]['forumClearances'] = ['merger-team']
        thread, err = sim.forum_create_thread(
            state, 'Diligence', 'B', 'theo', now_ms=NOW, board='merger')
        self.assertIsNone(err)

    def test_board_cap_and_duplicates(self):
        state = _seed()
        state['forum'] = {'boards': {f'b{i}': {'label': str(i)}
                                     for i in range(sim.FORUM_BOARD_CAP)}}
        policy, err = sim.forum_create_board(
            state, 'one-more', 'ada', now_ms=NOW)
        self.assertIsNone(policy)
        self.assertIn('board cap reached', err)
        state['forum'] = {'boards': {'exists': {'label': 'x'}}}
        policy, err = sim.forum_create_board(
            state, 'exists', 'ada', now_ms=NOW)
        self.assertIsNone(policy)
        self.assertIn('already exists', err)
        # The admin may re-forge a custom she owns... only her own customs:
        # a seeded board name stays protected from redefinition.
        state['forum'] = {'boards': {'weekly': {'label': 'x',
                                                'custom': True,
                                                'createdBy': 'deck'}}}
        policy, err = sim.forum_create_board(
            state, 'weekly', 'ada', now_ms=NOW)
        self.assertIsNone(policy)
        self.assertIn('already exists', err)

    def test_blank_and_nameless_refuse(self):
        state = _seed()
        policy, err = sim.forum_create_board(state, '  ', 'ada', now_ms=NOW)
        self.assertIsNone(policy)
        self.assertIn('board name required', err)



    def test_audience_is_advisory_never_a_gate(self):
        state = _seed()
        thread, err = sim.forum_create_thread(
            state, 'Vault drills', 'B', 'ada', now_ms=NOW,
            audience=['Teller', 'Teller', 'Lead', 999])
        self.assertIsNone(err)
        self.assertEqual(thread['audience'], ['Teller', 'Lead'])
        # Deck (a plain worker, no rank, no audience match) can still read
        # and post the aimed thread: an audience marks topics, it never
        # locks doors.
        listed = sim.forum_open_threads(state, 'main', NOW, actor='deck')
        self.assertEqual([t['id'] for t in listed], ['thread-1'])
        post_thread, err = sim.forum_reply(state, thread['id'], 'hi', 'deck',
                                           now_ms=NOW + 1)
        self.assertIsNone(err)

    def test_board_default_forroles_fill_in(self):
        state = _seed()
        state['forum'] = {'boards': {
            'bankers': {'label': 'Bank drills', 'minRead': 'worker',
                        'minPost': 'worker', 'forRoles': ['Teller']}}}
        sim.forum_boards(state)
        thread, err = sim.forum_create_thread(
            state, 'Schedules', 'B', 'ada', now_ms=NOW, board='bankers')
        self.assertIsNone(err)
        self.assertEqual(thread['audience'], ['Teller'])
        digest = sim.forum_context_digest(state, 'main', NOW, actor='ada')
        self.assertIn('FOR: Teller', digest)

    def test_audience_overflow_refuses_nothing_and_stays_bounded(self):
        state = _seed()
        thread, err = sim.forum_create_thread(
            state, 'T', 'B', 'ada', now_ms=NOW,
            audience=['r%d' % i for i in range(12)])
        self.assertIsNone(err)
        self.assertEqual(len(thread['audience']),
                         sim.FORUM_AUDIENCE_MAX)



class ProvenanceLedgerShim:
    """record_memory_provenance normally appends to state['memoryLedger'],
    which lives in other parts. Here it is the real function -- the seed
    carries the ledger list and every test's assertions read it directly."""

    def setUp(self):
        self.state = _seed()

    def _ledger(self, key):
        return [e for e in self.state.get('memoryLedger') or []
                if e.get('pageId') == key]

    def tearDown(self):
        pass


class ThreadCreation(unittest.TestCase):
    def test_open_thread_records_opening_post_and_provenance(self):
        state = _seed()
        thread, err = sim.forum_create_thread(
            state, 'Do we colocate the router?', 'My claim and why: ...',
            'ada', now_ms=NOW)
        self.assertIsNone(err)
        self.assertEqual(thread['id'], 'thread-1')
        self.assertEqual(thread['villageId'], 'main')
        self.assertEqual(thread['status'], 'open')
        self.assertEqual(thread['author'], 'ada')
        self.assertEqual(len(thread['posts']), 1)
        self.assertEqual(thread['posts'][0]['body'], 'My claim and why: ...')
        self.assertEqual(thread['reviewAfterMs'], NOW + REVIEW)
        entries = [e for e in state['memoryLedger'] if e['pageId'] == 'thread-1#p1']
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]['actor'], 'ada')
        self.assertEqual(entries[0]['scope'], 'village')
        self.assertEqual(entries[0]['clock'], sim.SLOW_CLOCK)

    def test_defaults_to_author_village(self):
        state = _seed()
        thread, _ = sim.forum_create_thread(
            state, 'Churchwide duty cycle', 'Body', 'vera', now_ms=NOW)
        self.assertEqual(thread['villageId'], 'south')

    def test_explicit_village_wins(self):
        state = _seed()
        # The serve write path resolves the village and passes its own scope
        # check; the helper honors the explicit call.
        thread, _ = sim.forum_create_thread(
            state, 'Shared ask', 'Body', 'player', now_ms=NOW,
            village_id='main')
        self.assertEqual(thread['villageId'], 'main')

    def test_validation_refuses_fail_closed_with_reason(self):
        state = _seed()
        self.assertEqual(sim.forum_create_thread(
            state, '', 'b', 'ada', now_ms=NOW), (None, 'title required'))
        self.assertEqual(sim.forum_create_thread(
            state, 'T', '  ', 'ada', now_ms=NOW), (None, 'body required'))
        long_title = 'x' * (sim.FORUM_TITLE_MAX + 1)
        self.assertIn('title too long', sim.forum_create_thread(
            state, long_title, 'b', 'ada', now_ms=NOW)[1])
        long_body = 'x' * (sim.FORUM_BODY_MAX + 1)
        self.assertIn('body too long', sim.forum_create_thread(
            state, 'T', long_body, 'ada', now_ms=NOW)[1])

    def test_global_thread_cap_refuses_with_remedy(self):
        state = {'forum': {'threads': {f't{i}': {'id': f't{i}'} for i in range(
            sim.FORUM_GLOBAL_THREAD_CAP)}}, 'agents': _seed()['agents']}
        _ = None
        thread, err = sim.forum_create_thread(
            state, 'One more', 'b', 'ada', now_ms=NOW)
        self.assertIsNone(thread)
        self.assertIn('close or graduate', err)


class RepliesAndClocks(unittest.TestCase):
    def test_reply_appends_and_refreshes_review_clock(self):
        state = _seed()
        thread, _ = sim.forum_create_thread(
            state, 'T', 'Opening', 'ada', now_ms=NOW)
        later = NOW + 40 * 24 * 60 * 60 * 1000  # past the initial window
        self.assertTrue(sim.forum_is_expired(thread, later))
        post, err = sim.forum_reply(state, thread['id'], 'Disagree because...',
                                    'ada', now_ms=later)
        self.assertIsNone(err)
        self.assertEqual(len(post['posts']), 2)
        self.assertEqual(post['posts'][-1]['n'], 2)
        self.assertEqual(post['posts'][-1]['body'], 'Disagree because...')
        self.assertFalse(sim.forum_is_expired(thread, later))
        self.assertEqual(thread['reviewAfterMs'],
                         later + REVIEW)
        entries = [e for e in state['memoryLedger'] if e['pageId'] == 'thread-1#p2']
        self.assertEqual(len(entries), 1)

    def test_village_worker_cannot_reply_into_another_village(self):
        state = _seed()
        thread, _ = sim.forum_create_thread(
            state, 'Route inside main', 'Body', 'ada', now_ms=NOW,
            village_id='main')
        # Vera is a south-village worker with a roster entry, so she is
        # village-bound; the admin Theo is not.
        self.assertIsNotNone(
            next((d for d in state['agentRoster'] if d['id'] == 'vera')))
        post, err = sim.forum_reply(state, thread['id'], 'Hi', 'vera',
                                    now_ms=NOW)
        self.assertIsNone(post)
        self.assertEqual(err, 'thread is in another village')

    def test_admin_crosses_the_village_boundary(self):
        state = _seed()
        thread, _ = sim.forum_create_thread(
            state, 'South topic', 'Body', 'vera', now_ms=NOW,
            village_id='south')
        post, err = sim.forum_reply(state, thread['id'], 'From admin', 'theo',
                                    now_ms=NOW)
        self.assertIsNone(err)
        self.assertEqual(post['posts'][-1]['by'], 'theo')

    def test_closed_thread_refuses_posts(self):
        state = _seed()
        thread, _ = sim.forum_create_thread(state, 'T', 'B', 'ada', now_ms=NOW)
        sim.forum_close_thread(state, thread['id'], 'ada', now_ms=NOW,
                               outcome='settled: no')
        post, err = sim.forum_reply(state, thread['id'], 'still talking', 'ada',
                                    now_ms=NOW)
        self.assertIsNone(post)
        self.assertEqual(err, 'thread is closed -- no further posts')

    def test_post_cap_refuses_with_remedy(self):
        state = _seed()
        thread, _ = sim.forum_create_thread(state, 'T', 'B', 'ada', now_ms=NOW)
        thread['posts'] = [{'n': i, 'by': 'ada', 'at': NOW, 'body': 'p'}
                           for i in range(1, sim.FORUM_THREAD_POST_CAP + 1)]
        thread['postSeq'] = sim.FORUM_THREAD_POST_CAP
        post, err = sim.forum_reply(state, thread['id'], 'one more', 'ada',
                                    now_ms=NOW)
        self.assertIsNone(post)
        self.assertIn('close it or graduate it', err)


class CloseAndGraduate(unittest.TestCase):
    def test_close_records_verdict_and_actor(self):
        state = _seed()
        thread, _ = sim.forum_create_thread(state, 'T', 'B', 'ada', now_ms=NOW)
        closed, err = sim.forum_close_thread(
            state, thread['id'], 'ada', now_ms=NOW + 1, outcome='settled: yes')
        self.assertIsNone(err)
        self.assertEqual(closed['status'], 'closed')
        self.assertEqual(closed['closedBy'], 'ada')
        self.assertEqual(closed['outcome'], 'settled: yes')

    def test_graduate_requires_a_real_target(self):
        state = _seed()
        thread, _ = sim.forum_create_thread(state, 'T', 'B', 'ada', now_ms=NOW)
        grad, err = sim.forum_graduate(
            state, thread['id'], 'ada', 'task', 'task-999', now_ms=NOW)
        self.assertIsNone(grad)
        self.assertIn('not found', err)
        state['tasks'] = {'task-7': {'id': 'task-7', 'title': 'x'}}
        grad, err = sim.forum_graduate(
            state, thread['id'], 'ada', 'task', 'task-7', now_ms=NOW)
        self.assertIsNone(err)
        self.assertEqual(grad['graduatedTo'], {'kind': 'task', 'id': 'task-7'})
        self.assertEqual(grad['graduatedBy'], 'ada')
        # A graduated thread holds its posts: graduation is a pointer, not a
        # deletion.
        self.assertEqual(len(grad['posts']), 1)

    def test_graduate_wiki_target(self):
        state = _seed()
        state['wiki'] = {'pages': {'page-x': {'id': 'page-x'}}}
        thread, _ = sim.forum_create_thread(state, 'T', 'B', 'ada', now_ms=NOW)
        grad, err = sim.forum_graduate(
            state, thread['id'], 'ada', 'wiki', 'page-x', now_ms=NOW)
        self.assertIsNone(err)
        self.assertEqual(grad['graduatedTo']['kind'], 'wiki')

    def test_village_worker_cannot_touch_another_villages_thread(self):
        state = _seed()
        thread, _ = sim.forum_create_thread(state, 'T', 'B', 'ada', now_ms=NOW,
                                            village_id='main')
        _closed, err = sim.forum_close_thread(state, thread['id'], 'vera',
                                              now_ms=NOW)
        self.assertEqual(err, 'thread is in another village')
        _grad, err2 = sim.forum_graduate(state, thread['id'], 'vera',
                                         'task', 'task-1', now_ms=NOW)
        self.assertEqual(err2, 'thread is in another village')


class Reading(unittest.TestCase):
    def test_open_threads_lists_only_own_village_and_respects_expiry(self):
        state = _seed()
        t1, _ = sim.forum_create_thread(
            state, 'Fresh', 'B', 'ada', now_ms=NOW, village_id='main')
        t2, _ = sim.forum_create_thread(
            state, 'Stale', 'B', 'ada', now_ms=NOW - REVIEW - 1,
            village_id='main')
        t2['reviewAfterMs'] = NOW - 1  # an old thread whose window passed
        t3, _ = sim.forum_create_thread(
            state, 'Cross', 'B', 'vera', now_ms=NOW, village_id='south')
        ids = [t['id'] for t in
               sim.forum_open_threads(state, 'main', NOW)]
        self.assertEqual(ids, ['thread-1'])
        with_expired = [t['id'] for t in
                        sim.forum_open_threads(state, 'main', NOW,
                                               include_expired=True)]
        self.assertIn(t2['id'], with_expired)
        self.assertEqual([], sim.forum_open_threads(state, None, NOW))
        # Closed threads leave the open listing permanently.
        sim.forum_close_thread(state, t1['id'], 'ada', now_ms=NOW)
        self.assertEqual([], sim.forum_open_threads(state, 'main', NOW))

    def test_digest_bounds_and_lists_latest_posts(self):
        state = _seed()
        thread, _ = sim.forum_create_thread(state, 'T', 'B', 'ada', now_ms=NOW)
        for i in range(2, 12):
            sim.forum_reply(state, thread['id'], f'post {i}', 'ada', now_ms=NOW)
        digest = sim.forum_context_digest(state, 'main', NOW,
                                          posts_per_thread=3)
        self.assertIn('[thread-1] (commons) T', digest)
        self.assertNotIn('post 7', digest)
        self.assertIn('post 9', digest)

    def test_admin_boundary_in_digest_reads_hidden_village(self):
        state = _seed()
        sim.forum_create_thread(state, 'South', 'B', 'vera', now_ms=NOW,
                                village_id='south')
        self.assertEqual(
            sim.forum_context_digest(state, 'main', NOW), '')


class TaskTypeTable(unittest.TestCase):
    def test_forum_is_a_registered_non_gated_lane(self):
        import core.work_types as work_types
        self.assertEqual(work_types.normalize('forum'), 'forum')
        self.assertIn('forum', work_types.subset('non_gated'))
        self.assertNotIn('forum', work_types.subset('peer_gated'))


if __name__ == '__main__':
    unittest.main()


class ErrorsBoard(unittest.TestCase):
    def test_errors_board_seeds_worker_writable(self):
        state = _seed()
        policy = sim.forum_boards(state)['errors']
        self.assertEqual(policy['label'], 'Errors & workarounds')
        self.assertEqual(policy['minRead'], 'worker')
        self.assertEqual(policy['minPost'], 'worker')
        self.assertFalse(policy.get('confidential'))
        thread, err = sim.forum_create_thread(
            state, 'Model transport: retry-limit refusals',
            'Evidence body.', 'ada', now_ms=NOW, board='errors')
        self.assertIsNone(err)
        self.assertEqual(thread['board'], 'errors')
        reply, err = sim.forum_reply(
            state, thread['id'], 'Same class here; workaround X worked.',
            'rita', now_ms=NOW + 1000)
        self.assertIsNone(err)
        # forum_reply returns the THREAD; the appended post row carries 'by'.
        self.assertEqual(reply['posts'][-1]['by'], 'rita')
