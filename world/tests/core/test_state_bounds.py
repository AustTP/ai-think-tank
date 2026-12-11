"""Hermetic tests for state_bounds: terminal cards leave the hot state,
settled mail leaves the mailbox, and unsettled mail never moves.

The bounding property: open cards keep their exact shape, unread or
undelivered messages are never archived, and settled overflow leaves
oldest-first in original order.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from state_bounds import (  # noqa: E402
    archive_terminal_cards,
    bound_mailbox,
    is_settled,
    is_terminal,
)


class TestStateBounds(unittest.TestCase):
    def test_is_terminal_recognises_terminal_and_open_statuses(self):
        self.assertTrue(is_terminal({"status": "done"}))
        self.assertTrue(is_terminal({"status": "Rejected"}))
        self.assertFalse(is_terminal({"status": "in_progress"}))
        self.assertFalse(is_terminal({}))

    def test_archive_terminal_cards_moves_terminal_and_keeps_open_unchanged(self):
        open_card = {"id": "a", "status": "open", "title": "keep"}
        done_card = {"id": "b", "status": "done"}
        archive = []
        remaining = archive_terminal_cards([open_card, done_card], archive)
        self.assertEqual(remaining, [open_card])
        self.assertIs(remaining[0], open_card)
        self.assertEqual(archive, [done_card])

    def test_archive_terminal_cards_appends_to_existing_archive(self):
        prior = {"id": "old", "status": "closed"}
        archive = [prior]
        remaining = archive_terminal_cards(
            [{"id": "n", "status": "cancelled"}], archive)
        self.assertEqual(remaining, [])
        self.assertIs(archive[0], prior)
        self.assertEqual(archive[1]["id"], "n")

    def test_is_settled_checks_delivered_or_read(self):
        self.assertTrue(is_settled({"delivered": True}))
        self.assertTrue(is_settled({"read": True}))
        self.assertFalse(is_settled({"delivered": False, "read": False}))
        self.assertFalse(is_settled({}))

    def test_bound_mailbox_never_archives_unread_mail(self):
        unread = [{"id": i, "read": False} for i in range(5)]
        archive = []
        kept = bound_mailbox(unread, archive, cap=0)
        self.assertEqual(kept, unread)
        self.assertEqual(archive, [])

    def test_bound_mailbox_archives_oldest_settled_overflow_in_order(self):
        messages = [
            {"id": 1, "read": True},
            {"id": 2, "read": False},
            {"id": 3, "delivered": True},
            {"id": 4, "read": True},
        ]
        archive = []
        kept = bound_mailbox(messages, archive, cap=1)
        self.assertEqual([m["id"] for m in archive], [1, 3])
        self.assertEqual([m["id"] for m in kept], [2, 4])

    def test_bound_mailbox_noop_when_under_cap(self):
        messages = [{"id": 1, "read": True}]
        archive = []
        self.assertEqual(bound_mailbox(messages, archive, cap=10), messages)
        self.assertEqual(archive, [])

    def test_bound_mailbox_rejects_negative_cap(self):
        with self.assertRaises(ValueError):
            bound_mailbox([], [], cap=-1)


if __name__ == '__main__':
    unittest.main()
