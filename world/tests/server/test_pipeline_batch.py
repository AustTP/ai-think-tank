"""The single-container pipeline batch (2026-12-17): eleven days of
action_log showed every quality-pipeline verify paying one sandbox boot and
one Jev classification PER STEP (six of each for the standard six steps,
~370 verifies). The batch classifies the whole deterministic step set ONCE
and runs all steps in ONE container. These tests pin the driver itself
(real subprocesses, stop-at-first-failure, per-step capture) and the batch
function's classify-once shape."""
import json
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve  # noqa: E402


class BatchDriver(unittest.TestCase):
    """Run serve._PIPELINE_BATCH_DRIVER as a real process with safe commands."""

    def _run(self, steps, step_timeout=10):
        with tempfile.TemporaryDirectory(prefix='tt-batch-driver-') as d:
            spec = os.path.join(d, 'steps.json')
            with open(spec, 'w') as f:
                json.dump({'steps': steps, 'stepTimeoutS': step_timeout,
                           'capBytes': 20000}, f)
            import subprocess
            r = subprocess.run([sys.executable, '-c', serve._PIPELINE_BATCH_DRIVER, spec],
                               capture_output=True, text=True, timeout=30)
        return json.loads(r.stdout)

    def test_all_steps_run_and_report(self):
        out = self._run([
            {'name': 'one', 'command': 'echo hello'},
            {'name': 'two', 'command': 'echo world >&2; exit 0'},
        ])
        self.assertIsNone(out['failedStep'])
        self.assertEqual(2, len(out['steps']))
        self.assertEqual(0, out['steps'][0]['exitCode'])
        self.assertEqual('hello\n', out['steps'][0]['stdout'])
        self.assertEqual('world\n', out['steps'][1]['stderr'])

    def test_stops_at_first_failure(self):
        out = self._run([
            {'name': 'one', 'command': 'echo hi'},
            {'name': 'two', 'command': 'exit 3'},
            {'name': 'three', 'command': 'echo never'},
        ])
        self.assertEqual('two', out['failedStep'])
        self.assertEqual(3, out['steps'][1]['exitCode'])
        names = [s['name'] for s in out['steps']]
        self.assertNotIn('three', names)

    def test_timeout_marks_step_and_stops(self):
        out = self._run([
            {'name': 'slow', 'command': 'sleep 5'},
            {'name': 'never', 'command': 'echo no'},
        ], step_timeout=1)
        self.assertEqual('slow', out['failedStep'])
        self.assertTrue(out['steps'][0]['timedOut'])
        self.assertIsNone(out['steps'][0]['exitCode'])


class BatchFunction(unittest.TestCase):
    """_pipeline_steps_batch: one classification for the whole set, one
    docker run, per-step result shapes identical to the old per-step loop."""

    def _run(self, steps, classify=(True, 'allow', None), docker=None,
             override=None, docker_unavailable=False, per_step=None,
             has_py=True):
        import asyncio
        results = []
        classify_mock = unittest.mock.AsyncMock(return_value=classify)
        patches = [
            unittest.mock.patch.object(serve, '_classify_command', new=classify_mock),
            unittest.mock.patch.object(serve, '_snapshot_sandbox',
                                       new=unittest.mock.AsyncMock()),
            unittest.mock.patch.object(serve, 'log_action'),
        ]
        if docker is not None:
            patches.append(unittest.mock.patch.object(serve, '_run_docker_sandbox', new=docker))
        if override is not None:
            patches.append(unittest.mock.patch.object(
                serve, '_supervisor_override_decision',
                new=unittest.mock.AsyncMock(return_value=override)))
        if docker_unavailable:
            patches.append(unittest.mock.patch.object(serve, '_docker_unavailable',
                                                      return_value=True))
        if per_step is not None:
            patches.append(unittest.mock.patch.object(serve, '_run_in_sandbox_sync',
                                                      return_value=per_step))
        for p in patches:
            p.start()
        try:
            failed, failed_step = asyncio.run(serve._pipeline_steps_batch(
                'ruth', '/tmp/sbx', steps, has_py, results, None, True))
        finally:
            for p in patches:
                p.stop()
        return failed, results, classify_mock

    def test_one_classification_whole_set(self):
        steps = [{'name': 'a', 'command': 'cmd-a'}, {'name': 'b', 'command': 'cmd-b'}]
        proc = unittest.mock.Mock(returncode=0, stdout=json.dumps({
            'steps': [{'name': 'a', 'exitCode': 0, 'stdout': '', 'stderr': '', 'timedOut': False},
                      {'name': 'b', 'exitCode': 0, 'stdout': '', 'stderr': '', 'timedOut': False}],
            'failedStep': None}), stderr='')
        docker = unittest.mock.Mock(return_value=proc)
        failed, results, classify_mock = self._run(steps, docker=docker)
        self.assertIsNone(failed)
        self.assertEqual(1, classify_mock.call_count)
        self.assertIn('cmd-a', classify_mock.call_args[0][0])
        self.assertEqual(['a', 'b'], [r['name'] for r in results])

    def test_classified_block_fails_without_docker(self):
        steps = [{'name': 'a', 'command': 'cmd-a'}, {'name': 'b', 'command': 'cmd-b'}]
        docker = unittest.mock.Mock()
        failed, results, classify_mock = self._run(
            steps, classify=(False, 'no', 'policy'), docker=docker)
        self.assertEqual('a', failed)
        self.assertFalse(results[0]['allowed'])
        # Only the denial result -- never reached the container.
        self.assertEqual(1, len(results))
        docker.assert_not_called()

    def test_supervisor_override_lets_the_batch_run(self):
        steps = [{'name': 'a', 'command': 'cmd-a'}]
        proc = unittest.mock.Mock(returncode=0, stdout=json.dumps({
            'steps': [{'name': 'a', 'exitCode': 0, 'stdout': '', 'stderr': '', 'timedOut': False}],
            'failedStep': None}), stderr='')
        docker = unittest.mock.Mock(return_value=proc)
        failed, results, _ = self._run(
            steps, classify=(False, 'no', 'unsure'), docker=docker,
            override=(True, 'ok'))
        self.assertIsNone(failed)
        self.assertEqual(1, len(results))

    def test_py_skips_get_synthetic_green(self):
        # flake8 is NOT in the server-side skip list (it passes green on an
        # empty tree); mypy/pytest-cov are, so a mypy+pytest-cov set leaves
        # nothing runnable and no container is ever started.
        steps = [{'name': 'mypy', 'command': 'python -m mypy'},
                 {'name': 'pytest-cov', 'command': 'python -m pytest --cov'}]
        docker = unittest.mock.Mock()
        failed, results, _ = self._run(steps, docker=docker, has_py=False)
        self.assertIsNone(failed)
        self.assertEqual(2, len(results))
        self.assertEqual(0, results[0]['exitCode'])
        docker.assert_not_called()

    def test_docker_unavailable_falls_back_per_step(self):
        steps = [{'name': 'a', 'command': 'cmd-a'}]
        fallback = {'exitCode': 0, 'stdout': 'colab', 'stderr': '', 'timedOut': False}
        proc = unittest.mock.Mock(returncode=125, stdout='', stderr='docker daemon down')
        failed, results, _ = self._run(steps, docker=unittest.mock.Mock(return_value=proc),
                                       docker_unavailable=True, per_step=fallback)
        self.assertIsNone(failed)
        self.assertEqual('colab', results[0]['stdout'])


if __name__ == '__main__':
    unittest.main()
