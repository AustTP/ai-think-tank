"""Coverage-gap tests for 020_backup sandbox hygiene, disk guards, wiki/
decision-archive helpers and the pg DSN resolution."""

import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import shutil
import sqlite3
import tempfile
import time
import types
import unittest
from unittest import mock

import serve


class _TempMixin:
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='cov-020-hygiene-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.patcher = mock.patch.multiple(
            serve,
            DB_PATH=os.path.join(self.tmp, 'db.sqlite'),
            THINK_TANK_DIR=self.tmp,
            AGENTS_DIR=os.path.join(self.tmp, 'agents'),
            LIBRARY_DIR=os.path.join(self.tmp, 'library'),
            DB_BACKUP_DIR=os.path.join(self.tmp, 'backups'),
        )
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        serve.init_db()

    def touch_old(self, path, age_s):
        os.makedirs(path, exist_ok=True)
        old = time.time() - age_s
        os.utime(path, (old, old))

    def make_sandbox(self, name, age_s=serve._SANDBOX_GRACE_S + 60,
                     with_git=False):
        path = os.path.join(self.tmp, 'sandboxes', name)
        self.touch_old(path, age_s)
        if with_git:
            os.makedirs(os.path.join(path, '.git'), exist_ok=True)
        return path


class SandboxTaskStatusTest(_TempMixin, unittest.TestCase):
    def test_falsy_workspace_is_absent(self):
        self.assertEqual(serve._sandbox_task_status(''), 'absent')
        self.assertEqual(serve._sandbox_task_status(None), 'absent')

    def test_live_task_is_none(self):
        with mock.patch.object(serve, 'get_state_from_db',
                               return_value={'tasks': {'story-abc': {}}}):
            self.assertIsNone(serve._sandbox_task_status('story-abc'))

    def test_state_read_failure_is_none(self):
        with mock.patch.object(serve, 'get_state_from_db',
                               side_effect=RuntimeError('boom')):
            self.assertIsNone(serve._sandbox_task_status('story-abc'))

    def test_terminal_task_in_archive(self):
        with serve._db() as conn:
            conn.execute(
                'INSERT INTO task_archive (id, blob, updated_at) '
                'VALUES (?, ?, ?)', ('task-old', '{}', time.time()))
        self.assertEqual(serve._sandbox_task_status('task-old'), 'terminal')

    def test_absent_task(self):
        self.assertEqual(serve._sandbox_task_status('task-ghost'), 'absent')


class PruneSandboxesTest(_TempMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        serve._SANDBOX_LIVE_IDS.clear()

    def test_missing_sandboxes_dir_is_a_noop(self):
        serve._prune_sandboxes()  # no dir: OSError path, returns quietly

    def test_plain_files_are_skipped(self):
        sandboxes = os.path.join(self.tmp, 'sandboxes')
        os.makedirs(sandboxes)
        with open(os.path.join(sandboxes, 'stray.txt'), 'w') as fh:
            fh.write('x')
        serve._prune_sandboxes()
        self.assertTrue(os.path.exists(os.path.join(sandboxes, 'stray.txt')))

    def test_keep_list_prefixes_survive(self):
        for name in ('workroom-shared', 'hf-model', 'direct-run',
                     'headful-x', 'fb-shot', 'project-alpha', 'vpn-tunnel'):
            self.make_sandbox(name)
        serve._prune_sandboxes()
        for name in ('workroom-shared', 'hf-model', 'direct-run',
                     'headful-x', 'fb-shot', 'project-alpha', 'vpn-tunnel'):
            self.assertTrue(os.path.exists(
                os.path.join(self.tmp, 'sandboxes', name)), name)

    def test_stale_unvouched_stage_reaped_and_live_kept(self):
        stale = self.make_sandbox('stage-stale')
        live = self.make_sandbox('stage-live', with_git=True)
        serve._SANDBOX_LIVE_IDS.add('stage-live')
        serve._prune_sandboxes()
        self.assertFalse(os.path.exists(stale))
        self.assertTrue(os.path.exists(live))
        self.assertTrue(os.path.exists(os.path.join(live, '.git')))

    def test_live_stage_gc_capped_per_run(self):
        with mock.patch.object(serve, '_SANDBOX_GC_PER_RUN', 1):
            live1 = self.make_sandbox('stage-live1', with_git=True)
            live2 = self.make_sandbox('stage-live2', with_git=True)
            serve._SANDBOX_LIVE_IDS.update(('stage-live1', 'stage-live2'))
            with mock.patch('subprocess.run') as run:
                serve._prune_sandboxes()
        gc_calls = [c for c in run.call_args_list
                    if c.args and c.args[0][:2] == ['git', 'gc']]
        self.assertEqual(len(gc_calls), 1)
        self.assertTrue(os.path.exists(live1) and os.path.exists(live2))

    def test_stage_overflow_evicts_oldest_even_when_live(self):
        with mock.patch.object(serve, '_SANDBOX_MAX_DIRS', 2):
            keep = self.make_sandbox('stage-keep', age_s=10)
            old = self.make_sandbox('stage-old', age_s=serve._SANDBOX_GRACE_S + 600)
            older = self.make_sandbox('stage-older',
                                      age_s=serve._SANDBOX_GRACE_S + 1200)
            serve._SANDBOX_LIVE_IDS.update(
                ('stage-keep', 'stage-old', 'stage-older'))
            serve._prune_sandboxes()
        self.assertTrue(os.path.exists(keep))
        self.assertFalse(os.path.exists(older))
        self.assertTrue(os.path.exists(old))

    def test_story_workspace_reaped_when_task_absent(self):
        path = self.make_sandbox('story-404')
        serve._prune_sandboxes()
        self.assertFalse(os.path.exists(path))

    def test_story_workspace_kept_while_task_live_or_unreadable(self):
        live = self.make_sandbox('story-task-100')
        with mock.patch.object(serve, 'get_state_from_db',
                               return_value={'tasks': {'task-100': {}}}):
            serve._prune_sandboxes()
        self.assertTrue(os.path.exists(live))
        unreadable = self.make_sandbox('spike-task-101')
        with mock.patch.object(serve, 'get_state_from_db',
                               side_effect=RuntimeError('boom')):
            serve._prune_sandboxes()
        self.assertTrue(os.path.exists(unreadable))

    def test_story_workspace_kept_inside_grace_window(self):
        fresh = self.make_sandbox('spike-fresh', age_s=60)
        serve._prune_sandboxes()
        self.assertTrue(os.path.exists(fresh))

    def test_story_workspace_reaped_once_task_archived(self):
        path = self.make_sandbox('story-task-102')
        with serve._db() as conn:
            conn.execute(
                'INSERT INTO task_archive (id, blob, updated_at) '
                'VALUES (?, ?, ?)', ('task-102', '{}', time.time()))
        serve._prune_sandboxes()
        self.assertFalse(os.path.exists(path))

    def test_previous_snapshot_reaped_after_two_days_only(self):
        old = self.make_sandbox('previous-snap', age_s=49 * 3600)
        fresh = self.make_sandbox('previous-new', age_s=3600)
        serve._prune_sandboxes()
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(fresh))

    def test_stray_prototype_git_mirror_reaped_only_for_unknown_agent(self):
        os.makedirs(os.path.join(self.tmp, 'sandboxes'))
        agents = os.path.join(self.tmp, 'agents')
        os.makedirs(os.path.join(agents, 'ada', 'prototypes'))
        os.makedirs(os.path.join(agents, 'ghost', 'prototypes'))
        os.makedirs(os.path.join(agents, 'ada', 'prototypes', '.git'))
        os.makedirs(os.path.join(agents, 'ghost', 'prototypes', '.git'))
        with serve._db() as conn:
            conn.execute(
                'INSERT INTO roster_agent (id, seq, blob, updated_at) '
                'VALUES (?, ?, ?, ?)', ('ada', 1, '{}', time.time()))
        serve._prune_sandboxes()
        self.assertTrue(os.path.exists(
            os.path.join(agents, 'ada', 'prototypes', '.git')))
        self.assertFalse(os.path.exists(
            os.path.join(agents, 'ghost', 'prototypes', '.git')))

    def test_roster_read_failure_never_deletes_known_agents(self):
        agents = os.path.join(self.tmp, 'agents')
        os.makedirs(os.path.join(agents, 'anyone', 'prototypes', '.git'))
        with mock.patch.object(serve, '_db',
                               side_effect=RuntimeError('db down')):
            serve._prune_sandboxes()
        # roster is None -> nothing is safely attributable: mirror survives
        self.assertTrue(os.path.exists(
            os.path.join(agents, 'anyone', 'prototypes', '.git')))


class RefreshSandboxLivenessTest(_TempMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.tmp, 'sandboxes'), exist_ok=True)
        self.addCleanup(serve._SANDBOX_LIVE_IDS.clear)

    def test_state_vouches_stage_sandboxes(self):
        state = {
            'sim': {'agents': {'a1': {'sandboxId': 'stage-sim'}}},
            'agents': {'a2': {'sandbox_id': 'stage-top'}},
        }
        with mock.patch.object(serve, 'get_state_from_db',
                               return_value=state):
            serve._refresh_sandbox_liveness()
        self.assertEqual(serve._SANDBOX_LIVE_IDS,
                         {'stage-sim', 'stage-top'})

    def test_runtime_marker_vouches_active_workspace(self):
        self.make_sandbox('stage-marked', age_s=10)
        with open(os.path.join(self.tmp, 'sandboxes', 'stage-marked'
                               '.runtime.json'), 'w') as fh:
            fh.write('{}')
        with mock.patch.object(serve, 'get_state_from_db', return_value={}):
            serve._refresh_sandbox_liveness()
        self.assertIn('stage-marked', serve._SANDBOX_LIVE_IDS)

    def test_stale_marker_no_longer_vouches(self):
        self.make_sandbox('stage-idle', age_s=serve._SANDBOX_GRACE_S + 60)
        with open(os.path.join(self.tmp, 'sandboxes', 'stage-idle'
                               '.runtime.json'), 'w') as fh:
            fh.write('{}')
        with mock.patch.object(serve, 'get_state_from_db', return_value={}):
            serve._refresh_sandbox_liveness()
        self.assertNotIn('stage-idle', serve._SANDBOX_LIVE_IDS)

    def test_orphan_marker_reaped_after_grace(self):
        sandboxes = os.path.join(self.tmp, 'sandboxes')
        marker = os.path.join(sandboxes, 'stage-gone.runtime.json')
        old = time.time() - serve._SANDBOX_GRACE_S - 60
        with open(marker, 'w') as fh:
            fh.write('{}')
        os.utime(marker, (old, old))
        with mock.patch.object(serve, 'get_state_from_db', return_value={}):
            serve._refresh_sandbox_liveness()
        self.assertFalse(os.path.exists(marker))
        # a young orphan marker survives the same pass
        young = os.path.join(sandboxes, 'stage-recent.runtime.json')
        with open(young, 'w') as fh:
            fh.write('{}')
        serve._refresh_sandbox_liveness()
        self.assertTrue(os.path.exists(young))

    def test_marker_without_workspace_is_orphan_litter(self):
        sandboxes = os.path.join(self.tmp, 'sandboxes')
        orphan = os.path.join(sandboxes, 'stage-gone.runtime.json')
        old = time.time() - serve._SANDBOX_GRACE_S - 60
        with open(orphan, 'w') as fh:
            fh.write('{}')
        os.utime(orphan, (old, old))
        young = os.path.join(sandboxes, 'stage-recent.runtime.json')
        with open(young, 'w') as fh:
            fh.write('{}')
        with mock.patch.object(serve, 'get_state_from_db', return_value={}):
            serve._refresh_sandbox_liveness()
        self.assertFalse(os.path.exists(orphan))
        self.assertTrue(os.path.exists(young))

    def test_repair_marker_orphan_reaped_too(self):
        sandboxes = os.path.join(self.tmp, 'sandboxes')
        orphan = os.path.join(sandboxes, 'stage-broken.repair.json')
        old = time.time() - serve._SANDBOX_GRACE_S - 60
        with open(orphan, 'w') as fh:
            fh.write('{}')
        os.utime(orphan, (old, old))
        serve._refresh_sandbox_liveness()
        self.assertFalse(os.path.exists(orphan))

    def test_file_shaped_workspace_marker_reaped(self):
        sandboxes = os.path.join(self.tmp, 'sandboxes')
        stray = os.path.join(sandboxes, 'stage-weird')
        marker = os.path.join(sandboxes, 'stage-weird.runtime.json')
        old = time.time() - serve._SANDBOX_GRACE_S - 60
        with open(stray, 'w') as fh:
            fh.write('not a dir')
        with open(marker, 'w') as fh:
            fh.write('{}')
        os.utime(marker, (old, old))
        serve._refresh_sandbox_liveness()
        self.assertFalse(os.path.exists(marker))
        self.assertTrue(os.path.exists(stray))

    def test_missing_sandboxes_dir(self):
        shutil.rmtree(os.path.join(self.tmp, 'sandboxes'))
        with mock.patch.object(serve, 'get_state_from_db', return_value={}):
            serve._refresh_sandbox_liveness()
        self.assertEqual(serve._SANDBOX_LIVE_IDS, set())


class DiskGuardTest(_TempMixin, unittest.TestCase):
    def test_free_gib_none_on_failure(self):
        with mock.patch.object(serve.shutil, 'disk_usage',
                               side_effect=OSError('no disk')):
            self.assertIsNone(serve._disk_free_gib())

    def test_pressure_guard(self):
        with mock.patch.object(serve, '_disk_free_gib', return_value=None):
            self.assertTrue(serve._disk_pressure_ok())
        with mock.patch.object(serve, '_disk_free_gib', return_value=10.0):
            self.assertFalse(serve._disk_pressure_ok())
        with mock.patch.object(serve, '_disk_free_gib', return_value=25.0):
            self.assertTrue(serve._disk_pressure_ok())


class WikiAndArchiveHelpersTest(_TempMixin, unittest.TestCase):
    def test_wiki_page_body_reads_disk(self):
        page = os.path.join(self.tmp, 'library', 'wiki', 'decisions',
                            'week-51.md')
        os.makedirs(os.path.dirname(page))
        with open(page, 'w', encoding='utf-8') as fh:
            fh.write('# Week 51\nthe decision')
        self.assertEqual(serve._wiki_page_body('week-51', 'decisions'),
                         '# Week 51\nthe decision')
        self.assertEqual(serve._wiki_page_body('week-51', ''), '')
        self.assertEqual(serve._wiki_page_body('nope', 'decisions'), '')

    def test_decision_archive_summary_aggregates(self):
        with serve._db() as conn:
            conn.execute('INSERT INTO decision_archive '
                         '(ts, kind, model, ok, cost) VALUES (?, ?, ?, ?, ?)',
                         (time.time() - 10, 'deploy', 'm1', 1, 2.5))
            conn.execute('INSERT INTO decision_archive '
                         '(ts, kind, model, ok, cost) VALUES (?, ?, ?, ?, ?)',
                         (time.time() - 5, 'deploy', 'm1', 0, 1.0))
        summary = serve._decision_archive_summary(time.time() - 60)
        self.assertIsNotNone(summary)
        self.assertEqual(summary['total'], 2)
        self.assertEqual(summary['failed'], 1)
        self.assertAlmostEqual(summary['cost'], 3.5)
        self.assertEqual(summary['kinds'][0]['kind'], 'deploy')
        self.assertEqual(summary['kinds'][0]['count'], 2)
        self.assertEqual(summary['kinds'][0]['ok'], 1)

    def test_decision_archive_summary_none_on_db_failure(self):
        with mock.patch.object(serve, '_db',
                               side_effect=RuntimeError('db down')):
            self.assertIsNone(serve._decision_archive_summary(0))


class PgDsnHelpersTest(unittest.TestCase):
    def test_is_postgres_false_when_module_unimportable(self):
        with mock.patch.dict(sys.modules, {'db_backend': None}):
            self.assertFalse(serve._is_postgres())

    def test_pg_dsn_reads_shared_helper(self):
        fake = types.ModuleType('db_backend')
        fake._dsn = lambda: 'postgresql://u:p@localhost:5432/tank'
        fake.is_postgres = lambda: True
        with mock.patch.dict(sys.modules, {'db_backend': fake}):
            self.assertTrue(serve._is_postgres())
            self.assertEqual(serve._pg_dsn(),
                             'postgresql://u:p@localhost:5432/tank')

    def test_pg_dsn_none_when_module_unimportable(self):
        with mock.patch.dict(sys.modules, {'db_backend': None}):
            self.assertIsNone(serve._pg_dsn())


if __name__ == '__main__':
    unittest.main()
