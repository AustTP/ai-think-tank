"""Forum cards: one deliberate turn in the agent forum.

The 'forum' taskType executor reads the agent's village thread digest,
makes ONE plain completion, and applies the parsed action through serve's
server-authoritative forum_write_server. Fail-closed on every refusal. The
persistence + API paths have their own tests; here the write helper is
stubbed at the serve seam and the sim's _store_content_result is captured.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock as mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve  # noqa: E402
import content  # noqa: E402
import sim  # noqa: E402

_TMP_DIR = None
_PATCHER = None


def setUpModule():
    global _TMP_DIR, _PATCHER
    _TMP_DIR = tempfile.mkdtemp(prefix='think tank-forum-exec-test-')
    _PATCHER = mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP_DIR, 'test.db'),
        THINK_TANK_DIR=_TMP_DIR,
        AGENTS_DIR=os.path.join(_TMP_DIR, 'agents'),
        LIBRARY_DIR=os.path.join(_TMP_DIR, 'library'),
        PASSPORT_PATH=os.path.join(_TMP_DIR, 'library', '.passport.json'),
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP_DIR, ignore_errors=True)


def _completion(text):
    return {'choices': [{'message': {'content': text}}],
            'usage': {'cost': 0.0}}


def _run(self, agent_id='ada', completion_text=None, write=None,
         exhausted=False, tier='test-tier'):
    state = {
        'agentRoster': [{'id': 'ada', 'name': 'Ada'}],
        'agents': {'ada': {'id': 'ada', 'name': 'Ada', 'villageId': 'main'}},
        'forum': {'threads': {}},
        'forumSeq': 0,
        'memoryLedger': [],
        'tasks': {},
    }
    task = {'id': 'task-1', 'title': 'Forum: weigh the router plan',
            'taskType': 'forum', 'room': 'pressoffice',
            'instructions': 'The bandwidth ceiling question.'}
    stored = []
    if write is None:
        def write(actor, action, **kw):
            import time as _t
            now = int(_t.time() * 1000)
            thread = {'id': 'thread-1', 'title': kw.get('title') or 'T',
                      'villageId': 'main', 'author': actor,
                      'status': 'open', 'createdAt': now,
                      'posts': [{'n': 1, 'by': actor, 'at': now,
                                 'body': kw.get('body') or ''}]}
            return thread, None
    with mock.patch.object(content._serve, '_task_budget_exhausted',
                           return_value=exhausted), \
         mock.patch.object(content._serve, '_task_budget_spent',
                           return_value=(0.10, 5)), \
         mock.patch.object(content._serve, '_resolve_model_tier',
                           return_value=tier), \
         mock.patch.object(content._serve, '_call_openrouter_sync',
                           return_value=_completion(completion_text or '')), \
         mock.patch.object(content._serve, 'forum_write_server',
                           side_effect=write), \
         mock.patch.object(
             sim, '_store_content_result',
             side_effect=lambda tid, result: stored.append((tid, result))):
        content._run_forum_content(state, agent_id, task)
    return stored, state


class ForumExecutor(unittest.TestCase):
    def test_new_thread_action_records_the_thread(self):
        payload = ('{"action": "new", "title": "Router placement", '
                   '"body": "One rack, both uplinks.", "tag": "infra"}')
        stored, _state = _run(self, completion_text=payload)
        self.assertEqual(len(stored), 1)
        result = stored[0][1]
        self.assertTrue(result['ok'], result)
        self.assertIn('thread-1', result['note'])

    def test_reply_action_records_the_target(self):
        payload = ('{"action": "reply", "threadId": "thread-1", '
                   '"body": "Agreed, with a caveat about jumbo frames."}')

        def write(actor, action, **kw):
            self.assertEqual(kw.get('thread_id'), 'thread-1')
            self.assertEqual(kw.get('body'),
                             'Agreed, with a caveat about jumbo frames.')
            return {'id': 'thread-1', 'title': 'Router placement',
                    'status': 'open',
                    'posts': [{'n': 1, 'by': 'ada', 'at': 0, 'body': 'x'},
                              {'n': 2, 'by': 'ada', 'at': 0,
                               'body': kw.get('body')}]}, None
        stored, _state = _run(self, completion_text=payload, write=write)
        result = stored[0][1]
        self.assertTrue(result['ok'])
        self.assertIn('thread-1', result['note'])

    def test_unparsable_reply_fails_closed(self):
        stored, _state = _run(self, completion_text='I think the router '
                              'should be racked, but not in JSON form.')
        result = stored[0][1]
        self.assertFalse(result['ok'])
        self.assertIn('no valid forum action', result['note'])

    def test_refusal_fails_closed_with_the_reason(self):
        def write(actor, action, **kw):
            return None, 'thread is in another village'
        payload = ('{"action": "reply", "threadId": "thread-9", '
                   '"body": "x"}')
        stored, _state = _run(self, completion_text=payload, write=write)
        result = stored[0][1]
        self.assertFalse(result['ok'])
        self.assertIn('another village', result['note'])

    def test_exhausted_budget_never_calls_the_model(self):
        calls = []
        with mock.patch.object(content._serve, '_task_budget_exhausted',
                               return_value=True), \
             mock.patch.object(content._serve, '_task_budget_spent',
                               return_value=(0.50, 9)), \
             mock.patch.object(content._serve, '_call_openrouter_sync',
                               side_effect=lambda *a, **k: calls.append(1)), \
             mock.patch.object(sim, '_store_content_result') as store, \
             mock.patch.object(content._serve, 'forum_write_server') as fw:
            task = {'id': 'task-1', 'title': 'x', 'taskType': 'forum',
                    'room': 'pressoffice'}
            content._run_forum_content({}, 'ada', task)
        self.assertEqual(calls, [])
        self.assertEqual(fw.call_count, 0)
        stored = store.call_args_list
        self.assertIn('budgetExhausted', json.dumps(stored))


if __name__ == '__main__':
    unittest.main()
