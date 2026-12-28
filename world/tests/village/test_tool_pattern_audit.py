"""Tool-trajectory audit (2026-12-28, JEV-as-auditor directive): tool_unknown
and tool_policy_denied events from the action log fold into bounded
per-(action, tool) counts; a pattern past the threshold mints ONE count-free
audit card on a 14-day mint-time cooldown. The sweep never gates a tool
call -- it is the post-hoc auditor, not a dispatcher.
"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))
import sim  # noqa: E402

NOW = 1_780_000_000_000


def _row(action='tool_unknown', tool='execute_script', age_s=0, task='task-x'):
    return ((NOW - age_s * 1000) / 1000.0, action,
            json.dumps({'tool': tool, 'taskId': task}))


def _state(**extra):
    base = {'sim': {'owner': 'server'}, 'agents': {}, 'tasks': {},
            'workQueue': [], 'lastToolPatternSweep': 0}
    base.update(extra)
    return base


class ToolEventAggregation(unittest.TestCase):
    def test_below_threshold_mints_nothing(self):
        state = _state()
        with mock.patch.object(sim, '_read_tool_event_rows',
                               return_value=[_row(), _row(age_s=60)]), \
                mock.patch.object(sim, 'queue_work') as qw:
            sim._tool_pattern_audit_step(state, NOW)
        qw.assert_not_called()
        self.assertEqual(state['_toolEventCounts']
                         [repr(('tool_unknown', 'execute_script'))]['count'], 2)

    def test_threshold_mints_one_audit_card(self):
        state = _state()
        rows = [_row(), _row(age_s=60), _row(age_s=120, task='task-y')]
        with mock.patch.object(sim, '_read_tool_event_rows', return_value=rows), \
                mock.patch.object(sim, 'queue_work') as qw, \
                mock.patch('serve.log_action') as log:
            sim._tool_pattern_audit_step(state, NOW)
        self.assertEqual(qw.call_count, 1)
        card = qw.call_args[0][1][0]
        self.assertIn('[PATTERN]', card['title'])
        self.assertIn('tool-trajectory', card['title'])
        self.assertIn('execute_script', card['title'])
        self.assertEqual(card['room'], 'observatory')
        self.assertEqual(card['deliverable'], 'note')
        self.assertIn('task task-y', card['instructions'])
        key = repr(('tool_unknown', 'execute_script'))
        self.assertIn(key, state['_toolPatternAuditState'])
        self.assertGreater(
            state['_toolPatternAuditState'][key]['cooldownUntil'], NOW)
        self.assertEqual(log.call_args[0][1], 'tool_pattern_flagged')
        self.assertEqual(log.call_args[0][2]['tool'], 'execute_script')

    def test_minted_title_is_count_free_and_stable(self):
        with mock.patch.object(sim, '_read_tool_event_rows',
                               return_value=[_row(age_s=i) for i in range(3)]), \
                mock.patch.object(sim, 'queue_work') as qw, \
                mock.patch('serve.log_action'):
            state = _state()
            sim._tool_pattern_audit_step(state, NOW)
        title1 = qw.call_args[0][1][0]['title']
        self.assertNotRegex(title1, r'x\d+')
        with mock.patch.object(sim, '_read_tool_event_rows',
                               return_value=[_row(age_s=i) for i in range(5)]), \
                mock.patch.object(sim, 'queue_work') as qw2, \
                mock.patch('serve.log_action'):
            state2 = _state()
            sim._tool_pattern_audit_step(state2, NOW)
        # 3 hits vs 5 hits: same pattern, same title -> twin dedup can catch it.
        self.assertEqual(title1, qw2.call_args[0][1][0]['title'])

    def test_separate_patterns_count_separately(self):
        state = _state()
        rows = [_row(), _row(age_s=1), _row(age_s=2),
                _row(action='tool_policy_denied'), _row(action='tool_policy_denied')]
        with mock.patch.object(sim, '_read_tool_event_rows', return_value=rows), \
                mock.patch.object(sim, 'queue_work') as qw, \
                mock.patch('serve.log_action'):
            sim._tool_pattern_audit_step(state, NOW)
        self.assertEqual(qw.call_count, 1)  # only the 3-hit group mints
        self.assertEqual(
            state['_toolEventCounts'][repr(('tool_policy_denied',
                                            'execute_script'))]['count'], 2)


class CadenceCooldownAndDedup(unittest.TestCase):
    def test_cadence_gate_blocks_second_read(self):
        state = _state()
        with mock.patch.object(sim, '_read_tool_event_rows',
                               return_value=[_row() for _ in range(3)]) as rd, \
                mock.patch.object(sim, 'queue_work'), \
                mock.patch('serve.log_action'):
            sim._tool_pattern_audit_step(state, NOW)
            sim._tool_pattern_audit_step(state, NOW + 1000)
        self.assertEqual(rd.call_count, 1)

    def test_mint_cooldown_blocks_remint(self):
        state = _state()
        with mock.patch.object(sim, '_read_tool_event_rows',
                               return_value=[_row() for _ in range(3)]), \
                mock.patch.object(sim, 'queue_work') as qw, \
                mock.patch('serve.log_action'):
            sim._tool_pattern_audit_step(state, NOW)
            state['lastToolPatternSweep'] = NOW - sim._TOOL_PATTERN_SWEEP_MS - 1
            sim._tool_pattern_audit_step(
                state, NOW + sim._TOOL_PATTERN_SWEEP_MS + 1)
        self.assertEqual(qw.call_count, 1)

    def test_live_audit_card_blocks_duplicate_mint(self):
        state = _state()
        with mock.patch.object(sim, '_read_tool_event_rows',
                               return_value=[_row() for _ in range(3)]), \
                mock.patch.object(sim, 'queue_work') as qw, \
                mock.patch('serve.log_action'):
            sim._tool_pattern_audit_step(state, NOW)
            key = repr(('tool_unknown', 'execute_script'))
            title = state['_toolPatternAuditState'][key]['title']
            state['lastToolPatternSweep'] = NOW - sim._TOOL_PATTERN_SWEEP_MS - 1
            # Expire the cooldown, keep a live card with the same title.
            state['_toolPatternAuditState'][key]['cooldownUntil'] = NOW - 1
            state['tasks']['task-live'] = {'id': 'task-live', 'title': title,
                                           'status': 'queued'}
            sim._tool_pattern_audit_step(
                state, NOW + sim._TOOL_PATTERN_SWEEP_MS + 1)
        self.assertEqual(qw.call_count, 1)

    def test_cursor_advances_and_does_not_double_count(self):
        state = _state()
        with mock.patch.object(sim, '_read_tool_event_rows',
                               return_value=[_row(age_s=1000), _row(age_s=2000)]):
            sim._tool_pattern_audit_step(state, NOW)
        self.assertEqual(state['toolEventSince'], (NOW - 1_000_000) / 1000.0)
        with mock.patch.object(sim, '_read_tool_event_rows', return_value=[]):
            state['lastToolPatternSweep'] = NOW - sim._TOOL_PATTERN_SWEEP_MS - 1
            sim._tool_pattern_audit_step(
                state, NOW + sim._TOOL_PATTERN_SWEEP_MS + 1)
        key = repr(('tool_unknown', 'execute_script'))
        self.assertEqual(state['_toolEventCounts'][key]['count'], 2)


class WindowPruning(unittest.TestCase):
    def test_counts_aged_out_of_window_are_pruned(self):
        stale_key = repr(('tool_unknown', 'old_thing'))
        state = _state(_toolEventCounts={
            stale_key: {'kind': 'tool_unknown', 'tool': 'old_thing',
                        'count': 9, 'lastAtMs': NOW - sim._TOOL_PATTERN_WINDOW_MS - 1,
                        'tasks': []}})
        with mock.patch.object(sim, '_read_tool_event_rows', return_value=[]), \
                mock.patch.object(sim, 'queue_work') as qw:
            sim._tool_pattern_audit_step(state, NOW)
        self.assertEqual(state['_toolEventCounts'], {})
        qw.assert_not_called()

    def test_flagged_state_is_capped(self):
        state = _state(_toolPatternAuditState={
            repr(('tool_unknown', 't%d' % i)): {'cooldownUntil': NOW + i}
            for i in range(sim._TOOL_PATTERN_FLAG_MAX + 10)})
        with mock.patch.object(sim, '_read_tool_event_rows',
                               return_value=[_row() for _ in range(3)]), \
                mock.patch.object(sim, 'queue_work'), \
                mock.patch('serve.log_action'):
            sim._tool_pattern_audit_step(state, NOW)
        self.assertEqual(len(state['_toolPatternAuditState']),
                         sim._TOOL_PATTERN_FLAG_MAX)


class DbFailOpen(unittest.TestCase):
    def test_read_failure_mints_nothing_and_keeps_cursor(self):
        state = _state()
        with mock.patch.object(sim, '_read_tool_event_rows',
                               side_effect=RuntimeError('db down')), \
                mock.patch.object(sim, 'queue_work') as qw:
            sim._tool_pattern_audit_step(state, NOW)
        qw.assert_not_called()
        self.assertNotIn('toolEventSince', state)
        # Cadence still advanced: the retry is the next sweep, not a hot loop.
        self.assertEqual(state['lastToolPatternSweep'], NOW)

    def test_malformed_details_row_is_skipped(self):
        state = _state()
        rows = [((NOW / 1000.0), 'tool_unknown', 'not json'),
                ((NOW / 1000.0), 'tool_unknown', None)]
        with mock.patch.object(sim, '_read_tool_event_rows', return_value=rows), \
                mock.patch.object(sim, 'queue_work') as qw:
            sim._tool_pattern_audit_step(state, NOW)
        qw.assert_not_called()
        self.assertEqual(state['_toolEventCounts'], {})


if __name__ == '__main__':
    unittest.main()
