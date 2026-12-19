"""The delete->WAL journal conversion takes an exclusive lock and sqlite
returns SQLITE_BUSY for it INSTANTLY -- the busy handler set one statement
earlier is never consulted. One short-lived writer holding a transaction on
a fresh (still delete-mode) file is enough to fail every _db() call that
converts that file, and a village setUp's init_db() is exactly such a call
(live 2026-12-12 probe run 49022200143: 'database is locked' 5ms into a
setUp, then a 'no such table' cascade across the modules that share the
conftest-built database). _db() now retries the pragma; this test holds the
lock the way a mid-flight writer would and asserts the retry absorbs it."""
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

import serve


class _WalRetry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='wal-retry-')
        self._cm = unittest.mock.patch.object(
            serve, 'DB_PATH', os.path.join(self.tmp, 'test.db'))
        self._cm.start()

    def tearDown(self):
        self._cm.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_wal_pragma_retries_past_a_transient_writer(self):
        # A second connection (the way a daemon thread's log_action resolves
        # whatever DB_PATH is current) opens the file in delete mode and
        # holds an uncommitted write -- the exact precondition under which
        # the WAL conversion returns SQLITE_BUSY instantly. The file stays
        # delete-mode on purpose: the victim's _db() is what converts it.
        holder_path = serve.DB_PATH
        holder = serve.sqlite3.connect(holder_path, check_same_thread=False)
        holder.execute('CREATE TABLE IF NOT EXISTS wal_retry_probe '
                       '(id INTEGER PRIMARY KEY, tag TEXT)')
        holder.commit()
        holder.execute("INSERT INTO wal_retry_probe (tag) VALUES ('held')")
        released = threading.Event()

        def release():
            time.sleep(0.2)
            holder.rollback()
            released.set()

        try:
            thread = threading.Thread(target=release)
            thread.start()
            started = time.time()
            with serve._db() as conn:
                conn.execute("INSERT INTO wal_retry_probe (tag) VALUES ('victim')")
            elapsed = time.time() - started
            self.assertTrue(released.wait(2.0))
            # The holder's transaction overlapped the victim's first pragma:
            # without the retry the conversion raises on the spot, well under
            # the 0.2s release. Success past the release proves the retry ran.
            self.assertGreaterEqual(elapsed, 0.05)
        finally:
            holder.close()
            thread.join(timeout=2.0)


if __name__ == '__main__':
    unittest.main()
