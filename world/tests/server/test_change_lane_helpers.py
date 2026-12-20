"""Change-lane helper tests (serve_parts/393_change_lane.py): the tier
classifiers, token scrubbing, the git/REST transport shims, the enqueue
gate, and the send-back routing. The process loop itself stays mocked."""
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-lane-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
        SANDBOXES_DIR=_TMP,
        _CHANGE_LANE_REPO='AustTP/ai-think-tank',
        _CHANGE_LANE_TOKEN='gh-secret-token-123',
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


class Tiering(unittest.TestCase):
    def test_machinery_paths_are_operator_tier(self):
        self.assertTrue(serve._change_lane_is_machinery(
            ['world/server/serve_parts/00_header.py']))
        self.assertTrue(serve._change_lane_is_machinery(
            ['./world/core/db_backend.py']))
        self.assertTrue(serve._change_lane_is_machinery(
            ['.github/workflows/ci.yml']))
        self.assertTrue(serve._change_lane_is_machinery(['Dockerfile']))
        self.assertTrue(serve._change_lane_is_machinery(['deploy.env']))
        self.assertFalse(serve._change_lane_is_machinery(
            ['README.md', 'world/tests/core/x.py']))
        self.assertFalse(serve._change_lane_is_machinery(None))

    def test_docs_tier_requires_everything_docs_or_tests(self):
        self.assertEqual(serve.change_lane_classify(
            ['README.md', 'world/tests/core/x.py', 'docs/y.md']), 'docs')
        self.assertEqual(serve.change_lane_classify(
            ['README.md', 'world/core/serve.py']), 'code')
        # no paths -> code tier (review, not auto-merge)
        self.assertEqual(serve.change_lane_classify([]), 'code')


class Scrub(unittest.TestCase):
    def test_token_and_basic_auth_are_masked(self):
        out = serve._change_lane_scrub(
            'https://x-access-token:gh-secret-token-123@github.com/AustTP/x.git')
        self.assertNotIn('gh-secret-token-123', out)
        self.assertIn('x-access-token:***@', out)
        out = serve._change_lane_scrub(
            'fatal: not found (used token gh-secret-token-123)')
        self.assertNotIn('gh-secret-token-123', out)

    def test_none_text_is_safe(self):
        self.assertEqual(serve._change_lane_scrub(None), '')


class GitRun(unittest.TestCase):
    def test_failure_joins_stderr_to_the_tail(self):
        proc = unittest.mock.MagicMock()
        proc.returncode = 1
        proc.stdout = b'line one'
        proc.stderr = b'fatal: bad object HEAD'
        with unittest.mock.patch.object(serve.subprocess, 'run',
                                        return_value=proc) as run:
            rc, out = serve._change_lane_run(['git', 'cat-file', 'HEAD'])
        self.assertEqual(rc, 1)
        self.assertIn('line one', out)
        self.assertIn('fatal: bad object HEAD', out)
        self.assertEqual(run.call_args[1]['env']['GIT_TERMINAL_PROMPT'],
                         '0')

    def test_success_keeps_stdout_only_and_scrubs(self):
        proc = unittest.mock.MagicMock()
        proc.returncode = 0
        proc.stdout = (b'url = https://x-access-token:gh-secret-token-123'
                       b'@github.com/x.git')
        proc.stderr = b'ignored noise on success'
        with unittest.mock.patch.object(serve.subprocess, 'run',
                                        return_value=proc):
            rc, out = serve._change_lane_run(['git', 'remote', '-v'])
        self.assertEqual(rc, 0)
        self.assertNotIn('gh-secret-token-123', out)
        self.assertNotIn('ignored noise', out)

    def test_exception_never_raises(self):
        with unittest.mock.patch.object(serve.subprocess, 'run',
                                        side_effect=OSError('no git')):
            rc, out = serve._change_lane_run(['git', 'status'])
        self.assertEqual(rc, 1)
        self.assertIn('git failed: no git', out)


class ApiTransport(unittest.TestCase):
    def test_happy_returns_status_and_json(self):
        class Resp:
            status = 200

            def read(self):
                return b'{"merged": true}'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        with unittest.mock.patch.object(
                serve.urllib.request, 'urlopen',
                return_value=Resp()) as url:
            status, data = serve._change_lane_api(
                'PUT', '/pulls/9/merge', {'merge_method': 'squash'})
        self.assertEqual(status, 200)
        self.assertEqual(data, {'merged': True})
        req = url.call_args[0][0]
        self.assertEqual(req.get_header('Authorization'),
                         'token gh-secret-token-123')
        self.assertIn('/pulls/9/merge', req.full_url)

    def test_http_error_returns_status_and_payload(self):
        err = unittest.mock.MagicMock()
        err.code = 404
        err.read.return_value = b'{"message": "no pr"}'
        with unittest.mock.patch.object(
                serve.urllib.request, 'urlopen',
                side_effect=serve.urllib.error.HTTPError(
                    'u', 404, 'no', {}, err)):
            status, data = serve._change_lane_api('GET', '/pulls/9')
        self.assertEqual(status, 404)
        self.assertEqual(data, {'message': 'no pr'})

    def test_transport_failure_is_zero_none(self):
        with unittest.mock.patch.object(
                serve.urllib.request, 'urlopen',
                side_effect=OSError('refused')) as url:
            status, data = serve._change_lane_api('GET', '/pulls/1')
        # the request still carried the tank identity headers
        req = url.call_args[0][0]
        self.assertIn('api.github.com/repos/AustTP/ai-think-tank/pulls/1',
                      req.full_url)
        self.assertEqual((status, data), (0, None))

    def test_unconfigured_returns_zero_none(self):
        with unittest.mock.patch.object(serve, '_CHANGE_LANE_TOKEN', ''), \
                unittest.mock.patch.object(serve, '_CHANGE_LANE_REPO', ''):
            self.assertEqual(serve._change_lane_api('GET', '/x'),
                             (0, None))


class EnqueueGate(unittest.TestCase):
    def setUp(self):
        with serve._db() as conn:
            conn.execute('DELETE FROM action_log')

    def tearDown(self):
        with serve._db() as conn:
            conn.execute('DELETE FROM action_log')

    def test_enabled_task_with_code_enqueues(self):
        job = serve._change_lane_on_task_completed(
            {'id': 'task-1', 'title': 'Add a widget', 'codePublished': True},
            'theo')
        self.assertEqual(job['taskId'], 'task-1')
        self.assertEqual(job['agent'], 'theo')

    def test_no_code_or_non_code_deliverable_skips(self):
        self.assertIsNone(serve._change_lane_on_task_completed(
            {'id': 't2', 'title': 'x', 'codePublished': False}, 'theo'))
        self.assertIsNone(serve._change_lane_on_task_completed(
            {'id': 't3', 'title': 'x', 'codePublished': True,
             'deliverable': 'writing'}, 'theo'))
        # deliverable is normalized (strip().lower()): 'CODE' counts
        self.assertIsNotNone(serve._change_lane_on_task_completed(
            {'id': 't4', 'title': 'x', 'codePublished': True,
             'deliverable': 'CODE'}, 'theo'))

    def test_disabled_lane_returns_none(self):
        with unittest.mock.patch.object(serve, '_CHANGE_LANE_ENABLED',
                                        False):
            self.assertIsNone(serve._change_lane_on_task_completed(
                {'id': 't5', 'codePublished': True}, 'theo'))


class SandboxFor(unittest.TestCase):
    def test_prefers_declared_sandbox_then_id_walk(self):
        with tempfile.TemporaryDirectory() as tmp:
            story = os.path.join(tmp, 'story-task-1234567')
            os.makedirs(story)
            with unittest.mock.patch.object(serve, 'SANDBOXES_DIR', tmp), \
                    unittest.mock.patch.object(
                        serve, '_change_lane_run',
                        return_value=(0, '')) as probe:
                # declared sandboxId wins
                self.assertEqual(
                    serve._change_lane_sandbox_for(
                        {'sandboxId': 'story-task-1234567'}), story)
                # the task's own digits are probed FIRST (fix-0000001
                # -> story-task-0000001 exists here), so pin that order
                self.assertEqual(
                    serve._change_lane_sandbox_for(
                        {'id': 'fix-0000001'}),
                    os.path.join(tmp, 'story-task-0000001'))
                # reviewOf digits are only consulted when every candidate
                # from the id's digits fails the git probe (stub refuses
                # the 9999999 walk)
                def picky(args, timeout=None, cwd=None, env_extra=None):
                    return (1, '') if '9999999' in (cwd or '') else (0, '')
                probe.side_effect = picky
                self.assertEqual(
                    serve._change_lane_sandbox_for(
                        {'id': 'fix-9999999',
                         'reviewOf': 'story-task-1234567'}),
                    story)
                probed = [c.kwargs.get('cwd') or (c.args[2] if
                          len(c.args) > 2 else '') for c in
                          probe.call_args_list]
                self.assertIn(os.path.join(tmp, 'story-task-1234567'),
                              probed)


class SendBack(unittest.TestCase):
    def test_routes_through_queue_work_with_fix_card(self):
        queued = []
        import sim as _simkit
        # a falsy state short-circuits the send-back silently
        state = {'tasks': {}}
        with unittest.mock.patch.object(_simkit, 'queue_work',
                                        side_effect=lambda s, jobs:
                                        queued.extend(jobs)), \
                unittest.mock.patch.object(serve, 'get_state_from_db',
                                           return_value=state), \
                unittest.mock.patch.object(serve, 'save_state_to_db'):
            serve._change_lane_send_back(
                {'taskId': 'task-99', 'title': 'Add widget',
                 'agent': 'theo', 'room': 'dev-1'}, 'CI red on test_x')
        self.assertEqual(len(queued), 1)
        card = queued[0]
        self.assertEqual(card['title'], 'Fix: Add widget')
        self.assertEqual(card['reviewOf'], 'task-99')
        self.assertEqual(card['assignedTo'], 'theo')
        self.assertEqual(card['priority'], 2)
        self.assertIn('CI red on test_x', card['instructions'])

    def test_unknown_author_or_no_state_is_silent(self):
        import sim as _simkit
        with unittest.mock.patch.object(_simkit, 'queue_work') as qw, \
                unittest.mock.patch.object(serve, 'get_state_from_db',
                                           return_value={}):
            serve._change_lane_send_back(
                {'taskId': 'task-1', 'agent': 'unknown'}, 'r')
            serve._change_lane_send_back(
                {'taskId': 'task-1', 'agent': 'theo'}, 'r')
            qw.assert_not_called()

    def test_exception_logs_but_does_not_raise(self):
        import sim as _simkit
        with unittest.mock.patch.object(_simkit, 'queue_work',
                                        side_effect=RuntimeError('boom')):
            serve._change_lane_send_back(
                {'taskId': 'task-1', 'agent': 'theo'}, 'r')


if __name__ == '__main__':
    unittest.main()
