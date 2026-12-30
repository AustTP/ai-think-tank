"""The readout-grade digest step (426, 2026-12-28): continuous health
counters appended to every alert digest, with a roll-up CSV as the
band-fitting deliverable (the RealSim-method steal from
library/analysis/observatory-readout-grade-task-47305.md)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402

NOW = 1800000000.0
CUTOFF = NOW - 3600.0


def _row(ts, action, details=None):
    import json as _json
    return (float(ts), action,
            details if isinstance(details, str) else _json.dumps(details or {}))


class CounterExtraction(unittest.TestCase):
    def test_hour_rates_and_verdicts(self):
        rows = [
            _row(NOW - 100, 'repair_loop_stopped', {'taskId': 't1'}),
            _row(NOW - 90, 'card_pattern_suppressed', {'taskId': 't2'}),
            _row(NOW - 80, 'finding_triage_unsure',
                 {'headline': 'h', 'choice': 'file_bug', 'confidence': 0.3}),
            _row(NOW - 70, 'grade_artifact_mismatch', {'taskId': 't3'}),
        ]
        counters = {(k): (v, verdict)
                    for k, _l, v, verdict, _b in serve.readout_grade_counters(
                        NOW, CUTOFF, 7, rows)}
        # 7 alerts in a 1h window: inside the 4-8 green band.
        self.assertEqual(counters['alerts_per_hour'], (7.0, 'green'))
        # 2 repair/refusal events per hour: amber at the >=5 floor? No --
        # green is <5, so 2.0/h is green.
        self.assertEqual(counters['repair_refusal_per_hour'][0], 2.0)
        self.assertEqual(counters['repair_refusal_per_hour'][1], 'green')
        self.assertEqual(counters['triage_unsure_per_hour'], (1.0, 'green'))
        self.assertEqual(counters['grade_mismatch'], (1, 'amber'))

    def test_refusal_counts_into_repair_refusal_rate(self):
        # Pass 17 (lydia, task-48326 F3): the counter's recorded definition
        # includes task_completion_refused, but the code omitted it -- a
        # 09:15 refusal sat inside a window graded 0.0. Now counted.
        rows = [
            _row(NOW - 200, 'task_completion_refused',
                 {'taskId': 't9', 'reason': 'missing_saved_deliverable'}),
            _row(NOW - 150, 'task_completion_refused',
                 {'taskId': 't8', 'reason': 'missing_saved_deliverable'}),
        ]
        counters = {(k): (v, verdict)
                    for k, _l, v, verdict, _b in serve.readout_grade_counters(
                        NOW, CUTOFF, 7, rows)}
        self.assertEqual(counters['repair_refusal_per_hour'][0], 2.0)

    def test_red_bands_fire(self):
        rows = ([_row(NOW - i, 'grade_artifact_mismatch', {'taskId': f't{i}'})
                 for i in range(4)]
                + [_row(NOW - i, 'finding_triage_unsure', {'headline': 'h'})
                   for i in range(12)])
        counters = {(k): (v, verdict)
                    for k, _l, v, verdict, _b in serve.readout_grade_counters(
                        NOW, CUTOFF, 25, rows)}
        self.assertEqual(counters['grade_mismatch'], (4, 'RED'))
        self.assertEqual(counters['triage_unsure_per_hour'][1], 'RED')
        self.assertEqual(counters['alerts_per_hour'][1], 'RED')

    def test_auto_closed_dedup_by_title_and_task(self):
        # Three copies of the same stuck title re-closed back-to-back are
        # ONE signal (the probe's task-47231 finding); a different task is
        # a second.
        rows = [
            _row(NOW - 60, 'task_auto_closed',
                 {'taskId': 't9', 'title': 'layla/delivery-floor brief'}),
            _row(NOW - 50, 'task_auto_closed',
                 {'taskId': 't9', 'title': 'layla/delivery-floor brief'}),
            _row(NOW - 40, 'task_auto_closed',
                 {'taskId': 't9', 'title': 'layla/delivery-floor brief'}),
            _row(NOW - 30, 'task_auto_closed',
                 {'taskId': 't10', 'title': 'other brief'}),
        ]
        counters = {(k): (v, verdict)
                    for k, _l, v, verdict, _b in serve.readout_grade_counters(
                        NOW, CUTOFF, 0, rows)}
        self.assertEqual(counters['auto_closed_distinct_per_hour'],
                         (2.0, 'green'))

    def test_quiet_skips_do_not_count(self):
        rows = [
            _row(NOW - 60, 'scheduled_item_skipped',
                 {'id': 'sch-x', 'reason': 'quiet digest window'}),
            _row(NOW - 50, 'scheduled_item_skipped',
                 {'id': 'sch-x', 'reason': 'quiet digest window'}),
            _row(NOW - 40, 'scheduled_item_skipped',
                 {'id': 'sch-y', 'reason': 'no live holder'}),
        ]
        counters = {(k): (v, verdict)
                    for k, _l, v, verdict, _b in serve.readout_grade_counters(
                        NOW, CUTOFF, 0, rows)}
        # Only the non-quiet skip counts; one distinct reason keeps it green.
        self.assertEqual(counters['scheduled_skips_nonquiet'], (1, 'green'))

    def test_two_skip_reasons_trip_red(self):
        rows = [
            _row(NOW - 60, 'scheduled_item_skipped',
                 {'id': 'sch-y', 'reason': 'no live holder'}),
            _row(NOW - 50, 'scheduled_item_skipped',
                 {'id': 'sch-z', 'reason': 'breaker disabled'}),
        ]
        counters = {(k): (v, verdict)
                    for k, _l, v, verdict, _b in serve.readout_grade_counters(
                        NOW, CUTOFF, 0, rows)}
        self.assertEqual(counters['scheduled_skips_nonquiet'][1], 'RED')

    def test_zombie_census_is_gray(self):
        rows = [_row(NOW - 60, 'zombie_census',
                     {'parked': 3, 'stuckReview': 1, 'agedOpen': 0})]
        counters = {(k): (v, verdict)
                    for k, _l, v, verdict, _b in serve.readout_grade_counters(
                        NOW, CUTOFF, 0, rows)}
        self.assertEqual(counters['zombie_census'][0], '3/1/0')
        self.assertEqual(counters['zombie_census'][1], 'gray')


class SectionAndRollup(unittest.TestCase):
    def test_section_shape_and_rollup_rows(self):
        rows = [_row(NOW - 60, 'finding_triage_unsure', {'headline': 'h'})]
        lines, rollup = serve.readout_grade_section(
            NOW, CUTOFF, 5, rows)
        self.assertTrue(any(l.startswith('- alert volume /h') for l in lines))
        self.assertTrue(any('[green]' in l or '[amber]' in l or '[RED]' in l
                            for l in lines))
        self.assertEqual(len(rollup), 7)
        self.assertEqual(len(set(r[2] for r in rollup)), 7,
                         'one roll-up row per counter')
        self.assertEqual(rollup[0][3], 5.0)

    def test_rollup_header_written_once_then_appended(self):
        target = os.path.join(self._tmp, 'rollup.csv')
        with mock.patch.object(serve, '_safe_library_path',
                               return_value=target), \
                mock.patch.object(serve, 'log_action'):
            serve.append_readout_rollup(
                [('T1', 1.0, 'alerts_per_hour', 5.0, 'green')])
            serve.append_readout_rollup(
                [('T2', 1.0, 'alerts_per_hour', 7.0, 'green')])
        with open(target) as f:
            content = f.read()
        self.assertEqual(content.count('utc_ts,window_hours'), 1)
        self.assertIn('T1,1.0,alerts_per_hour,5.0,green', content)
        self.assertIn('T2,1.0,alerts_per_hour,7.0,green', content)

    def setUp(self):
        import tempfile
        self._tmp = tempfile.mkdtemp(prefix='readout-test-')

    def tearDown(self):
        import shutil
        shutil.rmtree(self._tmp, ignore_errors=True)


class DigestIntegration(unittest.TestCase):
    def _run_digest(self, rows):
        """The test_digest_fast_path harness: one digest write with the
        given internal-signal rows; returns the written text."""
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
        with mock.patch.object(serve, '_db', fake_db), \
                mock.patch.object(serve, '_safe_library_path',
                                  return_value='/tmp/digest-readout.md'), \
                mock.patch.object(serve, 'log_action'), \
                mock.patch.object(serve, '_pod_shop_lines', return_value=[]), \
                mock.patch.object(serve, '_participation_lines',
                                  return_value=[]), \
                mock.patch.object(serve, '_agent_rules_table',
                                  return_value=[]), \
                mock.patch.object(serve.os.path, 'dirname',
                                  return_value='/tmp'), \
                mock.patch('builtins.open', fake_open):
            serve.write_telegram_alert_digest(now=NOW)
        content = []
        for call in fake_open().write.call_args_list:
            content.append(call.args[0])
        return '\n'.join(content)

    def test_digest_carries_the_readout_section(self):
        rows = [_row(NOW - 60, 'finding_triage_unsure', {'headline': 'h'})]
        text = self._run_digest(rows)
        self.assertIn('## Readout grade (continuous counters)', text)
        self.assertIn('- alert volume /h: 0.0 [amber]', text)

    def test_readout_failure_never_breaks_the_digest(self):
        rows = [_row(NOW - 60, 'finding_triage_unsure', {'headline': 'h'})]
        with mock.patch.object(serve, 'readout_grade_section',
                               side_effect=RuntimeError('boom')):
            text = self._run_digest(rows)
        self.assertIn('## Internal tank signals', text)
        self.assertNotIn('Readout grade', text)
