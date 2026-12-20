"""393_change_lane lane operations: PR comment/merge, review quorum retry,
CI wait, AWS-shape diff gate, anomaly signal, and the worker containment
boundary (393_change_lane.py)."""
import os
import shutil
import sys
import tempfile
import time
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-lane-ops-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'lane.db'),
        THINK_TANK_DIR=_TMP,
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


class _FakeTime(object):
    def __init__(self):
        self.t = 1000.0

    def time(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds

    def strftime(self, *a, **k):
        return time.strftime(*a, **k)


class PrCommentAndMerge(unittest.TestCase):
    def setUp(self):
        self.api = unittest.mock.MagicMock(return_value=(200, {}))
        patcher = unittest.mock.patch.object(serve, '_change_lane_api',
                                             self.api)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_comment_truncates_to_8000_chars(self):
        serve._change_lane_pr_comment(42, 'z' * 9000)
        self.api.assert_called_once_with(
            'POST', '/issues/42/comments', {'body': 'z' * 8000})

    def test_merge_success_posts_note_and_logs_merged(self):
        with unittest.mock.patch.object(
                serve, '_change_lane_pr_comment') as comment, \
            unittest.mock.patch.object(serve, 'log_action') as log:
            ok = serve._change_lane_merge(7, 'note' * 3000,
                                          {'title': 'T', 'taskId': 't9'})
        self.assertTrue(ok)
        # merge passes at most 4000 chars to the comment helper
        comment.assert_called_once_with(7, 'note' * 1000)
        self.assertEqual(log.call_args[0][1], 'change_lane_merged')

    def test_merge_failure_logs_failed_stage(self):
        self.api.return_value = (404, {'message': 'no such pull'})
        api_self = self.api
        with unittest.mock.patch.object(serve, 'log_action') as log:
            ok = serve._change_lane_merge(7, 'n', {'title': 'T',
                                                   'taskId': 't9'})
        self.assertFalse(ok)
        self.assertEqual(
            (api_self.call_args.args[0], api_self.call_args.args[1]),
            ('PUT', '/pulls/7/merge'))
        self.assertEqual(log.call_args[0][1], 'change_lane_failed')
        self.assertEqual(log.call_args[0][2]['stage'], 'merge')


class ReviewRetry(unittest.TestCase):
    def setUp(self):
        self.p = unittest.mock.patch.multiple(
            serve, _CHANGE_LANE_REVIEW_ATTEMPTS=3,
            _CHANGE_LANE_RETRY_BACKOFF_S=0)
        self.p.start()
        self.addCleanup(self.p.stop)
        self.logs = []

    def _capture(self):
        cap = unittest.mock.MagicMock(
            side_effect=lambda *a, **k: self.logs.append(a))
        patcher = unittest.mock.patch.object(serve, 'log_action', cap)
        patcher.start()
        self.addCleanup(patcher.stop)
        return cap

    def test_valid_verdict_returns_immediately(self):
        quorum = unittest.mock.patch.object(
            serve, '_jev_quorum_choice_sync',
            return_value=('approve', 0.9, 0.01))
        quorum.start()
        self.addCleanup(quorum.stop)
        self._capture()
        out = serve._change_lane_review_with_retry(
            {'taskId': 't1'}, 'do it', ['c'])
        self.assertEqual(out, ('approve', 0.9, True))
        self.assertEqual(self.logs, [])

    def test_none_and_unsure_are_valid_outcomes(self):
        for verdict in (None, 'unsure'):
            quorum = unittest.mock.patch.object(
                serve, '_jev_quorum_choice_sync',
                return_value=(verdict, 0.0, 0.0))
            quorum.start()
            try:
                out = serve._change_lane_review_with_retry(
                    {'taskId': 't1'}, 'i', ['c'])
            finally:
                quorum.stop()
            self.assertEqual(out, (verdict, 0.0, True))

    def test_exception_retries_then_succeeds(self):
        calls = [Exception('pool down'), ('deny', 0.8, 0.02)]
        quorum = unittest.mock.patch.object(
            serve, '_jev_quorum_choice_sync',
            side_effect=lambda *a, **k: calls.pop(0))
        quorum.start()
        self.addCleanup(quorum.stop)
        self._capture()
        out = serve._change_lane_review_with_retry(
            {'taskId': 't1'}, 'i', ['c'])
        self.assertEqual(out, ('deny', 0.8, True))
        self.assertEqual(self.logs[0][1], 'change_lane_review_retry')

    def test_malformed_exhausts_and_falls_through(self):
        quorum = unittest.mock.patch.object(
            serve, '_jev_quorum_choice_sync',
            return_value=('maybe??', 0.0, 0.0))
        quorum.start()
        self.addCleanup(quorum.stop)
        self._capture()
        out = serve._change_lane_review_with_retry(
            {'taskId': 't1'}, 'i', ['c'])
        self.assertEqual(out, (None, None, False))
        self.assertEqual(len(self.logs), 3)


class WaitCi(unittest.TestCase):
    def setUp(self):
        self.ft = _FakeTime()
        self.p = unittest.mock.patch.multiple(
            serve, time=self.ft, _CHANGE_LANE_CI_TIMEOUT_S=1800)
        self.p.start()
        self.addCleanup(self.p.stop)

    def test_all_completed_success_is_green(self):
        api = unittest.mock.patch.object(
            serve, '_change_lane_api',
            return_value=(200, {'workflow_runs': [
                {'status': 'completed', 'conclusion': 'success'}]}))
        api.start()
        self.addCleanup(api.stop)
        self.assertEqual(serve._change_lane_wait_ci('sha1'), 'green')

    def test_any_failed_conclusion_is_red(self):
        api = unittest.mock.patch.object(
            serve, '_change_lane_api',
            return_value=(200, {'workflow_runs': [
                {'status': 'completed', 'conclusion': 'success'},
                {'status': 'completed', 'conclusion': 'failure'}]}))
        api.start()
        self.addCleanup(api.stop)
        self.assertEqual(serve._change_lane_wait_ci('sha1'), 'red')

    def test_pending_run_polls_until_completed(self):
        poll = unittest.mock.MagicMock(side_effect=[
            (200, {'workflow_runs': [{'status': 'in_progress'}]}),
            (200, {'workflow_runs': [{'status': 'completed',
                                      'conclusion': 'success'}]}),
        ])
        patcher = unittest.mock.patch.object(serve, '_change_lane_api', poll)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.assertEqual(serve._change_lane_wait_ci('sha1'), 'green')
        self.assertEqual(poll.call_count, 2)

    def test_registration_lag_still_times_out(self):
        # every poll returns pending; the fake clock advances 30s per sleep
        # so the deadline (1800s) is reached after ~60 polls
        api = unittest.mock.patch.object(
            serve, '_change_lane_api',
            return_value=(200, {'workflow_runs': [
                {'status': 'in_progress', 'conclusion': None}]}))
        api.start()
        self.addCleanup(api.stop)
        self.assertEqual(serve._change_lane_wait_ci('sha1'), 'timeout')
        self.assertGreater(self.ft.t, 1800)

    def test_no_runs_after_5min_reports_none(self):
        api = unittest.mock.patch.object(
            serve, '_change_lane_api', return_value=(200, {}))
        api.start()
        self.addCleanup(api.stop)
        self.assertEqual(serve._change_lane_wait_ci('sha1'), 'none')


class AwsShapeGate(unittest.TestCase):
    def setUp(self):
        self.sandbox = tempfile.mkdtemp(prefix='tt-aws-shape-')
        self.addCleanup(shutil.rmtree, self.sandbox, ignore_errors=True)

    def test_boto3_mention_is_aws_shaped(self):
        with open(os.path.join(self.sandbox, 'm.py'), 'w') as fh:
            fh.write('import boto3\ns3 = botocore.client\n')
        self.assertTrue(serve._change_lane_diff_is_awsshaped(
            ['m.py'], self.sandbox))

    def test_plain_files_are_not_shaped(self):
        with open(os.path.join(self.sandbox, 'plain.py'), 'w') as fh:
            fh.write('print("hello s3bucket")\n')
        self.assertFalse(serve._change_lane_diff_is_awsshaped(
            ['plain.py'], self.sandbox))

    def test_missing_file_is_ignored(self):
        self.assertFalse(serve._change_lane_diff_is_awsshaped(
            ['ghost.py'], self.sandbox))
        self.assertFalse(serve._change_lane_diff_is_awsshaped(
            [], self.sandbox))


class AnomalyCheck(unittest.TestCase):
    def setUp(self):
        serve._CHANGE_LANE_ANOM_LAST = 0.0
        self.addCleanup(setattr, serve, '_CHANGE_LANE_ANOM_LAST', 0.0)
        with serve._db() as conn:
            conn.execute('DELETE FROM action_log')
        self.log = unittest.mock.MagicMock()
        patcher = unittest.mock.patch.object(serve, 'log_action', self.log)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _seed(self, action, n):
        with serve._db() as conn:
            for _ in range(n):
                conn.execute(_ACTION_LOG_INSERT_KEYS, (
                    'system', action, '{}', True, time.time(), None))

    def test_recent_last_run_short_circuits(self):
        serve._CHANGE_LANE_ANOM_LAST = time.time()
        serve._change_lane_anomaly_check()
        self.log.assert_not_called()

    def test_no_crossed_family_logs_nothing(self):
        serve._change_lane_anomaly_check(force=True)
        self.log.assert_not_called()

    def test_crossed_family_emits_one_anomaly_row(self):
        self._seed('change_lane_failed', 2)
        serve._change_lane_anomaly_check(force=True)
        self.log.assert_called_once()
        self.assertEqual(self.log.call_args[0][0], 'system')
        self.assertEqual(self.log.call_args[0][1], 'change_lane_anomaly')

    def test_recent_anomaly_row_suppresses_duplicate(self):
        self._seed('change_lane_failed', 2)
        with serve._db() as conn:
            conn.execute(_ACTION_LOG_INSERT_KEYS, (
                'system', 'change_lane_anomaly', '{}', True,
                time.time(), None))
        serve._change_lane_anomaly_check(force=True)
        self.log.assert_not_called()


class WorkerContainment(unittest.TestCase):
    def test_inner_exception_becomes_a_failed_log_row(self):
        boom = unittest.mock.patch.object(
            serve, '_change_lane_process_inner',
            side_effect=ValueError('teardown boom'))
        boom.start()
        self.addCleanup(boom.stop)
        log = unittest.mock.MagicMock()
        patcher = unittest.mock.patch.object(serve, 'log_action', log)
        patcher.start()
        self.addCleanup(patcher.stop)
        out = serve._change_lane_process({'taskId': 't1', 'title': 'x'})
        self.assertIsNone(out)
        self.assertEqual(log.call_args[0][1], 'change_lane_failed')
        self.assertEqual(log.call_args[0][2]['stage'], 'worker')

    def test_none_job_never_raises(self):
        boom = unittest.mock.patch.object(
            serve, '_change_lane_process_inner',
            side_effect=RuntimeError('x'))
        boom.start()
        self.addCleanup(boom.stop)
        self.assertIsNone(serve._change_lane_process(None))


_ACTION_LOG_INSERT_KEYS = (
    'INSERT INTO action_log (agent_id, action, details, authorized, ts,'
    ' trace_id) VALUES (?,?,?,?,?,?)')

if __name__ == '__main__':
    unittest.main()
