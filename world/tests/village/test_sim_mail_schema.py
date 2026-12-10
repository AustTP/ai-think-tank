"""Collaboration layer slice 1 (operator, 2026-12-10): mailbox entries are
stamped with M365-style structured fields -- id, threadId, from, to, subject,
attachments -- ADDITIVELY, so every existing producer (22 call sites) and
every existing reader (.get('kind')/.get('text')/.get('read')) keeps working.

Rules of record live in library/skills/collaboration-layer.md:
- threadId groups a conversation: cardKey -> issueKey -> taskId -> about,
  else th-solo-<id>.
- 'from' defaults to 'system'; _deliver_mail maps a payload sender.
- 'to' carries the receiving agent's id when the agent dict has one.
- subject falls back title -> kind-derived.
- attachments default to [] (file references, never inline blobs).
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import sim  # noqa: E402


class StructuredMailFields(unittest.TestCase):
    def _agent(self, agent_id='ada'):
        return {'id': agent_id, 'name': 'Ada', 'mailbox': []}

    def test_append_stamps_the_full_schema(self):
        a = self._agent()
        sim._append_mailbox(a, {'kind': 'supervisor_brief', 'text': 'hi',
                                'ts': 1700000000000})
        m = a['mailbox'][0]
        self.assertTrue(m['id'].startswith('msg-1700000000000-'))
        self.assertEqual(m['threadId'], 'th-solo-' + m['id'])
        self.assertEqual(m['from'], 'system')
        self.assertEqual(m['to'], ['ada'])
        self.assertEqual(m['subject'], 'Supervisor Brief')
        self.assertEqual(m['attachments'], [])
        self.assertFalse(m['read'])
        self.assertEqual(m['text'], 'hi')  # legacy field survives

    def test_thread_groups_on_task_ref(self):
        a = self._agent()
        sim._append_mailbox(a, {'kind': 'review_denial', 'about': 'task-7',
                                'text': 'x', 'ts': 1})
        sim._append_mailbox(a, {'kind': 'card_pattern_suppressed',
                                'taskId': 'task-7', 'text': 'y', 'ts': 2})
        self.assertEqual(a['mailbox'][0]['threadId'], 'th-task-7')
        self.assertEqual(a['mailbox'][1]['threadId'], 'th-task-7')

    def test_card_key_wins_over_issue_key(self):
        a = self._agent()
        sim._append_mailbox(a, {'kind': 'note', 'cardKey': 'task-9',
                                'issueKey': 'BEN-1', 'text': 'x'})
        self.assertEqual(a['mailbox'][0]['threadId'], 'th-task-9')

    def test_explicit_fields_are_preserved(self):
        a = self._agent()
        entry = {'kind': 'note', 'text': 'x', 'ts': 5,
                 'id': 'msg-fixed', 'threadId': 'th-fixed',
                 'from': 'ben', 'subject': 'Kickoff',
                 'attachments': [{'name': 'doc.md', 'path': 'library/d.md',
                                  'size': 10}]}
        sim._append_mailbox(a, entry)
        m = a['mailbox'][0]
        self.assertEqual(m['id'], 'msg-fixed')
        self.assertEqual(m['threadId'], 'th-fixed')
        self.assertEqual(m['from'], 'ben')
        self.assertEqual(m['subject'], 'Kickoff')
        self.assertEqual(m['attachments'][0]['name'], 'doc.md')

    def test_dedup_update_keeps_thread_id(self):
        a = self._agent()
        sim._append_mailbox(a, {'kind': 'review_denial', 'about': 'task-3',
                                'text': 'first', 'ts': 1})
        first = a['mailbox'][0]
        sim._upsert_rejection_mailbox(a, {'kind': 'review_denial',
                                          'about': 'task-3',
                                          'text': 'second', 'ts': 2})
        self.assertEqual(len(a['mailbox']), 1)
        self.assertEqual(a['mailbox'][0]['text'], 'second')
        self.assertEqual(a['mailbox'][0]['threadId'], first['threadId'])

    def test_agent_without_id_gets_no_to_field(self):
        a = {'name': 'Ghost', 'mailbox': []}
        sim._append_mailbox(a, {'kind': 'note', 'text': 'x'})
        self.assertNotIn('to', a['mailbox'][0])


class DeliverMailSender(unittest.TestCase):
    def _state(self):
        return {'agents': {'ada': {'id': 'ada', 'name': 'Ada'}},
                'agentRoster': [{'id': 'ada', 'name': 'Ada'}]}

    def test_payload_from_maps_to_entry(self):
        state = self._state()
        sim._deliver_mail(state, 'ada', 'note',
                          {'text': 'hello', 'from': 'ben',
                           'cardKey': 'task-11'}, route_if_idle=False)
        m = state['agents']['ada']['mailbox'][0]
        self.assertEqual(m['from'], 'ben')
        self.assertEqual(m['threadId'], 'th-task-11')

    def test_subject_rides_the_payload(self):
        state = self._state()
        sim._deliver_mail(state, 'ada', 'note',
                          {'text': 'hello', 'subject': 'Standup moved'},
                          route_if_idle=False)
        m = state['agents']['ada']['mailbox'][0]
        self.assertEqual(m['subject'], 'Standup moved')


if __name__ == '__main__':
    unittest.main()
