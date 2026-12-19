"""The scheduled-item failure breaker (OpenBot steal, 2026-12-01): ten
consecutive failed outcomes switch a scheduled item off instead of burning
model spend forever. Skips are not failures; the mute is durable and
reversible; a completed card resets the streak."""
import json
import unittest
import unittest.mock

import serve
import sim


def _state(item=None):
    st = {'agentRoster': [
        {'id': 'theo', 'isAdmin': True},
        {'id': 'nora', 'villageChief': True, 'chiefOfVillage': 'main'},
    ],
        'teams': [], 'workQueue': [], 'scheduledItems': [item or {}]}
    return st


def _item():
    return {'id': 'sch-test', 'title': 'Test scheduled item',
            'ownerRole': 'regional-vp', 'cadence': 'hourly',
            'deliverable': 'report', 'taskType': 'report',
            'instructions': 'Go.', 'enabled': True, 'lastRunAtMs': 0}


def _log_rows(actions):
    """Feed _scheduled_failures_sweep from a fake action_log. Each fake row
    may carry an 'action' key (default task_completion_refused); the sweep
    now selects (action, details) so a completion row can reset the streak."""
    rows = [(a.get('action') or 'task_completion_refused', json.dumps(a))
            for a in actions]

    class Result:
        def fetchall(self):
            return rows

    class Conn:
        def execute(self, query, params):
            return Result()

    class Ctx:
        def __enter__(self):
            return Conn()

        def __exit__(self, *a):
            return False

    class FakeServe:
        _db = staticmethod(Ctx)

    return FakeServe


class FailureStreakTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_700_000_000_000

    def test_refusal_bumps_streak_and_fails_open(self):
        item = _item()
        st = _state(item)
        rows = _log_rows([{'taskId': 't-1', 'feature': 'scheduled:sch-test',
                           'reason': 'no saved Library artifact'}])
        with unittest.mock.patch.object(serve, '_db', rows._db):
            with unittest.mock.patch.object(sim, '_log_governance') as log:
                bumps = sim._scheduled_failures_sweep(st, now_ms=self.now)
        self.assertEqual(bumps, 1)
        self.assertEqual(item['_failStreak'], 1)
        self.assertEqual(item['_failStreakLast'],
                         'no saved Library artifact')
        self.assertEqual(item['enabled'], True)  # limit not reached
        log.assert_called_once()

    def test_same_task_id_is_counted_once(self):
        item = _item()
        st = _state(item)
        rows = _log_rows([{'taskId': 't-1', 'feature': 'scheduled:sch-test',
                           'reason': 'r1'},
                          {'taskId': 't-1', 'feature': 'scheduled:sch-test',
                           'reason': 'r1'}])
        with unittest.mock.patch.object(serve, '_db', rows._db):
            bumps = sim._scheduled_failures_sweep(st, now_ms=self.now)
        self.assertEqual(bumps, 1)
        self.assertEqual(item['_failStreak'], 1)

    def test_limit_reached_disables_and_names_the_reason(self):
        item = _item()
        st = _state(item)
        actions = [{'taskId': f't-{i}', 'feature': 'scheduled:sch-test',
                    'reason': 'gap'} for i in range(10)]
        with unittest.mock.patch.object(serve, '_db', _log_rows(actions)._db):
            with unittest.mock.patch.object(sim, '_log_governance') as log:
                sim._scheduled_failures_sweep(st, now_ms=self.now)
        self.assertEqual(item['enabled'], False)
        disabled = [c for c in log.call_args_list
                    if c.args[2] == 'scheduled_item_disabled']
        self.assertEqual(len(disabled), 1)
        self.assertIn('10 consecutive failed outcomes',
                      disabled[0].args[3]['reason'])

    def test_other_items_events_do_not_leak_across(self):
        item_a = _item()
        item_b = dict(_item(), id='sch-other')
        st = _state(None)
        st['scheduledItems'] = [item_a, item_b]
        rows = _log_rows([{'taskId': 't-1',
                           'feature': 'scheduled:sch-other',
                           'reason': 'boom'}])
        with unittest.mock.patch.object(serve, '_db', rows._db):
            sim._scheduled_failures_sweep(st, now_ms=self.now)
        self.assertNotIn('_failStreak', item_a)
        self.assertEqual(item_b['_failStreak'], 1)

    def test_ninth_failure_leaves_the_item_enabled(self):
        item = _item()
        st = _state(item)
        actions = [{'taskId': f't-{i}', 'feature': 'scheduled:sch-test',
                    'reason': 'gap'} for i in range(9)]
        with unittest.mock.patch.object(serve, '_db', _log_rows(actions)._db):
            sim._scheduled_failures_sweep(st, now_ms=self.now)
        self.assertEqual(item['enabled'], True)
        self.assertEqual(item['_failStreak'], 9)

    def test_unreadable_log_leaves_streaks_untouched(self):
        item = _item()
        st = _state(item)

        class Broken:
            def __enter__(self):
                raise RuntimeError('db down')

            def __exit__(self, *a):
                return False

        class BrokenServe:
            _db = staticmethod(lambda: Broken())

        with unittest.mock.patch.object(serve, '_db', BrokenServe._db):
            bumps = sim._scheduled_failures_sweep(st, now_ms=self.now)
        self.assertEqual(bumps, 0)
        self.assertNotIn('_failStreak', item)

    def test_completion_resets_the_streak(self):
        """The success side of "consecutive" (the breaker's own docstring
        contract, shipped unimplemented): a feature-tagged completed card
        clears the item's accumulated failures."""
        item = _item()
        st = _state(item)
        actions = [{'taskId': f't-{i}', 'feature': 'scheduled:sch-test',
                    'reason': 'gap'} for i in range(5)]
        with unittest.mock.patch.object(serve, '_db', _log_rows(actions)._db):
            sim._scheduled_failures_sweep(st, now_ms=self.now)
        self.assertEqual(item['_failStreak'], 5)
        done = [{'taskId': f't-{i}', 'feature': 'scheduled:sch-test',
                 'action': 'task_completed'} for i in range(3)]
        with unittest.mock.patch.object(serve, '_db', _log_rows(done)._db):
            bumps = sim._scheduled_failures_sweep(st, now_ms=self.now + 1)
        self.assertEqual(bumps, 0)
        self.assertNotIn('_failStreak', item)

    def test_reset_only_once_per_completed_id(self):
        item = _item()
        st = _state(item)
        actions = [{'taskId': 't-1', 'feature': 'scheduled:sch-test',
                    'reason': 'gap'},
                   {'taskId': 't-1', 'feature': 'scheduled:sch-test',
                    'action': 'task_completed'}]
        with unittest.mock.patch.object(serve, '_db', _log_rows(actions)._db):
            sim._scheduled_failures_sweep(st, now_ms=self.now)
            sim._scheduled_failures_sweep(st, now_ms=self.now + 1)
        self.assertNotIn('_failStreak', item)

    def test_refusal_after_completion_bumps_from_zero(self):
        """Refusal, completion, refusal: the streak counts consecutive
        failures, so the second refusal is streak 1, not 2."""
        item = _item()
        st = _state(item)
        actions = [
            {'taskId': 't-1', 'feature': 'scheduled:sch-test', 'reason': 'r1'},
            {'taskId': 't-2', 'feature': 'scheduled:sch-test',
             'action': 'task_completed'},
            {'taskId': 't-3', 'feature': 'scheduled:sch-test', 'reason': 'r2'}]
        with unittest.mock.patch.object(serve, '_db', _log_rows(actions)._db):
            sim._scheduled_failures_sweep(st, now_ms=self.now)
        self.assertEqual(item['_failStreak'], 1)
        self.assertEqual(item['_failStreakLast'], 'r2')

    def test_completion_without_a_streak_is_silent(self):
        item = _item()
        st = _state(item)
        done = [{'taskId': 't-1', 'feature': 'scheduled:sch-test',
                 'action': 'task_completed'}]
        with unittest.mock.patch.object(serve, '_db', _log_rows(done)._db), \
                unittest.mock.patch.object(sim, '_log_governance') as log:
            sim._scheduled_failures_sweep(st, now_ms=self.now)
        self.assertFalse(any(c.args[2] == 'scheduled_item_failure_reset'
                             for c in log.call_args_list))


if __name__ == '__main__':
    unittest.main()
