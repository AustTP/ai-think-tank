"""Sealed live-query realtime: seal/unseal roundtrip, allowlist, expiry,
tamper rejection, projection diffing, and the map drift check."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

import server.mc_realtime as mcr  # noqa: E402
import server.mc_projection as mcp  # noqa: E402

_QUERIES = {
    'demo': {'sql': 'SELECT 1 AS "one"', 'tables': frozenset({'mc_tasks'})},
    'param': {'sql': 'SELECT ? AS "p"', 'tables': frozenset()},
}


class SealTests(unittest.TestCase):
    def setUp(self):
        self._orig = mcr._QUERIES
        mcr._QUERIES = _QUERIES

    def tearDown(self):
        mcr._QUERIES = self._orig

    def test_roundtrip(self):
        sealed = mcr.seal('demo')
        name, params, fp = mcr.unseal(sealed['capability'])
        self.assertEqual(name, 'demo')
        self.assertEqual(params, [])
        self.assertEqual(fp, sealed['queryFingerprint'])
        self.assertGreater(sealed['expiresAt'], 0)

    def test_allowlist_enforced(self):
        with self.assertRaises(KeyError):
            mcr.seal('DROP TABLE users')

    def test_expired_rejected(self):
        sealed = mcr.seal('demo', now_ms=1_000_000)
        with self.assertRaises(ValueError):
            mcr.unseal(sealed['capability'], now_ms=2_000_000)

    def test_tamper_rejected(self):
        sealed = mcr.seal('demo')
        cap = sealed['capability']
        with self.assertRaises(ValueError):
            mcr.unseal(cap[:-6] + 'AAAAAA')
        with self.assertRaises(ValueError):
            mcr.unseal('mc2.' + cap.split('.', 1)[1])

    def test_param_fingerprint_binds_params(self):
        sealed = mcr.seal('param', ['abc'])
        name, params, _fp = mcr.unseal(sealed['capability'])
        self.assertEqual(params, ['abc'])
        # a capability sealed for other params must not pass this fp
        other = mcr.seal('param', ['xyz'])
        self.assertNotEqual(sealed['queryFingerprint'],
                            other['queryFingerprint'])

    def test_tables_header_declares_dependencies(self):
        self.assertEqual(mcr.query_tables('demo'), {'mc_tasks'})


class ProjectionTests(unittest.TestCase):
    def _conn(self):
        import db_backend
        conn = db_backend.connect()
        mcp.ensure_schema(conn)
        return conn

    def test_sync_upserts_and_notifies(self):
        state = {
            'tasks': {'t1': {'id': 't1', 'title': 'A', 'status': 'working',
                             'createdAt': 1}},
            'agents': {'ada': {'id': 'ada', 'name': 'Ada', 'role': 'dir'}},
            'programs': [{'id': 'p1', 'title': 'P', 'status': 'planning',
                          'pieceStatus': {'x': 'unminted'}}],
            'workQueue': [{'id': 'q1', 'title': 'Q'}],
            'issues': {'i1': {'id': 'i1', 'title': 'I', 'status': 'open'}},
            'playerInbox': [{'id': 'm1', 'agentId': 'ada', 'title': '?',
                             'createdAt': 5}],
        }
        conn = self._conn()
        try:
            changed = mcp.sync(state, conn=conn, notify_tables=False)
            self.assertIn('mc_tasks', changed)
            rows = conn.execute(
                'SELECT status FROM mc_tasks WHERE id=?', ('t1',)).fetchall()
            self.assertEqual(rows, [('working',)])
            inbox = conn.execute(
                'SELECT status FROM mc_inbox WHERE id=?', ('m1',)).fetchall()
            self.assertEqual(inbox, [('awaiting_input',)])
            # same state again: nothing changes
            self.assertEqual(mcp.sync(state, conn=conn,
                                      notify_tables=False), [])
            # status flips: the row updates
            state['tasks']['t1']['status'] = 'done'
            changed = mcp.sync(state, conn=conn, notify_tables=False)
            self.assertIn('mc_tasks', changed)
            row = conn.execute(
                'SELECT status FROM mc_tasks WHERE id=?', ('t1',)).fetchone()
            self.assertEqual(row, ('done',))
        finally:
            for t in ('mc_tasks', 'mc_agents', 'mc_programs', 'mc_work_queue',
                      'mc_issues', 'mc_inbox'):
                conn.execute(f'DELETE FROM {t}')
            conn.commit()
            conn.close()

    def test_sync_never_raises(self):
        conn = self._conn()
        try:
            changed = mcp.sync({'tasks': None, 'issues': 'not-a-dict'},
                               conn=conn, notify_tables=False)
            self.assertIsInstance(changed, list)
        finally:
            conn.close()

    def test_own_connection_sync_is_rate_limited(self):
        # The self-connection path (the sim's per-save projection) is
        # rate-limited to SYNC_MIN_INTERVAL_S: the sim saves every ~1.5s
        # coalesced, and each save used to pay the full-table diff of every
        # mc_* table (168k seq scans / 3 days, 2.07B mc_tasks tuples).
        # Eventually-consistent by contract, so a throttled save is
        # projected by the next one a few seconds later. Explicit-conn
        # callers (tests, realtime paths) are never throttled.
        import tempfile
        import unittest.mock
        tmpdir = tempfile.mkdtemp(prefix='think-tank-mc-throttle-')
        state = {'tasks': {'t1': {'id': 't1', 'title': 'A', 'status': 'working',
                                  'createdAt': 1}}}
        self.addCleanup(mcp.__dict__.pop, '_LAST_OWN_SYNC', None)
        clock = {'now': 1_000.0}
        try:
            with unittest.mock.patch.dict(
                    os.environ, {'THINK_TANK_DB': os.path.join(tmpdir, 'mc.db')}), \
                    unittest.mock.patch.object(
                        mcp.time, 'time', side_effect=lambda: clock['now']):
                mcp._LAST_OWN_SYNC = 0.0
                task_calls = []
                real_upsert = mcp._upsert_tasks
                with unittest.mock.patch.object(
                        mcp, '_upsert_tasks',
                        side_effect=lambda *a, **k: (
                            task_calls.append(1), real_upsert(*a, **k))[1]):
                    first = mcp.sync(state)
                    self.assertIn('mc_tasks', first)
                    # a second save 1.5s later is throttled to a no-op
                    clock['now'] += 1.5
                    self.assertEqual(mcp.sync(state), [])
                    self.assertEqual(len(task_calls), 1)
                    # ...and the next save past the interval runs again (the
                    # unchanged row projects no change, but the diff ran)
                    clock['now'] += 6.0
                    self.assertIsInstance(mcp.sync(state), list)
                    self.assertEqual(len(task_calls), 2)
        finally:
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
