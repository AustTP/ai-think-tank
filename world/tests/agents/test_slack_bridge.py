"""Slack team-channel bridge (operator, 2026-12-21).

Dormant without SLACK_BOT_TOKEN; one channel per team; one thread per card;
thread replies from a human mark cards done/cancelled/duplicate through the
operator endpoints on the loopback.
"""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402


def _clear_book():
    with unittest.mock.patch.object(serve, '_set_setting'), \
         unittest.mock.patch.object(serve, '_get_setting', return_value=None):
        pass


class SlackTeamChannelNames(unittest.TestCase):
    def test_channel_name_is_slack_legal(self):
        for team, expected in (
                ('june', 'team-june'),
                ('June Team!!', 'team-june-team'),
                ('a' * 40, 'team-' + 'a' * 16),
                ('', 'team-unknown')):
            self.assertEqual(serve._slack_team_channel_name(team), expected)

    def test_api_fails_open_without_token(self):
        with unittest.mock.patch.object(
                serve, '_load_env',
                return_value={}):
            out = serve._slack_api('chat.postMessage', {'channel': 'x'})
        self.assertFalse(out.get('ok'))
        self.assertEqual(out.get('error'), 'no_token')

    def test_action_texts_cover_mirror_actions(self):
        self.assertEqual(serve._SLACK_ACTION_TEXT.get('specialist_task_escalated'),
                         'escalated to the configured model tiers')

    def test_commands_parse_in_order(self):
        self.assertEqual(serve._SLACK_COMMANDS[0], ('done', 'done'))
        self.assertEqual(serve._SLACK_COMMANDS[1], ('reopen', 'reopen'))
        self.assertEqual(serve._SLACK_COMMANDS[2], ('cancel', 'cancelled'))
        self.assertEqual(serve._SLACK_COMMANDS[3], ('duplicate', 'duplicate'))

    def test_book_defaults(self):
        with unittest.mock.patch.object(serve, '_get_setting',
                                        return_value=None), \
             unittest.mock.patch.object(serve, '_set_setting'):
            book = serve._slack_bridge_book()
        self.assertIn('channels', book)
        self.assertIn('threads', book)
        self.assertIn('seen_action_ts', book)
        self.assertIsInstance(book['seen_action_ts'], float)


class CardMarkerParsing(unittest.TestCase):
    def test_marker_variants(self):
        self.assertEqual(serve._slack_card_request_text('Card: ship it'),
                         'ship it')
        self.assertEqual(
            serve._slack_card_request_text('task: fix the gate\nwith detail'),
            'fix the gate\nwith detail')
        self.assertEqual(serve._slack_card_request_text('  CARD: now '),
                         'now')

    def test_plain_messages_are_conversation(self):
        self.assertIsNone(serve._slack_card_request_text('hi nora, how is it'))
        self.assertIsNone(serve._slack_card_request_text('cards are nice'))
        self.assertIsNone(serve._slack_card_request_text(''))
        self.assertIsNone(serve._slack_card_request_text('card:'))
        self.assertIsNone(serve._slack_card_request_text(None))


def _book_with(vp=False):
    book = {'channels': ({'june': {'id': 'CTEAM'}} if not vp else {}),
            'threads': {}, 'replied_ts': {}, 'asked': {}}
    if vp:
        book['vps'] = {'nora': {'id': 'CVP'}}
    return book


def _poll_with_message(book, text):
    history = {'ok': True, 'messages': [
        {'ts': '1797900000.1', 'user': 'U0CUPP87BD2', 'text': text}]}
    return unittest.mock.patch.multiple(
        serve,
        _slack_api=unittest.mock.DEFAULT,
        _slack_mint_direct_card=unittest.mock.DEFAULT,
        _slack_mint_supervisor_request=unittest.mock.DEFAULT,
        _slack_start_conversation=unittest.mock.DEFAULT,
        _slack_set_setting=unittest.mock.DEFAULT,
    ), history


class ChannelRouting(unittest.TestCase):
    def _run(self, book, text):
        patcher, history = _poll_with_message(book, text)
        with patcher as mocks:
            mocks['_slack_api'].return_value = history
            serve._slack_poll_channel_posts(book)
        return mocks

    def test_vp_channel_conversation_by_default(self):
        book = _book_with(vp=True)
        mocks = self._run(book, 'hi nora, how did the audit go')
        mocks['_slack_mint_direct_card'].assert_not_called()
        mocks['_slack_mint_supervisor_request'].assert_not_called()
        args = mocks['_slack_start_conversation'].call_args[0]
        self.assertEqual(args[3], 'nora')
        self.assertEqual(args[4], 'slack-vp:nora')

    def test_vp_channel_card_marker_mints_directed(self):
        book = _book_with(vp=True)
        mocks = self._run(book, 'card: file the audit findings')
        mocks['_slack_start_conversation'].assert_not_called()
        args = mocks['_slack_mint_direct_card'].call_args[0]
        self.assertEqual(args[3], 'nora')
        self.assertEqual(args[2]['text'], 'file the audit findings')

    def test_team_channel_conversation_by_default(self):
        book = _book_with()
        mocks = self._run(book, 'june, status on the puzzle lane?')
        mocks['_slack_mint_direct_card'].assert_not_called()
        mocks['_slack_mint_supervisor_request'].assert_not_called()
        args = mocks['_slack_start_conversation'].call_args[0]
        self.assertEqual(args[3], 'june')
        self.assertEqual(args[4], 'slack-team:june')

    def test_team_channel_card_marker_files_supervisor_request(self):
        book = _book_with()
        mocks = self._run(book, 'task: rebuild the digest template')
        mocks['_slack_start_conversation'].assert_not_called()
        kwargs = mocks['_slack_mint_supervisor_request'].call_args[1]
        self.assertEqual(kwargs['team_id'], 'june')

    def test_bot_and_thread_messages_are_ignored(self):
        book = _book_with(vp=True)
        patcher, _history = _poll_with_message(book, 'x')
        with patcher as mocks:
            mocks['_slack_api'].return_value = {'ok': True, 'messages': [
                {'ts': '1797900000.1', 'bot_id': 'B1', 'text': 'bot'},
                {'ts': '1797900000.2', 'user': 'U0', 'text': 'reply',
                 'thread_ts': '1797900000.1'}]}
            serve._slack_poll_channel_posts(book)
        mocks['_slack_start_conversation'].assert_not_called()
        mocks['_slack_mint_direct_card'].assert_not_called()


class TestReplyChunking(unittest.TestCase):
    def test_short_reply_is_one_post(self):
        with unittest.mock.patch.object(serve, '_slack_api',
                                        return_value={'ok': True}) as api:
            serve._slack_post_thread_reply('C1', '1.1', 'short answer')
        assert api.call_count == 1
        assert api.call_args[0][1]['text'] == 'short answer'

    def test_long_reply_chunks_on_paragraph_edges(self):
        text = ('\n'.join('para' * 30 for _ in range(400)))
        with unittest.mock.patch.object(serve, '_slack_api',
                                        return_value={'ok': True}) as api:
            serve._slack_post_thread_reply('C1', '1.1', text)
        assert api.call_count > 1
        for call in api.call_args_list:
            payload = call[0][1]
            assert len(payload['text']) < 3800
        assert 'part 2/' in api.call_args_list[1][0][1]['text']

    def test_empty_reply_gets_the_fallback(self):
        with unittest.mock.patch.object(serve, '_slack_api',
                                        return_value={'ok': True}) as api:
            serve._slack_post_thread_reply('C1', '1.1', '   ')
        assert api.call_args[0][1]['text'] == 'I have nothing to report just now.'

    def test_failed_post_retries_then_logs(self):
        with unittest.mock.patch.object(serve, '_slack_api',
                                        return_value={'ok': False,
                                                      'error': 'x'}), \
             unittest.mock.patch('builtins.print') as pr:
            serve._slack_post_thread_reply('C1', '1.1', 'hello')
        assert pr.call_count == 1


class ConversationFollowUp(unittest.TestCase):
    def _poll_replies(self, book, replies):
        with unittest.mock.patch.object(
                serve, '_slack_api',
                return_value={'ok': True, 'messages': replies}), \
             unittest.mock.patch.object(
                serve, '_slack_start_conversation') as ask, \
             unittest.mock.patch.object(
                serve, '_load_env',
                return_value={'SLACK_BOT_TOKEN': 'xoxb-test'}), \
             unittest.mock.patch.object(serve, '_slack_set_setting'):
            serve._slack_poll_thread_commands(book)
        return ask

    def test_reply_in_conversation_thread_continues_session(self):
        book = _book_with(vp=True)
        book['conversations'] = {'CVP:1797900000.1': {
            'agentId': 'nora', 'session': 'slack-vp:nora',
            'channelId': 'CVP', 'rootTs': '1797900000.1', 'at': 1.0}}
        ask = self._poll_replies(book, [
            {'ts': '1797900000.1', 'user': 'U0', 'text': 'root'},
            {'ts': '1797900005.0', 'bot_id': 'B1', 'text': 'tank reply'},
            {'ts': '1797900010.0', 'user': 'U0',
             'text': 'and what about the cost?'}])
        ask.assert_called_once()
        args = ask.call_args[0]
        self.assertEqual(args[2]['ts'], '1797900010.0')
        self.assertEqual(args[2]['text'], 'and what about the cost?')
        self.assertEqual(args[3], 'nora')
        self.assertEqual(args[4], 'slack-vp:nora')

    def test_untracked_thread_replies_stay_ignored(self):
        book = _book_with(vp=True)
        ask = self._poll_replies(book, [
            {'ts': '1797900010.0', 'user': 'U0', 'text': 'hello?'}])
        ask.assert_not_called()

    def test_conversation_registration_happens_on_ask(self):
        book = _book_with(vp=True)
        with unittest.mock.patch.object(serve, '_slack_api',
                                        return_value={'ok': True}), \
             unittest.mock.patch.object(serve, 'get_state_from_db',
                                        return_value=None), \
             unittest.mock.patch.object(serve, '_slack_set_setting'):
            serve._slack_conversation_ask(
                book, {'id': 'CVP'}, {'ts': '1797900000.1'}, 'nora',
                'hi', 'slack-vp:nora')
        conv = book['conversations']['CVP:1797900000.1']
        self.assertEqual(conv['agentId'], 'nora')
        self.assertEqual(conv['session'], 'slack-vp:nora')


class TurnLedger(unittest.TestCase):
    """Hardening 2026-12-23: the ask turn ledger -- claims, lost-turn
    reporting, and the two-stage deadline."""

    KEY = 'conv:CVP:1797900000.9'

    def test_claim_semantics(self):
        book = _book_with(vp=True)
        self.assertTrue(serve._slack_ask_claim(book, self.KEY))
        self.assertFalse(serve._slack_ask_claim(book, self.KEY))  # running
        serve._slack_ask_mark(book, self.KEY, 'done')
        self.assertFalse(serve._slack_ask_claim(book, self.KEY))
        serve._slack_ask_mark(book, self.KEY, 'stale')
        self.assertTrue(serve._slack_ask_claim(book, self.KEY))  # re-askable

    def test_claim_treats_legacy_floats_as_done(self):
        book = _book_with(vp=True)
        book['asked'][self.KEY] = 1797900000.0
        self.assertFalse(serve._slack_ask_claim(book, self.KEY))

    def test_lost_turn_gets_one_honest_note_then_stale(self):
        book = _book_with(vp=True)
        book['asked'][self.KEY] = {'state': 'running',
                                   'at': serve._slack_time.time() - 9999}
        posts = []
        with unittest.mock.patch.object(
                serve, '_slack_api',
                side_effect=lambda m, p=None, token=None:
                posts.append(p) or {'ok': True}), \
             unittest.mock.patch.object(serve, '_slack_set_setting'), \
             unittest.mock.patch.object(serve, '_SLACK_TURN_LOST_AFTER_S', 5):
            serve._slack_sweep_stale_turns(book)
        self.assertEqual(book['asked'][self.KEY]['state'], 'stale')
        self.assertEqual(len(posts), 1)
        self.assertIn('restarted', posts[0]['text'])
        # A second sweep must not re-post the note.
        with unittest.mock.patch.object(serve, '_slack_set_setting'):
            serve._slack_sweep_stale_turns(book)
        self.assertEqual(len(posts), 1)

    def test_fresh_running_turn_not_reported_lost(self):
        book = _book_with(vp=True)
        book['asked'][self.KEY] = {'state': 'running',
                                   'at': serve._slack_time.time()}
        posts = []
        with unittest.mock.patch.object(
                serve, '_slack_api',
                side_effect=lambda m, p=None, token=None:
                posts.append(p) or {'ok': True}), \
             unittest.mock.patch.object(serve, '_slack_set_setting'), \
             unittest.mock.patch.object(serve, '_SLACK_TURN_LOST_AFTER_S', 5):
            serve._slack_sweep_stale_turns(book)
        self.assertEqual(book['asked'][self.KEY]['state'], 'running')
        self.assertEqual(posts, [])

    def test_spawn_failure_is_reportable(self):
        book = _book_with(vp=True)

        class Boom(unittest.mock.MagicMock):
            def start(self):
                raise RuntimeError('thread exhausted')

        with unittest.mock.patch.object(serve.threading, 'Thread', Boom):
            self.assertFalse(serve._slack_start_conversation(
                book, {'id': 'CVP'}, {'ts': '1.0', 'text': 'hi'},
                'nora', 's'))
        with unittest.mock.patch.object(serve.threading, 'Thread',
                                        unittest.mock.MagicMock()):
            self.assertTrue(serve._slack_start_conversation(
                book, {'id': 'CVP'}, {'ts': '2.0', 'text': 'hi'},
                'nora', 's'))


class PendingReplyDelivery(unittest.TestCase):
    def test_failed_post_is_queued_then_delivered(self):
        book = _book_with(vp=True)
        calls = []

        def fake_api(method, payload=None, token=None):
            calls.append(payload)
            return {'ok': False, 'error': 'slack_down'}

        with unittest.mock.patch.object(serve, '_slack_api', fake_api), \
             unittest.mock.patch.object(serve, '_slack_set_setting'):
            serve._slack_deliver_reply(book, 'CVP', '10.0', 'answer')
        self.assertEqual(len(book['pending_replies']), 1)
        serve._slack_retry_pending_replies(book)   # attempt 2 -> still fails
        serve._slack_retry_pending_replies(book)   # attempt 3 -> dropped
        self.assertEqual(book.get('pending_replies'), {})

        calls.clear()
        ok_api = unittest.mock.Mock(return_value={'ok': True})
        book['pending_replies'] = {
            'CVP:11.0': {'channelId': 'CVP', 'rootTs': '11.0',
                         'text': 'late answer', 'attempts': 1,
                         'at': serve._slack_time.time()}}
        with unittest.mock.patch.object(serve, '_slack_api', ok_api), \
             unittest.mock.patch.object(serve, '_slack_set_setting'):
            serve._slack_retry_pending_replies(book)
        self.assertEqual(book.get('pending_replies'), {})
        self.assertTrue(any(
            (c.args[1] or {}).get('text') == 'late answer'
            for c in ok_api.call_args_list))

    def test_successful_post_never_queues(self):
        book = _book_with(vp=True)
        with unittest.mock.patch.object(
                serve, '_slack_api', return_value={'ok': True}), \
             unittest.mock.patch.object(serve, '_slack_set_setting'):
            serve._slack_deliver_reply(book, 'CVP', '12.0', 'answer')
        self.assertFalse(book.get('pending_replies'))


class CursorOnSuccess(unittest.TestCase):
    def _history(self, msgs):
        return unittest.mock.patch.object(
            serve, '_slack_api',
            side_effect=lambda m, p=None, token=None:
            {'ok': True, 'messages': msgs})

    def test_channel_cursor_holds_when_spawn_fails(self):
        book = _book_with(vp=True)
        book['channels'] = {'june': {'id': 'CTEAM', 'name': 'team-june'}}
        fresh_ts = str(serve._slack_time.time() + 0.5)
        with self._history([{'ts': fresh_ts, 'user': 'U1', 'text': 'hi'}]), \
             unittest.mock.patch.object(serve, '_slack_set_setting'), \
             unittest.mock.patch.object(serve, '_slack_start_conversation',
                                        return_value=False):
            serve._slack_poll_channel_posts(book)
        self.assertNotIn('channel:CTEAM', book['replied_ts'])

    def test_channel_cursor_advances_on_success(self):
        book = _book_with(vp=True)
        book['channels'] = {'june': {'id': 'CTEAM', 'name': 'team-june'}}
        fresh_ts = serve._slack_time.time() + 0.5
        with self._history([{'ts': str(fresh_ts), 'user': 'U1',
                             'text': 'hi'}]), \
             unittest.mock.patch.object(serve, '_slack_set_setting'), \
             unittest.mock.patch.object(serve, '_slack_start_conversation',
                                        return_value=True):
            serve._slack_poll_channel_posts(book)
        self.assertAlmostEqual(book['replied_ts']['channel:CTEAM'],
                               fresh_ts, places=3)


class RoundtableCommand(unittest.TestCase):
    """Bounded multi-worker tables: one question, ordered answers, one
    synthesis. No cross-replies, hard agent cap."""

    def test_parse_variants(self):
        self.assertEqual(serve._slack_roundtable_parse('roundtable: ada iris'),
                         (['ada', 'iris'], ''))
        self.assertEqual(
            serve._slack_roundtable_parse(
                'Roundtable: ada, iris\nShould we close task-235?'),
            (['ada', 'iris'], 'Should we close task-235?'))
        self.assertIsNone(serve._slack_roundtable_parse('round table: ada'))
        self.assertIsNone(serve._slack_roundtable_parse('hello roundtable:'))
        agents, _q = serve._slack_roundtable_parse(
            'roundtable: <@U123> ada @iris bob')
        self.assertEqual(agents, ['ada', 'iris', 'bob'])
        self.assertIsNone(serve._slack_roundtable_parse(None))

    def test_agent_cap_is_stated_not_silent(self):
        book = _book_with(vp=True)
        posts = []
        with unittest.mock.patch.object(
                serve, '_slack_api',
                side_effect=lambda m, p=None, token=None:
                posts.append(p) or {'ok': True}), \
             unittest.mock.patch.object(serve, '_slack_set_setting'), \
             unittest.mock.patch.object(serve.threading, 'Thread',
                                        unittest.mock.MagicMock()):
            ok = serve._slack_start_roundtable(
                book, 'CVP', '10.0', '11.0',
                ['a', 'b', 'c', 'd', 'e', 'f'], 'q', 'a', 's')
        self.assertTrue(ok)
        self.assertEqual(len(book['roundtables']['CVP:10.0:11.0']['agents']),
                         serve._SLACK_ROUNDTABLE_MAX_AGENTS)
        self.assertTrue(any('capped at' in (p.get('text') or '')
                            for p in posts))

    def test_duplicate_start_is_a_noop(self):
        book = _book_with(vp=True)
        with unittest.mock.patch.object(serve, '_slack_set_setting'), \
             unittest.mock.patch.object(serve.threading, 'Thread',
                                        unittest.mock.MagicMock()):
            self.assertTrue(serve._slack_start_roundtable(
                book, 'CVP', '10.0', '11.0', ['ada'], 'q', 'ada', 's'))
            record = book['roundtables']['CVP:10.0:11.0']
            self.assertTrue(serve._slack_start_roundtable(
                book, 'CVP', '10.0', '11.0', ['ada'], 'q', 'ada', 's'))
            self.assertEqual(
                book['roundtables']['CVP:10.0:11.0'], record)

    def test_answer_posts_prefixed_and_recorded(self):
        book = _book_with(vp=True)
        posts = []

        async def fake_ask(state, text, agent_id, **kw):
            self.assertIn('the question', text)
            return {'reply': 'my verdict'}

        with unittest.mock.patch.object(
                serve, '_slack_api',
                side_effect=lambda m, p=None, token=None:
                posts.append(p) or {'ok': True}), \
             unittest.mock.patch.object(serve, '_slack_set_setting'), \
             unittest.mock.patch.object(serve, '_slack_bridge_book',
                                        return_value=book), \
             unittest.mock.patch.object(serve, 'get_state_from_db',
                                        return_value={'k': 1}), \
             unittest.mock.patch.object(serve, '_ask_core', fake_ask):
            serve._slack_start_roundtable(
                book, 'CVP', '10.0', '11.0', ['ada'], 'the question',
                'ada', 's')
            serve._slack_roundtable_answer('CVP:10.0:11.0', 'ada')
        self.assertEqual(book['roundtables']['CVP:10.0:11.0']['answers'],
                         {'ada': 'my verdict'})
        self.assertTrue(any(
            (p.get('text') or '').startswith('*ada:* my verdict')
            for p in posts))

    def test_answer_error_is_recorded_not_dropped(self):
        book = _book_with(vp=True)

        async def failing_ask(state, text, agent_id, **kw):
            raise RuntimeError('provider down')

        with unittest.mock.patch.object(serve, '_slack_set_setting'), \
             unittest.mock.patch.object(serve, '_slack_bridge_book',
                                        return_value=book), \
             unittest.mock.patch.object(serve, 'get_state_from_db',
                                        return_value={'k': 1}), \
             unittest.mock.patch.object(serve, '_ask_core', failing_ask), \
             unittest.mock.patch.object(serve, '_slack_api',
                                        return_value={'ok': True}):
            serve._slack_start_roundtable(
                book, 'CVP', '10.0', '11.0', ['ada'], 'q', 'ada', 's')
            serve._slack_roundtable_answer('CVP:10.0:11.0', 'ada')
        answer = book['roundtables']['CVP:10.0:11.0']['answers']['ada']
        self.assertIn('turn failed', answer)

    def test_sweep_fires_one_synthesis_then_stops(self):
        book = _book_with(vp=True)
        posts = []
        synth_calls = []

        async def fake_ask(state, text, agent_id, **kw):
            synth_calls.append((agent_id, text))
            return {'reply': 'they agree; close it'}

        thread_mock = unittest.mock.MagicMock()
        with unittest.mock.patch.object(
                serve, '_slack_api',
                side_effect=lambda m, p=None, token=None:
                posts.append(p) or {'ok': True}), \
             unittest.mock.patch.object(serve, '_slack_set_setting'), \
             unittest.mock.patch.object(serve, '_slack_bridge_book',
                                        return_value=book), \
             unittest.mock.patch.object(serve.threading, 'Thread',
                                        thread_mock), \
             unittest.mock.patch.object(serve, 'get_state_from_db',
                                        return_value={'k': 1}), \
             unittest.mock.patch.object(serve, '_ask_core', fake_ask):
            serve._slack_start_roundtable(
                book, 'CVP', '10.0', '11.0', ['ada', 'iris'], 'the question',
                'ada', 's')
            # Simulate both answers having landed.
            record = book['roundtables']['CVP:10.0:11.0']
            record['answers'] = {'ada': 'close it', 'iris': 'keep it'}
            serve._slack_roundtable_sweep(book)
            self.assertEqual(record['synth'], 'running')
            # The sweep composed the synthesis prompt and queued its turn
            # thread (Thread is called with kwargs): drive that exact turn
            # with the composed prompt.
            synth_args = thread_mock.call_args_list[-1].kwargs['args']
            self.assertEqual(synth_args[1], 'ada')
            serve._slack_roundtable_synth(*synth_args)
            self.assertEqual(record['state'], 'done')
            # A second sweep must not re-fire anything.
            serve._slack_roundtable_sweep(book)
        self.assertEqual(len(synth_calls), 1)
        self.assertTrue(any('Synthesis (ada):* they agree' in
                            (p.get('text') or '') for p in posts))
        self.assertIn('close it', synth_calls[0][1])
        self.assertIn('keep it', synth_calls[0][1])

    def test_card_thread_routes_roundtable_not_comment(self):
        book = _book_with(vp=False)
        book['threads'] = {'task-1': {'channelId': 'CTEAM', 'ts': '10.0'}}
        rt = unittest.mock.Mock(return_value=True)
        with unittest.mock.patch.object(
                serve, '_slack_api',
                return_value={'ok': True, 'messages': [
                    {'ts': '11.0', 'user': 'U1',
                     'text': 'roundtable: ada iris'}]}), \
             unittest.mock.patch.object(
                serve, '_load_env',
                return_value={'SLACK_BOT_TOKEN': 'xoxb-test'}), \
             unittest.mock.patch.object(serve, '_slack_set_setting'), \
             unittest.mock.patch.object(serve, '_slack_start_roundtable', rt):
            serve._slack_poll_thread_commands(book)
        rt.assert_called_once()


class TwoStageDeadline(unittest.TestCase):
    """Slow-but-alive turns now land; truly wedged calls die at the hard
    bound; the operator sees an interim note at the soft deadline."""

    def _run_turn(self, ask_sleep, soft, hard, poll=0.02):
        import asyncio
        book = _book_with(vp=True)
        posts = []

        def fake_api(method, payload=None, token=None):
            posts.append(payload)
            return {'ok': True}

        async def fake_ask(state, text, agent_id, **kw):
            await asyncio.sleep(ask_sleep)
            return {'reply': 'the real answer'}

        with unittest.mock.patch.object(serve, '_slack_api', fake_api), \
             unittest.mock.patch.object(serve, '_slack_set_setting'), \
             unittest.mock.patch.object(serve, 'get_state_from_db',
                                        return_value={'k': 1}), \
             unittest.mock.patch.object(serve, '_ask_core', fake_ask), \
             unittest.mock.patch.object(serve,
                                        '_SLACK_ASK_TURN_TIMEOUT_S', soft), \
             unittest.mock.patch.object(serve,
                                        '_SLACK_ASK_HARD_TIMEOUT_S', hard), \
             unittest.mock.patch.object(serve, '_SLACK_WATCH_POLL_S', poll):
            serve._slack_conversation_ask(
                book, {'id': 'CVP'}, {'ts': '1797900007.7'}, 'nora',
                'hi', 'slack-vp:nora')
        texts = [p.get('text') or '' for p in posts]
        return texts

    def test_slow_turn_posts_interim_then_answer(self):
        texts = self._run_turn(ask_sleep=0.5, soft=0.1, hard=5.0)
        self.assertTrue(any('Still working' in t for t in texts), texts)
        self.assertIn('the real answer', texts)

    def test_fast_turn_skips_interim(self):
        texts = self._run_turn(ask_sleep=0.02, soft=0.5, hard=1.0)
        self.assertNotIn(True, ['Still working' in t for t in texts])
        self.assertIn('the real answer', texts)

    def test_wedged_call_dies_at_hard_bound(self):
        texts = self._run_turn(ask_sleep=1.5, soft=0.1, hard=0.2)
        self.assertTrue(any('Ask failed' in t for t in texts), texts)
        self.assertNotIn('the real answer', texts)


class VpMachineryPush(unittest.TestCase):
    """2026-12-24: critical machinery events (circuit broken, credits
    pause, coaching loop) push straight into every VP's channel inside the
    sweep, so the daily scan's event wake always has a human-visible
    counterpart. Routine churn never qualifies."""

    def _rows(self, *rows):
        ctx = unittest.mock.MagicMock()
        conn = unittest.mock.MagicMock()
        conn.execute.return_value.fetchall.return_value = list(rows)
        ctx.__enter__ = unittest.mock.MagicMock(return_value=conn)
        self._rows_ctx = ctx
        return lambda *a, **k: ctx

    def _book(self):
        return {'vps': {'nora': {'id': 'CVP'}}}

    def test_push_posts_one_batch_per_sweep_and_advances_the_cursor(self):
        book = self._book()
        with unittest.mock.patch.object(serve, '_db', self._rows(
                (10.0, 'model_circuit_broken', '{"model": "m1"}'),
                (20.0, 'credits_pause', '{"reason": "credits"}'))), \
             unittest.mock.patch.object(serve, '_slack_api',
                                        return_value={'ok': True}) as api, \
             unittest.mock.patch.object(serve, '_slack_set_setting'):
            serve._slack_vp_machinery_push(book)
        self.assertEqual(book['seen_vp_event_ts'], 20.0 + 0.001)
        self.assertEqual(api.call_count, 1)
        text = api.call_args[0][1]['text']
        self.assertIn('model_circuit_broken', text)
        self.assertIn('credits_pause', text)

    def test_query_filters_to_qualifying_actions_only(self):
        # The SQL itself carries the filter (routine churn and per-task
        # escalations never select): assert the WHERE clause, since the
        # mocked rows bypass a real DB's filtering. The 2026-12-31 split
        # moved the infra actions to the #chief-of-staff push, so the VP
        # query selects only village-operational failures.
        book = self._book()
        with unittest.mock.patch.object(serve, '_db', self._rows()), \
             unittest.mock.patch.object(serve, '_slack_api') as api, \
             unittest.mock.patch.object(serve, '_slack_time') as t:
            t.time.return_value = 1234.0
            serve._slack_vp_machinery_push(book)
        self.assertFalse(api.called, 'no qualifying event means no post')
        call = self._rows_ctx.__enter__.return_value.execute.call_args
        params = tuple(str(p) for p in call[0][1])
        for action in ('worker_stuck_help', 'task_parked_gate_refused',
                       'work_item_abandoned', 'change_lane_anomaly'):
            self.assertIn(action, params)
        for churn in ('model_circuit_broken', 'credits_pause',
                      'coaching_loop_escalated', 'credits_pause_requeue',
                      'free_pool_fallback', 'specialist_task_escalated'):
            self.assertNotIn(churn, params)

    def test_first_sweep_without_events_never_replays_history(self):
        # The seen cursor seeds to "now" on first use: deploying this must
        # not replay the whole action_log into the VP channel.
        book = self._book()
        with unittest.mock.patch.object(serve, '_db', self._rows()), \
             unittest.mock.patch.object(serve, '_slack_api') as api, \
             unittest.mock.patch.object(serve, '_slack_time') as t:
            t.time.return_value = 1234.0
            serve._slack_vp_machinery_push(book)
        self.assertFalse(api.called)
        self.assertEqual(book.get('seen_vp_event_ts'), 1234.0)

    def test_db_failure_fails_open_silently(self):
        book = self._book()
        with unittest.mock.patch.object(
                serve, '_db',
                unittest.mock.MagicMock(side_effect=RuntimeError)), \
             unittest.mock.patch.object(serve, '_slack_api') as api:
            serve._slack_vp_machinery_push(book)
        self.assertFalse(api.called)


class MachineryRoutingSplit(unittest.TestCase):
    """2026-12-31 operator split: infra/systemic events (circuit broken,
    credits pause, coaching loop) route to the direction layer in
    #chief-of-staff; village-operational failures (stuck worker, gate
    refusal, abandoned work, lane anomaly) route to the owning village's
    regional VP channel. Each posted root registers a reply-able
    conversation with that channel's agent."""

    def _db_ctx(self, *rows):
        ctx = unittest.mock.MagicMock()
        conn = unittest.mock.MagicMock()
        conn.execute.return_value.fetchall.return_value = list(rows)
        ctx.__enter__ = unittest.mock.MagicMock(return_value=conn)
        return ctx

    def _state(self):
        return {'villages': [{'id': 'v1', 'directorId': 'theo'}]}

    def test_infra_events_route_to_chief_of_staff_with_own_cursor(self):
        book = {'vps': {'nora': {'id': 'CVP'}},
                'cos': {'id': 'CCOS', 'name': 'chief-of-staff'}}
        dbs = [self._db_ctx((10.0, 'worker_stuck_help', '{}')),
               self._db_ctx((20.0, 'coaching_loop_escalated', '{}'))]
        with unittest.mock.patch.object(serve, '_db',
                                        side_effect=dbs), \
             unittest.mock.patch.object(serve, 'get_state_from_db',
                                        return_value=self._state()), \
             unittest.mock.patch.object(serve, '_slack_api',
                                        return_value={'ok': True}) as api, \
             unittest.mock.patch.object(serve, '_slack_set_setting'), \
             unittest.mock.patch.object(serve, '_slack_time') as t:
            t.time.return_value = 1234.0
            serve._slack_vp_machinery_push(book)
        channels = [call[0][1]['channel'] for call in api.call_args_list]
        self.assertEqual(sorted(channels), ['CCOS', 'CVP'])
        cos_text = next(c[0][1]['text'] for c in api.call_args_list
                        if c[0][1]['channel'] == 'CCOS')
        vp_text = next(c[0][1]['text'] for c in api.call_args_list
                       if c[0][1]['channel'] == 'CVP')
        self.assertIn('coaching_loop_escalated', cos_text)
        self.assertIn('worker_stuck_help', vp_text)
        self.assertEqual(book['seen_vp_event_ts'], 10.0 + 0.001)
        self.assertEqual(book['seen_cos_event_ts'], 20.0 + 0.001)

    def test_posted_root_registers_a_reply_able_conversation(self):
        book = {'vps': {'nora': {'id': 'CVP'}}}
        with unittest.mock.patch.object(serve, '_db', self._db_ctx(
                (10.0, 'work_item_abandoned', '{"task": "task-1"}'))), \
             unittest.mock.patch.object(
                 serve, '_slack_api',
                 return_value={'ok': True, 'ts': '1798000000.5'}), \
             unittest.mock.patch.object(serve, '_slack_set_setting'):
            serve._slack_vp_machinery_push(book)
        conv = book['conversations']['CVP:1798000000.5']
        self.assertEqual(conv['agentId'], 'nora')
        self.assertEqual(conv['session'], 'slack-machinery:1798000000.5')
        self.assertEqual(conv['channelId'], 'CVP')
        self.assertEqual(conv['rootTs'], '1798000000.5')

    def test_failed_post_never_registers_a_conversation(self):
        book = {'vps': {'nora': {'id': 'CVP'}}}
        with unittest.mock.patch.object(serve, '_db', self._db_ctx(
                (10.0, 'work_item_abandoned', '{}'))), \
             unittest.mock.patch.object(
                 serve, '_slack_api',
                 return_value={'ok': False, 'error': 'is_dead'}), \
             unittest.mock.patch.object(serve, '_slack_set_setting'), \
             unittest.mock.patch.object(serve, 'log_action') as log:
            serve._slack_vp_machinery_push(book)
        self.assertNotIn('conversations', book)
        self.assertEqual(log.call_args[0][1], 'slack_vp_post_failed')

    def test_direction_agent_prefers_director_then_admin(self):
        self.assertEqual(serve._slack_direction_agent_id(
            {'villages': [{'id': 'v1', 'directorId': 'theo'}]}), 'theo')
        self.assertEqual(serve._slack_direction_agent_id(
            {'agentRoster': [{'id': 'ben', 'isAdmin': True}]}), 'ben')
        self.assertIsNone(serve._slack_direction_agent_id({}))
        self.assertEqual(serve._slack_direction_agent_id(
            {'villages': [{'id': 'v1'}],
             'agentRoster': [{'id': 'ben', 'isAdmin': True}]}), 'ben')

    def test_no_direction_agent_skips_the_cos_push(self):
        book = {'vps': {'nora': {'id': 'CVP'}},
                'cos': {'id': 'CCOS', 'name': 'chief-of-staff'}}
        dbs = [self._db_ctx((10.0, 'worker_stuck_help', '{}')),
               self._db_ctx((20.0, 'credits_pause', '{}'))]
        with unittest.mock.patch.object(serve, '_db',
                                        side_effect=dbs), \
             unittest.mock.patch.object(serve, 'get_state_from_db',
                                        return_value={}), \
             unittest.mock.patch.object(serve, '_slack_api',
                                        return_value={'ok': True}) as api, \
             unittest.mock.patch.object(serve, '_slack_set_setting'):
            serve._slack_vp_machinery_push(book)
        self.assertEqual([c[0][1]['channel'] for c in api.call_args_list],
                         ['CVP'])
        self.assertNotIn('seen_cos_event_ts', book)


if __name__ == '__main__':
    unittest.main()
