"""Repo work pipeline (operator, 2026-12-30): the tank's whole work contract
-- issue -> branch -> PR -> two-agent approval -> merge only on green CI --
extended to operator-allowlisted GitHub repos. Core flow: open refuses
non-allowlisted repos, push moves building -> awaiting_validator, the
validator rung is governance-gated (directors/VPs, never the admin), the
admin rung is admin-only, and the merge sweep squashes on green, fails on
red, and times out stale waits."""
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

# validator-v has a direct report (a supervisor), chief-v is the admin,
# rando has no authority. Admin approval mode is ON so the two-rung chain
# is exercised exactly as production runs it.
_GOVERNANCE_STATE = {
    'governance': {'changeRequestAdminApproval': True},
    'agentRoster': [
        {'id': 'worker-1', 'director': 'validator-v'},
        {'id': 'validator-v'},
        {'id': 'chief-v', 'isAdmin': True},
        {'id': 'rando'},
    ],
}


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-repowork-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
        LIBRARY_DIR=os.path.join(_TMP, 'library'),
        PASSPORT_PATH=os.path.join(_TMP, 'library', '.passport.json'),
        GITHUB_TOKEN='gh-test-token',
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


class RepoWorkPipelineTests(unittest.TestCase):
    def setUp(self):
        self._allow = unittest.mock.patch.object(
            serve, '_repo_work_allowlist',
            return_value=['owner/repo-x'])
        self._allow.start()
        self._state = unittest.mock.patch.object(
            serve, '_repo_work_state', return_value=_GOVERNANCE_STATE)
        self._state.start()
        self._closes = []
        self._close = unittest.mock.patch.object(
            serve, '_repo_work_close_pr',
            lambda work_id, reason: self._closes.append((work_id, reason)))
        self._close.start()
        self.addCleanup(self._allow.stop)
        self.addCleanup(self._state.stop)
        self.addCleanup(self._close.stop)

    def test_open_refuses_a_repo_the_operator_never_named(self):
        ok, payload = serve.repo_work_open('owner/other-repo', by='player')
        self.assertFalse(ok)
        self.assertIn('not allowlisted', payload['error'])

    def test_open_refuses_a_branch_that_is_not_a_plain_ref(self):
        ok, payload = serve.repo_work_open(
            'owner/repo-x', branch='-oProxyCommand=evil', by='player')
        self.assertFalse(ok)
        self.assertIn('plain branch name', payload['error'])

    def test_open_records_the_resolved_pr_base(self):
        ok, payload = serve.repo_work_open(
            'owner/repo-x', issue_key='DEV-527', base_branch='dev',
            by='player')
        self.assertTrue(ok)
        self.assertEqual(payload['baseBranch'], 'dev')
        with serve._db() as conn:
            row = serve._repo_work_row(conn, payload['id'])
        self.assertEqual(row[18], 'dev')

    def test_open_refuses_a_base_that_is_not_a_plain_ref(self):
        ok, payload = serve.repo_work_open(
            'owner/repo-x', base_branch='dev --upload-pack=evil', by='player')
        self.assertFalse(ok)
        self.assertIn('plain branch name', payload['error'])

    def test_open_allowlisted_repo_defaults_the_tank_branch(self):
        ok, payload = serve.repo_work_open(
            'owner/repo-x', issue_key='DEV-527', by='player')
        self.assertTrue(ok)
        self.assertTrue(payload['branch'].startswith('tank/'))
        with serve._db() as conn:
            row = serve._repo_work_row(conn, payload['id'])
        self.assertEqual(row[4], 'building')

    def test_push_moves_the_work_into_the_validator_rung(self):
        _ok, opened = serve.repo_work_open('owner/repo-x', by='player')
        ok, pushed = serve.repo_work_record_push(
            opened['id'], 'https://github.com/owner/repo-x/pull/7', 7,
            'abc123', ['a.py'])
        self.assertTrue(ok)
        self.assertEqual(pushed['status'], 'awaiting_validator')
        with serve._db() as conn:
            row = serve._repo_work_row(conn, opened['id'])
        self.assertEqual(row[5], 'https://github.com/owner/repo-x/pull/7')
        self.assertEqual(row[6], 7)

    def test_push_refuses_an_unknown_work_id(self):
        ok, payload = serve.repo_work_record_push(
            'rwk-nope', 'https://github.com/x/pull/1', 1, 'abc')
        self.assertFalse(ok)
        self.assertEqual(payload['error'], 'unknown work id')

    def test_validator_rung_refuses_an_agent_without_authority(self):
        _ok, opened = serve.repo_work_open('owner/repo-x', by='player')
        serve.repo_work_record_push(
            opened['id'], 'https://github.com/owner/repo-x/pull/7', 7, 'abc')
        ok, payload = serve.repo_work_validate(
            opened['id'], 'rando', True, '')
        self.assertFalse(ok)
        self.assertIn('only a supervisor', payload['error'])

    def test_validator_rung_refuses_the_admin(self):
        # The two rungs stay independent: the admin may never also validate.
        _ok, opened = serve.repo_work_open('owner/repo-x', by='player')
        serve.repo_work_record_push(
            opened['id'], 'https://github.com/owner/repo-x/pull/7', 7, 'abc')
        ok, payload = serve.repo_work_validate(
            opened['id'], 'chief-v', True, '')
        self.assertFalse(ok)
        self.assertIn('approves separately', payload['error'])

    def test_validator_denial_closes_the_pr(self):
        _ok, opened = serve.repo_work_open('owner/repo-x', by='player')
        serve.repo_work_record_push(
            opened['id'], 'https://github.com/owner/repo-x/pull/7', 7, 'abc')
        ok, payload = serve.repo_work_validate(
            opened['id'], 'validator-v', False, 'wrong direction')
        self.assertTrue(ok)
        self.assertEqual(payload['status'], 'denied')
        self.assertEqual(self._closes, [(opened['id'], 'validator denied')])

    def test_validator_approval_advances_to_the_admin_rung(self):
        _ok, opened = serve.repo_work_open('owner/repo-x', by='player')
        serve.repo_work_record_push(
            opened['id'], 'https://github.com/owner/repo-x/pull/7', 7, 'abc')
        ok, payload = serve.repo_work_validate(
            opened['id'], 'validator-v', True, 'looks right')
        self.assertTrue(ok)
        self.assertEqual(payload['status'], 'awaiting_admin')
        with serve._db() as conn:
            row = serve._repo_work_row(conn, opened['id'])
        self.assertEqual(row[9], 'validator-v')
        self.assertEqual(row[10], 'approved')

    def test_admin_rung_refuses_a_non_admin(self):
        _ok, opened = serve.repo_work_open('owner/repo-x', by='player')
        serve.repo_work_record_push(
            opened['id'], 'https://github.com/owner/repo-x/pull/7', 7, 'abc')
        serve.repo_work_validate(opened['id'], 'validator-v', True, '')
        ok, payload = serve.repo_work_admin_approve(
            opened['id'], 'validator-v', True, '')
        self.assertFalse(ok)
        self.assertIn('only the chief of staff', payload['error'])

    def test_admin_denial_after_validator_approval_is_denied(self):
        _ok, opened = serve.repo_work_open('owner/repo-x', by='player')
        serve.repo_work_record_push(
            opened['id'], 'https://github.com/owner/repo-x/pull/7', 7, 'abc')
        serve.repo_work_validate(opened['id'], 'validator-v', True, '')
        ok, payload = serve.repo_work_admin_approve(
            opened['id'], 'chief-v', False, 'not yet')
        self.assertTrue(ok)
        self.assertEqual(payload['status'], 'denied')
        self.assertEqual(self._closes[-1], (opened['id'], 'admin denied'))

    def test_green_ci_after_both_rungs_squash_merges(self):
        _ok, opened = serve.repo_work_open('owner/repo-x', by='player')
        serve.repo_work_record_push(
            opened['id'], 'https://github.com/owner/repo-x/pull/7', 7, 'abc')
        serve.repo_work_validate(opened['id'], 'validator-v', True, '')
        serve.repo_work_admin_approve(opened['id'], 'chief-v', True, '')
        self.assertEqual(self._closes, [])
        checks = unittest.mock.patch.object(
            serve, '_repo_work_pr_checks', return_value=(True, None))
        github = unittest.mock.patch.object(
            serve, '_github_call', return_value=({'merged': True}, None))
        with checks, github:
            writes = serve.repo_work_merge_sweep_once()
        self.assertEqual(writes, 1)
        with serve._db() as conn:
            row = serve._repo_work_row(conn, opened['id'])
        self.assertEqual(row[4], 'merged')

    def test_red_ci_fails_the_work_and_closes_the_pr(self):
        _ok, opened = serve.repo_work_open('owner/repo-x', by='player')
        serve.repo_work_record_push(
            opened['id'], 'https://github.com/owner/repo-x/pull/7', 7, 'abc')
        serve.repo_work_validate(opened['id'], 'validator-v', True, '')
        serve.repo_work_admin_approve(opened['id'], 'chief-v', True, '')
        checks = unittest.mock.patch.object(
            serve, '_repo_work_pr_checks',
            return_value=(False, 'failing checks: unit'))
        with checks:
            serve.repo_work_merge_sweep_once()
        with serve._db() as conn:
            row = serve._repo_work_row(conn, opened['id'])
        self.assertEqual(row[4], 'failed')
        self.assertIn('CI red', row[17])
        self.assertEqual(self._closes[-1][0], opened['id'])

    def test_pending_ci_waits_and_times_out_past_the_budget(self):
        _ok, opened = serve.repo_work_open('owner/repo-x', by='player')
        serve.repo_work_record_push(
            opened['id'], 'https://github.com/owner/repo-x/pull/7', 7, 'abc')
        serve.repo_work_validate(opened['id'], 'validator-v', True, '')
        serve.repo_work_admin_approve(opened['id'], 'chief-v', True, '')
        # Young pending CI: waits, nothing happens.
        checks = unittest.mock.patch.object(
            serve, '_repo_work_pr_checks',
            return_value=(None, 'checks pending: build'))
        with checks:
            self.assertEqual(serve.repo_work_merge_sweep_once(), 0)
        with serve._db() as conn:
            row = serve._repo_work_row(conn, opened['id'])
        self.assertEqual(row[4], 'awaiting_ci')
        # Aged pending CI: the wait budget expires the order.
        with serve._db() as conn:
            conn.execute(
                'UPDATE repo_work SET updated_at = ? WHERE id = ?',
                (serve.time.time() - serve._REPO_WORK_MERGE_WAIT_S - 60,
                 opened['id']))
        with checks:
            serve.repo_work_merge_sweep_once()
        with serve._db() as conn:
            row = serve._repo_work_row(conn, opened['id'])
        self.assertEqual(row[4], 'failed')
        self.assertIn('CI wait timeout', row[17])

    def test_stale_approval_waits_time_out(self):
        _ok, opened = serve.repo_work_open('owner/repo-x', by='player')
        serve.repo_work_record_push(
            opened['id'], 'https://github.com/owner/repo-x/pull/7', 7, 'abc')
        with serve._db() as conn:
            conn.execute(
                'UPDATE repo_work SET updated_at = ? WHERE id = ?',
                (serve.time.time() - serve._REPO_WORK_MERGE_WAIT_S - 60,
                 opened['id']))
        serve.repo_work_merge_sweep_once()
        with serve._db() as conn:
            row = serve._repo_work_row(conn, opened['id'])
        self.assertEqual(row[4], 'failed')

    def test_fail_never_overwrites_a_terminal_status(self):
        _ok, opened = serve.repo_work_open('owner/repo-x', by='player')
        serve.repo_work_record_push(
            opened['id'], 'https://github.com/owner/repo-x/pull/7', 7, 'abc')
        serve.repo_work_validate(opened['id'], 'validator-v', False, 'no')
        serve._repo_work_fail(opened['id'], 'late sweep raced the denial')
        with serve._db() as conn:
            row = serve._repo_work_row(conn, opened['id'])
        self.assertEqual(row[4], 'denied')

    def _green_merge_setup(self, work_id):
        serve.repo_work_record_push(
            work_id, 'https://github.com/owner/repo-x/pull/7', 7, 'abc')
        serve.repo_work_validate(work_id, 'validator-v', True, '')
        serve.repo_work_admin_approve(work_id, 'chief-v', True, '')
        checks = unittest.mock.patch.object(
            serve, '_repo_work_pr_checks', return_value=(True, None))
        github = unittest.mock.patch.object(
            serve, '_github_call', return_value=({'merged': True}, None))
        return checks, github

    def test_post_merge_actions_run_after_a_merge(self):
        _ok, opened = serve.repo_work_open('owner/repo-x', by='player')
        checks, github = self._green_merge_setup(opened['id'])
        post = unittest.mock.patch.object(
            serve, '_repo_work_post_merge',
            side_effect=lambda repo, work_id: self._closes.append(
                ('post-merge', repo)))
        with checks, github, post:
            serve.repo_work_merge_sweep_once()
        self.assertIn(('post-merge', 'owner/repo-x'), self._closes)

    def test_no_post_merge_config_means_nothing_runs(self):
        actions = unittest.mock.patch.object(
            serve, '_repo_work_post_merge_actions', return_value={})
        actions.start()
        self.addCleanup(actions.stop)
        self.assertIsNone(
            serve._repo_work_post_merge('owner/repo-x', 'rwk-x'))

    def test_unknown_post_merge_action_is_skipped_not_guessed(self):
        actions = unittest.mock.patch.object(
            serve, '_repo_work_post_merge_actions',
            return_value={'owner/repo-x': ['deploy-to-mars']})
        actions.start()
        self.addCleanup(actions.stop)
        results = serve._repo_work_post_merge('owner/repo-x', 'rwk-x')
        self.assertEqual(results['deploy-to-mars'],
                         'unknown action (skipped)')

    def test_restart_tank_always_runs_last(self):
        order = []
        fake = {
            'restart-villages': lambda: order.append('villages') or 'ok',
            'restart-tank': lambda: order.append('tank') or 'ok',
        }
        registry = unittest.mock.patch.object(
            serve, '_REPO_WORK_POST_MERGE', fake)
        registry.start()
        self.addCleanup(registry.stop)
        actions = unittest.mock.patch.object(
            serve, '_repo_work_post_merge_actions',
            return_value={'owner/repo-x': ['restart-tank',
                                           'restart-villages']})
        actions.start()
        self.addCleanup(actions.stop)
        serve._repo_work_post_merge('owner/repo-x', 'rwk-x')
        self.assertEqual(order, ['villages', 'tank'])

    def test_restart_tank_schedules_the_exit_outside_the_test_sandbox(self):
        exits = []
        testmode = unittest.mock.patch.object(
            serve, '_state_io_test_mode', return_value=False)
        testmode.start()
        self.addCleanup(testmode.stop)
        exit_seam = unittest.mock.patch.object(
            serve, '_sim_watchdog_exit',
            side_effect=lambda code=70: exits.append(code))
        exit_seam.start()
        self.addCleanup(exit_seam.stop)
        serve._REPO_WORK_POST_MERGE_EXIT_DELAY_S = 0.0
        self.addCleanup(
            lambda: setattr(serve, '_REPO_WORK_POST_MERGE_EXIT_DELAY_S',
                            2.0))
        result = serve._repo_work_restart_tank()
        self.assertIn('exit scheduled', result)
        deadline = serve.time.time() + 5
        while not exits and serve.time.time() < deadline:
            serve.time.sleep(0.05)
        self.assertEqual(exits, [70])

    def test_restart_villages_restarts_running_containers_per_fleet_host(self):
        calls = []

        def fake_docker(argv, timeout):
            calls.append(argv)
            if 'ps' in argv:
                return unittest.mock.Mock(
                    returncode=0,
                    stdout=b'ai-village-b\nother-thing\n', stderr=b'')
            return unittest.mock.Mock(returncode=0, stdout=b'', stderr=b'')

        docker = unittest.mock.patch.object(
            serve, '_repo_work_docker', side_effect=fake_docker)
        docker.start()
        self.addCleanup(docker.stop)
        result = serve._repo_work_restart_villages()
        self.assertIn('restarted ai-village-b', result)
        self.assertNotIn('other-thing', result)
        self.assertTrue(any('restart' in ' '.join(a) for a in calls))

    def test_restart_villages_records_a_failed_host_and_moves_on(self):
        def fake_docker(argv, timeout):
            if 'ps' in argv:
                return unittest.mock.Mock(
                    returncode=1, stdout=b'', stderr=b'cannot connect')
            return unittest.mock.Mock(returncode=0, stdout=b'', stderr=b'')

        docker = unittest.mock.patch.object(
            serve, '_repo_work_docker', side_effect=fake_docker)
        docker.start()
        self.addCleanup(docker.stop)
        result = serve._repo_work_restart_villages()
        self.assertIn('unreachable', result)
        self.assertIn('cannot connect', result)

    def test_restart_tank_is_skipped_under_the_test_sandbox(self):
        result = serve._repo_work_restart_tank()
        self.assertEqual(result, 'skipped (test sandbox)')


if __name__ == '__main__':
    unittest.main()
