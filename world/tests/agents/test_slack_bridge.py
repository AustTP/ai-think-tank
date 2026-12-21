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


if __name__ == '__main__':
    unittest.main()
