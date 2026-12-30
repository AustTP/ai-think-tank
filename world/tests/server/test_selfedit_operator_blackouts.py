"""Operator-configured change-request blackouts (2026-12-30): windows the
player or the chief of staff set OUTSIDE any change request, like schedules.
Every change request obeys them at request time, and a window that becomes
covered after approval DEFERS at fire time instead of firing."""
import datetime
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import selfedit  # noqa: E402
import serve  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-obl-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
        LIBRARY_DIR=os.path.join(_TMP, 'library'),
        PASSPORT_PATH=os.path.join(_TMP, 'library', '.passport.json'),
        _load_env=lambda key=None: {},
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


class OperatorBlackoutStoreTests(unittest.TestCase):
    def setUp(self):
        with serve._db() as conn:
            selfedit._ensure_blackouts_table(conn)
            conn.execute('DELETE FROM operator_blackouts')

    def tearDown(self):
        with serve._db() as conn:
            conn.execute('DELETE FROM operator_blackouts')

    def test_absolute_one_off_round_trips(self):
        ok, payload = selfedit.operator_blackout_add(
            'player', {'start': '2099-01-01T02:00',
                       'end': '2099-01-01T04:00', 'label': 'tonight only'})
        self.assertTrue(ok, payload)
        rows = selfedit.operator_blackout_list()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['kind'], 'absolute')
        self.assertEqual(rows[0]['label'], 'tonight only')
        self.assertTrue(rows[0]['id'].startswith('obl-'))

    def test_daily_recurrence_with_days(self):
        ok, payload = selfedit.operator_blackout_add(
            'player', {'start': '02:00', 'end': '04:00', 'days': [5, 6]})
        self.assertTrue(ok, payload)
        rows = selfedit.operator_blackout_list()
        self.assertEqual(rows[0]['kind'], 'daily')
        self.assertEqual(rows[0]['days'], [5, 6])

    def test_bad_shape_is_refused(self):
        ok, payload = selfedit.operator_blackout_add(
            'player', {'start': '02:00', 'end': '01:00'})
        self.assertFalse(ok)
        self.assertIn('must end after it starts', payload['error'])

    def test_remove_unknown_id(self):
        ok, payload = selfedit.operator_blackout_remove('obl-nope')
        self.assertFalse(ok)
        self.assertIn('unknown blackout id', payload['error'])

    def test_active_only_drops_expired_one_offs(self):
        selfedit.operator_blackout_add(
            'player', {'start': '2000-01-01T02:00',
                       'end': '2000-01-01T04:00', 'label': 'long past'})
        rows = selfedit.operator_blackout_list(active_only=True)
        self.assertEqual(rows, [])
        self.assertEqual(len(selfedit.operator_blackout_list()), 1)


class RequestTimeRefusalTests(unittest.TestCase):
    """request_window refuses a slot an operator blackout covers."""

    def setUp(self):
        self._cm = unittest.mock.patch.object(
            selfedit, '_window_conflicts', return_value=[])
        self._cm.start()
        # Past the blackout checks the request would still need an armed
        # edit to reserve; the operator refusal is the boundary under test.
        self._re = unittest.mock.patch.object(
            selfedit, '_reserved_edit_rows',
            return_value=[{'id': 'ed-1', 'path': 'world/x.py',
                           'apply_policy': 'idle_or_window'}])
        self._re.start()
        # The gate is NOT under test here: a real pre-apply run would shell
        # out to pytest. A clean gate keeps the pass-through test honest
        # about reaching the end of the chain.
        self._gate = unittest.mock.patch.object(
            selfedit, '_run_pre_apply_tests',
            return_value=(True, 'skipped in test'))
        self._gate.start()

    def tearDown(self):
        self._cm.stop()
        self._re.stop()
        self._gate.stop()
        with serve._db() as conn:
            conn.execute('DELETE FROM operator_blackouts')

    def _slot(self, hours_out):
        t = datetime.datetime.now() + datetime.timedelta(hours=hours_out)
        return (t.strftime('%Y-%m-%d'), t.strftime('%H:%M'))

    def _overnight_slot(self):
        # Tomorrow 03:30 local: outside Eastern-time business hours on any
        # weekday, and comfortably past the one-hour lead gate.
        t = datetime.datetime.now() + datetime.timedelta(days=1)
        return (t.strftime('%Y-%m-%d'), '03:30')

    def test_request_refused_inside_an_operator_blackout(self):
        ok, _ = selfedit.operator_blackout_add(
            'player', {'start': '00:00', 'end': '23:59',
                       'label': 'operator freeze'})
        self.assertTrue(ok)
        date, start = self._overnight_slot()
        res = selfedit.request_window('ada', date, start, 15, 'test reason',
                                      'reviewer')
        self.assertFalse(res[0])
        self.assertIn('operator-configured blackout', res[1]['error'])
        self.assertIn('operator freeze', res[1]['error'])

    def test_request_passes_outside_the_blackout(self):
        ok, _ = selfedit.operator_blackout_add(
            'player', {'start': '00:00', 'end': '00:30',
                       'label': 'narrow freeze'})
        self.assertTrue(ok)
        date, start = self._overnight_slot()
        res = selfedit.request_window('ada', date, start, 15, 'test reason',
                                      'reviewer')
        if not res[0]:
            self.assertNotIn('operator-configured blackout',
                             res[1].get('error', ''))


class FireTimeDeferTests(unittest.TestCase):
    """A window approved BEFORE the blackout defers at fire time."""

    def test_fire_blockers_name_the_operator_blackout(self):
        ok, _ = selfedit.operator_blackout_add(
            'player', {'start': '2099-01-01T02:00',
                       'end': '2099-01-01T04:00', 'label': 'tonight only'})
        self.assertTrue(ok)
        start_ts = selfedit._parse_clock(
            '2099-01-01T02:30', '%Y-%m-%dT%H:%M').timestamp()
        blockers = selfedit._window_fire_blockers(
            {'id': 'win-x', 'start_ts': start_ts,
             'end_ts': start_ts + 600, 'blackout_windows': '[]'})
        self.assertTrue(any('operator blackout tonight only' in b
                            for b in blockers))

    def test_fire_blockers_clear_outside_the_blackout(self):
        start_ts = selfedit._parse_clock(
            '2000-01-01T02:30', '%Y-%m-%dT%H:%M').timestamp()
        blockers = selfedit._window_fire_blockers(
            {'id': 'win-x', 'start_ts': start_ts,
             'end_ts': start_ts + 600, 'blackout_windows': '[]'})
        self.assertFalse(any('operator blackout' in b for b in blockers))


if __name__ == '__main__':
    unittest.main()
