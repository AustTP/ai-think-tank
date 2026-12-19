"""ELI-38/39: full meeting minutes reach the Library.

The meeting card's note gets truncated by downstream digests; the
executor must persist the complete minutes to library/minutes/ and point
the note at the file, fail-open on write errors.
"""
import json
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402
import agents.minutes_persist as minutes_persist  # noqa: E402


class PersistMinutes(unittest.TestCase):
    def setUp(self):
        self._dir = serve.LIBRARY_DIR
        _minutes = os.path.join(self._dir, 'minutes')
        os.makedirs(_minutes, exist_ok=True)
        for name in os.listdir(_minutes):
            if name.startswith('test-meeting-'):
                os.unlink(os.path.join(_minutes, name))

    def test_full_minutes_are_readable(self):
        path = minutes_persist.persist_meeting_minutes(
            'test-meeting-1', 'ATTENDEES: ruth, priya\nDECISIONS: ship it')
        self.assertTrue(path)
        data = json.load(open(path, encoding='utf-8'))
        self.assertEqual(data['meetingId'], 'test-meeting-1')
        self.assertIn('ship it', data['minutes'])

    def test_unsafe_id_is_slugified(self):
        path = minutes_persist.persist_meeting_minutes(
            'task/../x y', 'm')
        self.assertTrue(path)
        # '/' becomes '_' so the basename can never escape the minutes dir
        self.assertEqual(os.path.basename(path), 'task_.._x_y.json')
        self.assertEqual(os.path.dirname(path),
                         os.path.join(serve.LIBRARY_DIR, 'minutes'))

    def test_write_failure_is_fail_open(self):
        with unittest.mock.patch.object(minutes_persist.os, 'makedirs',
                                        side_effect=OSError('disk')):
            self.assertEqual(
                minutes_persist.persist_meeting_minutes('test-meeting-2',
                                                        'm'), '')


class ExecutorWiring(unittest.TestCase):
    """The meeting executor's success store points the card note at the
    persisted full-minutes file (and still closes when persistence
    fails)."""

    def _run_meeting(self, persist):
        import content  # the exec-merged content_parts namespace
        import sim
        import agents.minutes_persist

        stored = {}

        def _store(task_id, result):
            stored['task_id'] = task_id
            stored['result'] = result

        snapshot = {'agents': {}}

        def _name(_snap, agent_id):
            return agent_id or 'nobody'

        task = {'id': 'task-meeting-wire-1', 'taskType': 'meeting',
                'title': 'Retrospective', 'instructions': 'discuss',
                'attendees': ['ruth'], 'facilitatorId': 'nora'}
        with unittest.mock.patch.object(content, '_serve') as fake_serve, \
             unittest.mock.patch.object(content, 'skill_prompts'), \
             unittest.mock.patch.object(content, '_plain_completion',
                                        return_value='FULL MINUTES TEXT'), \
             unittest.mock.patch.object(content, '_agent_name', _name), \
             unittest.mock.patch.object(sim, '_store_content_result',
                                        _store), \
             unittest.mock.patch.object(agents.minutes_persist,
                                        'persist_meeting_minutes', persist):
            fake_serve._task_budget_exhausted.return_value = False
            fake_serve._resolve_model_tier.return_value = 'vendor/model'
            fake_serve._task_budget_spent.return_value = (0.0, 0)
            # Legacy single-call scribe: the deterministic rounds protocol
            # (default) makes one call per speaker, so this wiring test pins
            # the legacy path explicitly via MEETING_PROTOCOL=panel.
            fake_serve._load_env.return_value = {'MEETING_PROTOCOL': 'panel'}
            # An internal task: no engagement scope reaches the persist call.
            fake_serve._task_client_scope.return_value = None
            content._run_meeting_content(snapshot, 'nora', task)
        return stored['result']

    def test_success_note_carries_the_library_path(self):
        seen = {}
        result = self._run_meeting(
            lambda *a, **k: seen.update(k) or '/lib/minutes/task-meeting-wire-1.json')
        self.assertTrue(result['ok'])
        self.assertIn('FULL MINUTES TEXT', result['note'])
        self.assertIn('Full minutes saved to: '
                      '/lib/minutes/task-meeting-wire-1.json', result['note'])
        # Internal meeting: the minutes keep the legacy minutes/ tree.
        self.assertIsNone(seen.get('scope'))

    def test_persistence_failure_still_closes_the_meeting(self):
        result = self._run_meeting(lambda *a, **k: '')
        self.assertTrue(result['ok'])
        self.assertEqual(result['note'], 'FULL MINUTES TEXT')


if __name__ == '__main__':
    unittest.main()
