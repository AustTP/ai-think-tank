"""Fast/Slow pre-triage for the Telegram alert digest (425, 2026-12-28):
deterministic rules rule the routine internal-signal scatter out of the VP
triage BEFORE any model call, and a near-failure exception promotes a class
back to the slow path (DeepSeek-harness panel verdict, from the 2026-12-28
[DISCUSS] minutes)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402

NOW = 1800000000.0


def _row(ts, action='provider_pivot', details='{}'):
    import json as _json
    return (float(ts), action,
            details if isinstance(details, str) else _json.dumps(details))


def _run_digest(rows, rules=None):
    """Run one digest write with the given internal-signal rows. Returns the
    written file text."""
    content = []

    def execute(sql, *params):
        m = mock.MagicMock()
        if 'SELECT ts, action, details' in sql:
            m.fetchall.return_value = list(rows)
        else:
            m.fetchall.return_value = []
        return m

    conn = mock.MagicMock()
    conn.execute.side_effect = execute
    fake_db = mock.MagicMock()
    fake_db.return_value.__enter__ = lambda s: conn
    fake_db.return_value.__exit__ = lambda s, *a: False
    fake_open = mock.mock_open()
    fake_open.side_effect = None
    fake_open.reset_mock()
    with mock.patch.object(serve, '_db', fake_db), \
            mock.patch.object(serve, '_safe_library_path',
                              return_value='/tmp/digest-fastpath.md'), \
            mock.patch.object(serve, 'log_action'), \
            mock.patch.object(serve, '_pod_shop_lines', return_value=[]), \
            mock.patch.object(serve, '_participation_lines',
                              return_value=[]), \
            mock.patch.object(serve, '_agent_rules_table',
                              side_effect=(lambda key: (rules or {}).get(key) or [])), \
            mock.patch.object(serve.os.path, 'dirname',
                              return_value='/tmp'), \
            mock.patch('builtins.open', fake_open):
        serve.write_telegram_alert_digest(now=NOW)
    for call in fake_open().write.call_args_list:
        content.append(call.args[0])
    return '\n'.join(content)


class FastPathRoutine(unittest.TestCase):
    def test_routine_class_collapses_to_a_summary_line(self):
        # Two provider_pivot rows, nearest failure an hour away: the class
        # must collapse to a fast-path summary line with no sampled
        # occurrences -- the model never triages routine reroute scatter.
        rows = [
            _row(NOW - 100),
            _row(NOW - 50, 'provider_pivot',
                 {'from': 'z-ai/glm-5.3-flash', 'to': 'straitly:z-ai/glm-5.3-flash'}),
            _row(NOW - 4 * 3600, 'credits_pause_started'),
            _row(NOW - 9 * 3600, 'task_requeued_unreachable',
                 {'agent': 'ada', 'room': 'observatory'}),
        ]
        text = _run_digest(rows)
        self.assertIn('## Fast-path pre-triage', text)
        self.assertIn('- provider_pivot: x2', text)
        self.assertIn('no occurrences sampled', text)
        self.assertNotIn('### provider_pivot (x', text)  # no slow-path section body
        # Failures and ordinary candidate classes keep their full sections.
        self.assertIn('### credits_pause_started (x1', text)
        self.assertIn('### task_requeued_unreachable (x1', text)

    def test_near_failure_promotes_the_class_to_the_slow_path(self):
        # A pivot row within 120s of a credits pause is the funding storm,
        # not routine reroute: the class keeps its full section AND the
        # fast-path line says it was promoted.
        rows = [
            _row(NOW - 100),
            _row(NOW - 40, 'credits_pause_started'),
        ]
        text = _run_digest(rows)
        self.assertIn('latest ', text)
        self.assertIn('provider_pivot: x1', text)
        self.assertIn('promoted', text)
        self.assertIn('### provider_pivot (x1', text)  # slow path keeps the samples

    def test_failure_outside_the_promotion_window_does_not_promote(self):
        rows = [
            _row(NOW - 10000),
            _row(NOW - 50, 'credits_pause_started'),
        ]
        text = _run_digest(rows)
        self.assertIn('- provider_pivot: x1', text)
        self.assertNotIn('promoted', text)
        self.assertNotIn('### provider_pivot (x', text)

    def test_operator_candidate_rule_blocks_the_fast_path(self):
        rows = [
            _row(NOW - 100),
            _row(NOW - 50),
        ]
        text = _run_digest(rows, rules={'internalSignalCandidateActions':
                                        ['provider_pivot']})
        self.assertNotIn('## Fast-path pre-triage', text)
        self.assertIn('### provider_pivot (x2', text)

    def test_operator_routine_rule_adds_a_class(self):
        rows = [
            _row(NOW - 100, 'task_requeued_unreachable',
                 {'agent': 'ada', 'room': 'observatory'}),
            _row(NOW - 4 * 3600, 'credits_pause_started'),
        ]
        text = _run_digest(rows, rules={'internalSignalRoutineActions':
                                        ['task_requeued_unreachable']})
        self.assertIn('- task_requeued_unreachable: x1', text)
        self.assertNotIn('### task_requeued_unreachable (x', text)

    def test_no_routine_rows_means_no_fast_path_section(self):
        rows = [
            _row(NOW - 9 * 3600, 'task_requeued_unreachable',
                 {'agent': 'ada', 'room': 'observatory'}),
        ]
        text = _run_digest(rows)
        self.assertNotIn('## Fast-path pre-triage', text)
        self.assertIn('### task_requeued_unreachable (x1', text)


if __name__ == '__main__':
    unittest.main()
