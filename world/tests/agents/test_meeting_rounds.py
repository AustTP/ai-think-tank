"""The deterministic meeting panel (operator, 2026-12-16).

The legacy meeting executor was ONE model call role-playing every attendee:
the low band invented papers ("Paper 12"), tank components
("Context_Manager"), and owners; the mid band failed its call outright. The
rounds protocol convenes the panel ONE SPEAKER PER CALL -- each turn speaks
only as itself, sees the real transcript so far, and every citation-style id
is mechanically checked against the READ: source (one grounded rewrite, then
an ungrounded flag). The scribe writes minutes only from the real transcript
and its citations are validated too; a scribe that keeps inventing
citations fails closed instead of writing plausible fiction.
"""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402
import sim  # noqa: E402
import agents.minutes_persist  # noqa: E402

SOURCE = ('--- source.md ---\n'
          '1. 2609.00546 Runtime-Independent Persistent Agents\n'
          '2. 2609.00662 Drift-Aware LLM Routing\n')


class MeetingRounds(unittest.TestCase):
    """_run_meeting_content under MEETING_PROTOCOL=rounds (the default)."""

    def _run(self, reply_for, persist=lambda *a, **k: '/lib/m.json', env=None,
             task=None):
        import content
        stored = {}

        def _store(task_id, result):
            stored[task_id] = result

        snapshot = {'agents': {}}

        def _name(_snap, agent_id):
            return agent_id or 'nobody'

        task = task or {
            'id': 'task-rounds-1', 'taskType': 'meeting',
            'title': 'Synthesize the paper triage', 'instructions': 'discuss',
            'attendees': ['ruth', 'priya'], 'facilitatorId': 'nora'}
        env = env if env is not None else {'MEETING_PROTOCOL': 'rounds'}
        with unittest.mock.patch.object(content, '_serve') as fake_serve, \
                unittest.mock.patch.object(content, 'skill_prompts'), \
                unittest.mock.patch.object(content, '_plain_completion',
                                           side_effect=reply_for), \
                unittest.mock.patch.object(content, '_agent_name', _name), \
                unittest.mock.patch.object(content, '_meeting_source_material',
                                           return_value=SOURCE), \
                unittest.mock.patch.object(sim, '_store_content_result',
                                           _store), \
                unittest.mock.patch.object(agents.minutes_persist,
                                           'persist_meeting_minutes', persist):
            fake_serve._task_budget_exhausted.return_value = False
            fake_serve._resolve_model_tier.return_value = 'vendor/model'
            fake_serve._task_budget_spent.return_value = (0.0, 0)
            fake_serve._load_env.return_value = env
            # Internal test task: no engagement scope on the persist call.
            fake_serve._task_client_scope.return_value = None
            content._run_meeting_content(snapshot, 'nora', task)
        return stored

    @staticmethod
    def _role(messages):
        user = messages[1]['content']
        if 'Write the minutes now' in user:
            return 'scribe'
        if 'Frame what the panel must decide' in user:
            return 'open'
        if 'Rewrite your position' in user:
            return 'retry'
        if 'Give YOUR position' in user:
            return 'position'
        return 'unknown'

    def test_one_call_per_speaker_and_real_transcript(self):
        calls = []

        def reply_for(model, messages, max_tokens, **kw):
            role = self._role(messages)
            calls.append(role)
            if role == 'open':
                return 'We decide integrations, grounded only in the source.'
            if role == 'position':
                who = ('ruth' if 'you are ruth' in
                       messages[0]['content'].lower() else 'priya')
                return f'{who} backs 2609.00546 for the harness; rejects edge serving.'
            return 'Minutes: decisions from the transcript only.'

        seen = self._run(reply_for)
        result = seen['task-rounds-1']
        self.assertTrue(result['ok'])
        # open + 2 attendees + scribe: one call per speaker, no panel call.
        self.assertEqual(calls.count('position'), 2)
        self.assertEqual(calls.count('open'), 1)
        self.assertEqual(calls.count('scribe'), 1)
        self.assertIn('[DETERMINISTIC PANEL TRANSCRIPT', result['note'])
        self.assertIn('nora: We decide integrations', result['note'])
        self.assertIn('ruth backs 2609.00546', result['note'])
        self.assertIn('priya backs 2609.00546', result['note'])
        self.assertNotIn('ungrounded', result['note'])

    def test_fabricated_id_gets_one_grounded_rewrite(self):
        calls = []

        def reply_for(model, messages, max_tokens, **kw):
            role = self._role(messages)
            calls.append(role)
            if role in ('position', 'retry') and 'you are ruth' in \
                    messages[0]['content'].lower():
                return ('ruth backs 2609.99999 (not in the source) for routing.'
                        if role == 'position'
                        else 'ruth backs 2609.00662 for routing.')
            if role == 'open':
                return 'nora opens.'
            if role == 'position':
                return 'priya passes.'
            return 'Minutes.'

        seen = self._run(reply_for)
        result = seen['task-rounds-1']
        self.assertTrue(result['ok'])
        # The retry is a second call for the SAME speaker, and the grounded
        # rewrite replaces the bad turn: the fabricated id never lands.
        self.assertIn('ruth backs 2609.00662', result['note'])
        self.assertNotIn('2609.99999', result['note'])
        self.assertNotIn('ungrounded', result['note'])

    def test_still_fabricating_marks_the_turn_ungrounded(self):
        calls = []

        def reply_for(model, messages, max_tokens, **kw):
            role = self._role(messages)
            calls.append(role)
            if role in ('position', 'retry') and 'you are ruth' in \
                    messages[0]['content'].lower():
                return 'ruth backs 2609.99999 regardless.'
            if role == 'open':
                return 'nora opens.'
            if role == 'position':
                return 'priya passes.'
            return 'Minutes.'

        seen = self._run(reply_for)
        result = seen['task-rounds-1']
        self.assertTrue(result['ok'])
        self.assertIn('ruth backs 2609.99999', result['note'])
        self.assertIn('[ungrounded citation -- excluded from decisions]',
                      result['note'])

    def test_speaker_silence_is_recorded_and_meeting_still_closes(self):
        def reply_for(model, messages, max_tokens, **kw):
            role = self._role(messages)
            if role == 'open':
                return 'nora opens.'
            if role == 'position' and 'you are ruth' in \
                    messages[0]['content'].lower():
                return ''
            if role == 'position':
                return 'priya backs 2609.00546.'
            return 'Minutes.'
        seen = self._run(reply_for)
        result = seen['task-rounds-1']
        self.assertTrue(result['ok'])
        self.assertIn('ruth: (no response)', result['note'])
        self.assertIn('priya backs 2609.00546', result['note'])

    def test_scribe_inventing_citations_fails_closed(self):
        def reply_for(model, messages, max_tokens, **kw):
            role = self._role(messages)
            if role == 'open':
                return 'nora opens.'
            if role in ('position', 'retry'):
                return 'backs 2609.00546.'
            # Both scribe attempts invent an id the transcript never made.
            return 'Minutes citing 2609.42424 as the winner.'
        seen = self._run(reply_for)
        result = seen['task-rounds-1']
        self.assertFalse(result['ok'])
        self.assertIn('turn-based panel could not complete', result['note'])
        self.assertNotIn('2609.42424', result['note'])

    def test_quorum_fail_closed_when_every_speaker_is_silent(self):
        def reply_for(model, messages, max_tokens, **kw):
            role = self._role(messages)
            if role == 'open':
                return 'nora opens.'
            return ''
        seen = self._run(reply_for)
        result = seen['task-rounds-1']
        self.assertFalse(result['ok'])
        self.assertIn('no minutes were written', result['note'])

    def test_panel_env_reverts_to_the_legacy_single_call(self):
        calls = []

        def reply_for(model, messages, max_tokens, **kw):
            calls.append(self._role(messages))
            return 'LEGACY MINUTES'
        seen = self._run(reply_for, env={'MEETING_PROTOCOL': 'panel'})
        result = seen['task-rounds-1']
        self.assertTrue(result['ok'])
        self.assertEqual(len(calls), 1)
        self.assertTrue(result['note'].startswith('LEGACY MINUTES'))

    def test_zero_attendees_uses_the_legacy_path(self):
        calls = []

        def reply_for(model, messages, max_tokens, **kw):
            calls.append(self._role(messages))
            return 'LEGACY MINUTES'
        task = {'id': 'task-rounds-2', 'taskType': 'meeting',
                'title': 'Solo memo', 'instructions': 'discuss',
                'attendees': [], 'facilitatorId': 'nora'}
        seen = self._run(reply_for, env={}, task=task)
        self.assertTrue(seen['task-rounds-2']['ok'])
        self.assertEqual(len(calls), 1)


if __name__ == '__main__':
    unittest.main()
