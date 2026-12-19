"""Operator outcomes -> team lessons: taste from real-world feedback.

Owner direction 2026-12-11: before a revenue surface exists, the operator's
own close decisions are the most authentic taste signal the tank has. An
operator cancel already carries provenance (cancelledBy/cancelledReason);
this loop makes it LEARN: the same card family cancelled twice in 7 days
mints one '[OPERATOR OUTCOME] <root>: write the rule' card, and its done-note
becomes a standing teamLesson injected into future same-family instructions
(the proven reject-pattern idiom, fed by operator reality instead of peer
review).
"""
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve
import sim

_TMP_DIR = None
_PATCHER = None


def setUpModule():
    global _TMP_DIR, _PATCHER
    _TMP_DIR = tempfile.mkdtemp(prefix='think-tank-operator-outcomes-')
    _PATCHER = unittest.mock.patch.multiple(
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


def _outcome(root, title='X', team='june', reason='operator cancelled',
             kind='cancel', age_ms=0, now_ms=0):
    return {'atMs': now_ms - age_ms, 'taskId': 'task-1',
            'title': title, 'titleRoot': root, 'issueKey': '',
            'teamId': team, 'taskType': 'task', 'room': 'pressoffice',
            'kind': kind, 'reason': reason}


def _state(outcomes):
    return {'tasks': {}, 'agents': {}, 'agentRoster': [],
            'operatorOutcomes': outcomes}


class OperatorOutcomeStep(unittest.TestCase):
    def setUp(self):
        self.now = 1797028000000
        # queue_work mints cards in-state; give it the minimum shape it needs.
        self.state = _state([])
        self.state['workQueue'] = []

    def test_single_cancel_never_mints(self):
        self.state['operatorOutcomes'] = [
            _outcome('distill', now_ms=self.now)]
        with unittest.mock.patch.object(serve, 'log_action'):
            sim._operator_outcome_step(self.state, self.now)
        self.assertEqual(self.state.get('workQueue'), [])

    def test_same_family_cancelled_twice_mints_one_rule_card(self):
        root = 'distill recent think tank knowledge'
        self.state['operatorOutcomes'] = [
            _outcome(root, reason='Stale close: zombie twin', age_ms=3600_000,
                     now_ms=self.now),
            _outcome(root, reason='Stale close: blocks cadence', age_ms=600_000,
                     now_ms=self.now)]
        with unittest.mock.patch.object(serve, 'log_action') as la:
            sim._operator_outcome_step(self.state, self.now)
        queued = self.state['workQueue']
        self.assertEqual(len(queued), 1)
        self.assertIn('[OPERATOR OUTCOME]', queued[0]['title'])
        self.assertIn(root[:60], queued[0]['title'])
        self.assertIn('Stale close: zombie twin', queued[0]['instructions'])
        self.assertIn('Stale close: blocks cadence', queued[0]['instructions'])
        self.assertTrue(any(c[0][1] == 'operator_outcome_pattern'
                            for c in la.call_args_list))

    def test_two_distinct_families_do_not_cross_the_threshold(self):
        self.state['operatorOutcomes'] = [
            _outcome('distill', now_ms=self.now),
            _outcome('press kit', now_ms=self.now)]
        with unittest.mock.patch.object(serve, 'log_action'):
            sim._operator_outcome_step(self.state, self.now)
        self.assertEqual(self.state.get('workQueue'), [])

    def test_cooldown_prevents_remint_inside_the_window(self):
        root = 'distill'
        self.state['operatorOutcomes'] = [
            _outcome(root, age_ms=3600_000, now_ms=self.now),
            _outcome(root, age_ms=600_000, now_ms=self.now)]
        with unittest.mock.patch.object(serve, 'log_action'):
            sim._operator_outcome_step(self.state, self.now)
            sim._operator_outcome_step(self.state, self.now + 31 * 60 * 1000)
        self.assertEqual(len(self.state['workQueue']), 1)

    def test_done_note_harvests_into_team_lessons(self):
        root = 'distill'
        title = '[OPERATOR OUTCOME] distill -- write the rule'
        self.state['operatorOutcomes'] = [
            _outcome(root, age_ms=3600_000, now_ms=self.now),
            _outcome(root, age_ms=600_000, now_ms=self.now)]
        with unittest.mock.patch.object(serve, 'log_action'):
            sim._operator_outcome_step(self.state, self.now)
        card_id = self.state['workQueue'][0].get('id') or 'task-9'
        self.state['tasks'][card_id] = {
            'id': card_id, 'title': title, 'status': 'done',
            'note': 'Only mint distill cards with a 24h staleness guard.'}
        later = self.now + 31 * 60 * 1000
        with unittest.mock.patch.object(serve, 'log_action'):
            sim._operator_outcome_step(self.state, later)
        lesson = (self.state.get('teamLessons') or {}).get(
            repr(('june', 'task')))
        self.assertIsNotNone(lesson)
        self.assertIn('staleness guard', lesson['lesson'])
        self.assertEqual(lesson['source'], 'operator-outcomes')


if __name__ == '__main__':
    unittest.main()
