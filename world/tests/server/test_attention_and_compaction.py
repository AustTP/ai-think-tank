"""020_backup helpers: attention-age anchor selection and archived-task
string compaction (copy-on-write semantics included)."""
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
        now = int(time.time() * 1000)
        task = {'createdAt': now - 5000, 'closedAt': now - 1000,
                'blockedAt': now - 9000}
        age = serve._task_attention_age_ms(task)
        self.assertEqual(age, 1000)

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


if __name__ == '__main__':
    unittest.main()
