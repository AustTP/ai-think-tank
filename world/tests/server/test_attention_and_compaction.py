"""020_backup helpers: attention-age anchor selection, archived-task
string compaction (copy-on-write included), archive/live merge authority,
state-IO small helpers, and tier re-check queueing."""
import json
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
import db_backend  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-att-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


class AttentionAge(unittest.TestCase):
    def test_uses_the_latest_anchor(self):
        # The function recomputes now internally; a millisecond may tick
        # between building the anchors and reading them back, so assert on
        # the anchor the function must have used (closedAt, the latest)
        # instead of a literal that a tick can miss by 1.
        now = int(time.time() * 1000)
        task = {'createdAt': now - 5000, 'closedAt': now - 1000,
                'blockedAt': now - 9000}
        age = serve._task_attention_age_ms(task)
        self.assertGreaterEqual(age, 1000)
        self.assertLessEqual(age, 1002)

    def test_no_anchor_is_fail_safe_zero(self):
        self.assertEqual(serve._task_attention_age_ms({}), 0)
        self.assertEqual(serve._task_attention_age_ms(
            {'lastProgressAt': time.time()}), 0)

    def test_never_negative(self):
        self.assertEqual(serve._task_attention_age_ms(
            {'createdAt': int(time.time() * 1000) + 60000}), 0)


class Compaction(unittest.TestCase):
    def test_short_strings_pass_through_unchanged(self):
        v = 'short'
        self.assertIs(serve._compact_archived_value(v), v)

    def test_long_strings_are_cut_with_marker(self):
        long = 'x' * 5000
        out = serve._compact_archived_value(long)
        self.assertEqual(len(out), serve.ARCHIVE_STR_KEEP
                         + len('…[truncated 3000 chars; full trail in'
                               ' action_log]'))
        self.assertIn('truncated 3000 chars', out)

    def test_dicts_are_copy_on_write(self):
        short = {'a': 'x'}
        out = serve._compact_archived_value(short)
        self.assertIs(out, short)   # untouched value returns the SAME object
        big = {'keep': 'x', 'cut': 'y' * 5000}
        out = serve._compact_archived_value(big)
        self.assertIsNot(out, big)
        self.assertEqual(out['keep'], 'x')
        self.assertIn('truncated', out['cut'])
        # nested lists compact too, and the original is untouched
        big2 = {'trail': ['z' * 5000, {'deep': 'q' * 5000}]}
        out2 = serve._compact_archived_value(big2)
        self.assertIsNot(out2, big2)
        self.assertIn('truncated', out2['trail'][0])
        self.assertIn('truncated', out2['trail'][1]['deep'])

    def test_numbers_and_none_pass_through(self):
        self.assertIsNone(serve._compact_archived_value(None))
        self.assertEqual(serve._compact_archived_value(7), 7)


class ArchiveClassification(unittest.TestCase):
    def test_terminal_status_archives(self):
        for status in serve.TASK_ARCHIVE_STATUSES:
            self.assertTrue(serve._is_archived_task({'status': status}))

    def test_non_terminal_and_empty_never_archive(self):
        self.assertFalse(serve._is_archived_task({}))
        self.assertFalse(serve._is_archived_task(None))
        self.assertFalse(serve._is_archived_task({'status': 'blocked'}))

    def test_peer_repair_pending_holds_failed_task_in_blob(self):
        self.assertFalse(serve._is_archived_task(
            {'status': 'failed', '_peerRepairPending': True}))

    def test_fresh_manual_attention_holds_out(self):
        task = {'status': 'done', 'manualAttention': True,
                'createdAt': int(time.time() * 1000) - 1000}
        self.assertFalse(serve._is_archived_task(task))

    def test_aged_manual_attention_archives_after_ttl(self):
        task = {'status': 'done', 'manualAttention': True,
                'createdAt': int(time.time() * 1000)
                - serve.MANUAL_ATTENTION_ARCHIVE_TTL_MS - 1000}
        self.assertTrue(serve._is_archived_task(task))


class RefCollectionAndTaskCompact(unittest.TestCase):
    def test_collect_ref_values_gathers_strings_and_list_items(self):
        task = {'reviewOf': 's1', 'rootStoryId': None,
                'dependsOn': ['t1', '', 7], 'unrelated': 'keep-me-out'}
        out = set()
        serve._collect_ref_values(task, out)
        self.assertEqual(out, {'s1', 't1'})

    def test_compact_archived_task_delegates_or_passes_through(self):
        self.assertEqual(
            serve._compact_archived_task('nope'), 'nope')
        self.assertIsNone(serve._compact_archived_task(None))
        tiny = {'ok': True}
        self.assertIs(serve._compact_archived_task(tiny), tiny)
        big = {'cut': 'z' * 5000}
        self.assertIn('truncated', serve._compact_archived_task(big)['cut'])


class _FakeConn(object):
    def __init__(self, bands):
        self.bands = bands
        self.ran = []

    class _Result(object):
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return list(self._rows)

    def execute(self, sql, params=None):
        self.ran.append(sql)
        return _FakeConn._Result(self.bands)


class _FakeDb(object):
    def __init__(self, conn):
        self._conn = conn

    def __enter__(self):
        return self._conn

    def __exit__(self, *exc):
        return False


class TierRecheckQueue(unittest.TestCase):
    def setUp(self):
        self.conn = _FakeConn([('low',), ('high',)])
        self.p = unittest.mock.patch.multiple(
            serve, _db=lambda: _FakeDb(self.conn))
        self.p.start()
        serve._TIER_RECHECK_QUEUE.clear()
        serve._TIER_RECHECK_DRAINED.clear()
        self.addCleanup(self.p.stop)
        self.addCleanup(serve._TIER_RECHECK_QUEUE.clear)
        self.addCleanup(serve._TIER_RECHECK_DRAINED.clear)

    def test_empty_slug_or_provider_is_a_noop(self):
        serve._queue_tier_recheck_if_availability('', 'model_not_found', 'd')
        serve._queue_tier_recheck_for_provider('', '')
        self.assertEqual(serve._TIER_RECHECK_QUEUE, {})
        self.assertEqual(self.conn.ran, [])

    def test_non_availability_detail_never_queues(self):
        serve._queue_tier_recheck_if_availability('m', 'low', 'HTTP 429')
        self.assertEqual(serve._TIER_RECHECK_QUEUE, {})

    def test_availability_error_queues_uncooled_bands(self):
        serve._TIER_RECHECK_DRAINED['low'] = time.time()
        serve._queue_tier_recheck_if_availability(
            'm', 'low', 'No endpoints found for model_not_found')
        self.assertIn('high', serve._TIER_RECHECK_QUEUE)
        self.assertNotIn('low', serve._TIER_RECHECK_QUEUE)

    def test_provider_exhaustion_queues_by_slug_or_provider(self):
        serve._queue_tier_recheck_for_provider('nova', 'm-alt',
                                               source='tests')
        self.assertEqual(set(serve._TIER_RECHECK_QUEUE), {'low', 'high'})


class StateIoHelpers(unittest.TestCase):
    def test_disk_pressure_floor_20gib(self):
        with unittest.mock.patch.multiple(
                serve, _disk_free_gib=lambda: None):
            self.assertTrue(serve._disk_pressure_ok())
        with unittest.mock.patch.multiple(
                serve, _disk_free_gib=lambda: 5.0):
            self.assertFalse(serve._disk_pressure_ok())
        with unittest.mock.patch.multiple(
                serve, _disk_free_gib=lambda: 30.0):
            self.assertTrue(serve._disk_pressure_ok())

    def test_idle_sleep_requires_armed_streak_and_wake(self):
        with unittest.mock.patch.multiple(
                serve, _MAX_IDLE_MINUTES=0, _LAST_REQUEST_TIME=None,
                _dormant=lambda: False):
            self.assertFalse(serve._idle_should_sleep())
        with unittest.mock.patch.multiple(
                serve, _MAX_IDLE_MINUTES=2, _LAST_REQUEST_TIME=time.time(),
                _dormant=lambda: False):
            self.assertFalse(serve._idle_should_sleep())
        with unittest.mock.patch.multiple(
                serve, _MAX_IDLE_MINUTES=2,
                _LAST_REQUEST_TIME=time.time() - 180,
                _dormant=lambda: False):
            self.assertTrue(serve._idle_should_sleep())
        with unittest.mock.patch.multiple(
                serve, _MAX_IDLE_MINUTES=2,
                _LAST_REQUEST_TIME=time.time() - 180,
                _dormant=lambda: True):
            self.assertFalse(serve._idle_should_sleep())

    def test_state_io_test_mode_follows_sandbox_flag(self):
        with unittest.mock.patch.object(
                db_backend, '_test_sandboxed',
                create=True, return_value=False):
            self.assertFalse(serve._state_io_test_mode())


class _PlainSeqConn(object):
    def __init__(self):
        self.executed = []

    def execute(self, sql, row=None):
        self.executed.append(sql)


class _BatchConn(object):
    def __init__(self):
        self.batched = []
        self.executed = []

    def execute_batch(self, sql, rows):
        self.batched.append((sql, list(rows)))

    def execute(self, sql, row=None):
        self.executed.append(sql)


class BatchHelper(unittest.TestCase):
    def test_uses_execute_batch_when_available(self):
        conn = _BatchConn()
        serve._batch(conn, 'INSERT INTO t VALUES (?)',
                     [(1,), (2,)])
        self.assertEqual(len(conn.batched), 1)
        self.assertEqual(conn.batched[0][1], [(1,), (2,)])
        self.assertEqual(conn.executed, [])

    def test_connection_without_execute_batch_runs_rows_sequentially(self):
        conn = _PlainSeqConn()
        serve._batch(conn, 'INSERT INTO t VALUES (?)', [(1,), (2,)])
        self.assertEqual(conn.executed.count('INSERT INTO t VALUES (?)'), 2)


class MergeHelpers(unittest.TestCase):
    def _seed_archive(self, tasks):
        with serve._db() as conn:
            conn.execute('DELETE FROM task_archive')
            for tid, blob in sorted(tasks.items()):
                conn.execute(
                    'INSERT INTO task_archive (id, blob, updated_at)'
                    ' VALUES (?, ?, ?)',
                    (tid, json.dumps(blob), time.time()))
        serve._TASK_ARCHIVE_CACHE.update(
            {'db': None, 'loaded': False, 'tasks': {}})
        serve._bump_task_archive_rev()

    def setUp(self):
        self.addCleanup(self._seed_archive, {})

    def test_merge_copy_live_wins_and_archive_fills(self):
        self._seed_archive({'t1': {'status': 'done', 'old': True},
                            't2': {'n': 2}})
        data = {'tasks': {'t1': {'status': 'blocked'}}}
        serve._merge_archived_tasks(data)
        # id overlap: the live (working-set) copy wins over the archive
        self.assertEqual(data['tasks']['t1'], {'status': 'blocked'})
        # archive-only ids fill in from the row table
        self.assertEqual(data['tasks']['t2'], {'n': 2})

    def test_merge_alias_borrows_cache_objects(self):
        self._seed_archive({'t1': {'status': 'done'}})
        data = {'tasks': {}}
        serve._merge_archived_tasks(data, mode='alias')
        self.assertIs(data['tasks']['t1'],
                      serve._TASK_ARCHIVE_CACHE['tasks']['t1'])

    def test_merge_is_a_noop_on_an_empty_archive(self):
        data = {'tasks': {'t1': {'n': 1}}}
        serve._merge_archived_tasks(data)
        self.assertEqual(data['tasks'], {'t1': {'n': 1}})

    def test_live_merge_defaults_empty_and_rows_win_deepcopied(self):
        with unittest.mock.patch.object(
                serve, '_task_live_rows_snapshot', lambda: {}):
            data = {}
            serve._merge_live_tasks(data)
            self.assertEqual(data['tasks'], {})
        rows = {'t1': {'v': 1}}
        with unittest.mock.patch.object(
                serve, '_task_live_rows_snapshot', lambda: rows):
            data = {'tasks': {'t1': {'v': 0}, 't2': {}}}
            serve._merge_live_tasks(data)
            self.assertEqual(data['tasks']['t1'], {'v': 1})
            self.assertIsNot(data['tasks']['t1'], rows['t1'])
            data['tasks']['t1']['v'] = 99
            self.assertEqual(rows['t1'], {'v': 1})

    def test_extracted_merge_orders_copies_and_nests_sim(self):
        sections = (('agents', 'live_agent', 'dict'),
                    ('agentRoster', 'roster_agent', 'list'),
                    ('sim:agents', 'sim_agent_snapshot', 'dict'))
        rows = {'live_agent': {'a1': (0, {'hp': 1})},
                'roster_agent': {'b': (2, {'n': 'b'}), 'a': (1, {'n': 'a'})},
                'sim_agent_snapshot': {'w1': (0, {'x': 2})}}
        with unittest.mock.patch.multiple(
                serve, EXTRACTED_SECTIONS=sections,
                _extracted_rows_load_locked=lambda table, cache:
                    rows.get(table, {})):
            data = {}
            serve._merge_extracted_sections(data)
        self.assertEqual(data['agents'], {'a1': {'hp': 1}})
        self.assertEqual(data['agentRoster'], [{'n': 'a'}, {'n': 'b'}])
        self.assertEqual(data['sim']['agents'], {'w1': {'x': 2}})
        data['agents']['a1']['hp'] = 99
        self.assertEqual(rows['live_agent']['a1'], (0, {'hp': 1}))

    def test_extracted_merge_empty_rows_give_defaults_and_blob_wins(self):
        sections = (('agentRoster', 'roster_agent', 'list'),
                    ('sim:agents', 'sim_agent_snapshot', 'dict'))
        with unittest.mock.patch.multiple(
                serve, EXTRACTED_SECTIONS=sections,
                _extracted_rows_load_locked=lambda table, cache: {}):
            # a legacy blob copy survives when there are no rows at all
            data = {'agentRoster': [{'legacy': True}]}
            serve._merge_extracted_sections(data)
            self.assertEqual(data['agentRoster'], [{'legacy': True}])
            # an empty sim section defaults INSIDE an existing sim dict;
            # a wholly missing sim dict is left absent by the empty branch
            data = {'sim': {'other': 1}}
            serve._merge_extracted_sections(data)
            self.assertEqual(data['sim'], {'other': 1, 'agents': {}})
            data = {}
            serve._merge_extracted_sections(data)
            self.assertNotIn('sim', data)


if __name__ == '__main__':
    unittest.main()
