"""Usage-receipts partition maintenance (S5, serve part 205).

Partition bounds math, the retention knob, and the sqlite no-op gate.
The partition DDL itself is postgres-only and was verified live by the
migration (110,731 rows swapped); the sqlite suite only proves the
helpers stay inert there.
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402


class MonthMathTests(unittest.TestCase):
    def test_bounds(self):
        start, end = serve._month_bounds('2026-12')
        self.assertEqual(end - start, 31 * 24 * 3600)

    def test_december_wraps_the_year(self):
        start, end = serve._month_bounds('2026-12')
        self.assertEqual(serve._month_add('2026-12', 1), '2027-01')
        self.assertLess(start, end)

    def test_add_spans_years(self):
        self.assertEqual(serve._month_add('2026-10', 3), '2027-01')
        self.assertEqual(serve._month_add('2026-01', -1), '2025-12')


class RetentionTests(unittest.TestCase):
    def test_default_is_keep_everything(self):
        with mock.patch.object(serve, '_load_env', create=True,
                               return_value={}):
            self.assertEqual(serve._receipts_retention_months(), 0)

    def test_env_value_parsed(self):
        with mock.patch.object(serve, '_config', create=True,
                               return_value='6'):
            self.assertEqual(serve._receipts_retention_months(), 6)

    def test_garbage_falls_back_to_keep_everything(self):
        with mock.patch.object(serve, '_config', create=True,
                               return_value='soon'):
            self.assertEqual(serve._receipts_retention_months(), 0)
        with mock.patch.object(serve, '_config', create=True,
                               return_value='-3'):
            self.assertEqual(serve._receipts_retention_months(), 0)


class SqliteGateTests(unittest.TestCase):
    def test_helpers_inert_on_sqlite(self):
        # The test suite runs sqlite: is_postgres() is False, so ensure
        # touches nothing and prune drops nothing.
        self.assertFalse(serve._is_postgres())
        self.assertEqual(serve._ensure_receipt_partitions(), [])
        self.assertEqual(serve._prune_old_receipt_partitions(), [])
        self.assertEqual(serve._receipts_maintenance_once(), ([], []))

    def test_ensure_creates_current_and_next_on_postgres(self):
        created_names = []

        class FakeCursor:
            def execute(self, sql, *a):
                if 'PARTITION OF' in sql:
                    created_names.append(sql.split('CREATE TABLE IF NOT EXISTS')
                                         [1].split('PARTITION')[0].strip())

        class FakeConn:
            def __enter__(self):
                return FakeCursor()

            def __exit__(self, *a):
                return False

        with mock.patch.object(serve, '_is_postgres', create=True,
                               return_value=True), \
                mock.patch.object(serve, '_db', create=True,
                                  return_value=FakeConn()):
            serve._ensure_receipt_partitions(months_ahead=1)
        self.assertEqual(len(created_names), 2)


if __name__ == '__main__':
    unittest.main()
