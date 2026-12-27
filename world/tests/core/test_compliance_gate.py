"""core/compliance_gate.py: the fail-closed deploy gate.

The rule under test: a requirement passes only on hard evidence -- a
meets_requirement grade for code/jev, a named operator sign-off for human.
Failed, insufficient, and ungraded requirements block and are listed with
the reason. Empty checklists block unless explicitly allowed. Malformed
input raises; the caller treats any exception as a refusal. The sign-off
store is latest-wins and reads back shaped like evaluate()'s input.
"""
import contextlib
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from core import compliance_gate  # noqa: E402

REQ = compliance_gate.requirement_key

_CODE = {'section': 'pipeline', 'question': 'tests green', 'type': 'code'}
_JEV = {'section': 'consent', 'question': 'banner blocks cookies',
        'type': 'jev'}
_HUMAN = {'section': 'legal', 'question': 'DPA signed', 'type': 'human'}


def _grade(req, verdict):
    return {'id': req.get('id'), 'section': req['section'],
            'question': req['question'], 'verdict': verdict}


class Evaluate(unittest.TestCase):
    def test_all_met_passes(self):
        grades = [_grade(_CODE, 'meets_requirement'),
                  _grade(_JEV, 'meets_requirement')]
        out = compliance_gate.evaluate([_CODE, _JEV], grades, [])
        self.assertTrue(out['ok'])
        self.assertEqual(out['verdict'], 'pass')
        self.assertEqual(out['open'], [])
        self.assertEqual(out['total'], 2)

    def test_failed_grade_blocks_with_reason(self):
        out = compliance_gate.evaluate(
            [_CODE], [_grade(_CODE, 'fails_requirement')], [])
        self.assertFalse(out['ok'])
        self.assertEqual(out['open'][0]['reason'], 'failed')

    def test_insufficient_evidence_blocks(self):
        out = compliance_gate.evaluate(
            [_JEV], [_grade(_JEV, 'insufficient_evidence')], [])
        self.assertEqual(out['open'][0]['reason'], 'insufficient evidence')

    def test_ungraded_requirement_blocks(self):
        out = compliance_gate.evaluate([_CODE], [], [])
        self.assertEqual(out['open'][0]['reason'], 'not graded')

    def test_human_needs_signoff_and_passes_with_one(self):
        blocked = compliance_gate.evaluate([_HUMAN], [], [])
        self.assertFalse(blocked['ok'])
        self.assertEqual(blocked['open'][0]['reason'],
                         'operator sign-off required')
        signed = [{'requirementKey': REQ(_HUMAN), 'by': 'player'}]
        passed = compliance_gate.evaluate([_HUMAN], [], signed)
        self.assertTrue(passed['ok'])
        self.assertEqual(passed['signedOff'], [REQ(_HUMAN)])

    def test_human_signoff_without_signer_is_refused(self):
        with self.assertRaises(ValueError):
            compliance_gate.evaluate([_HUMAN], [],
                                     [{'requirementKey': REQ(_HUMAN)}])

    def test_malformed_grade_verdict_is_not_evidence(self):
        out = compliance_gate.evaluate([_CODE], [_grade(_CODE, 'sure')], [])
        self.assertEqual(out['open'][0]['reason'], 'not graded')

    def test_contradictory_grades_keep_the_worst(self):
        grades = [_grade(_CODE, 'meets_requirement'),
                  _grade(_CODE, 'fails_requirement')]
        out = compliance_gate.evaluate([_CODE], grades, [])
        self.assertFalse(out['ok'])

    def test_empty_checklist_blocks_unless_allowed(self):
        self.assertFalse(compliance_gate.evaluate([], [], [])['ok'])
        self.assertTrue(compliance_gate.evaluate(
            [], [], [], allow_empty=True)['ok'])

    def test_matching_falls_back_to_section_question(self):
        graded = [{'section': _CODE['section'], 'question': _CODE['question'],
                   'verdict': 'meets_requirement'}]
        self.assertTrue(compliance_gate.evaluate([_CODE], graded, [])['ok'])

    def test_explicit_id_wins_over_prose_match(self):
        a = {'id': 'r1', 'section': 'x', 'question': 'same text',
             'type': 'code'}
        graded = [{'id': 'r2', 'section': 'x', 'question': 'same text',
                   'verdict': 'fails_requirement'}]
        # A grade for r2 does not satisfy r1, and its worst-verdict keying
        # keeps them separate: r1 is ungraded, r2 failed but unknown to the
        # checklist -- unknown grade keys are ignored, so only r1 blocks.
        out = compliance_gate.evaluate([a], graded, [])
        self.assertFalse(out['ok'])
        self.assertEqual(out['open'][0]['reason'], 'not graded')
        self.assertEqual(out['open'][0]['key'], 'r1')

    def test_malformed_entries_raise(self):
        with self.assertRaises(ValueError):
            compliance_gate.evaluate([_CODE], [{'verdict': 'meets_requirement'}], [])
        with self.assertRaises(ValueError):
            compliance_gate.evaluate([_CODE], [], ['signed'])
        with self.assertRaises(ValueError):
            compliance_gate.evaluate(['not a dict'], [], [])
        with self.assertRaises(ValueError):
            compliance_gate.requirement_key('not a dict')

    def test_none_inputs_default_to_empty(self):
        out = compliance_gate.evaluate(None, None, None)
        self.assertFalse(out['ok'])
        self.assertEqual(out['open'][0]['reason'],
                         'no requirements declared')
        signed = [{'requirementKey': REQ(_HUMAN), 'by': 'player'}]
        out = compliance_gate.evaluate([_HUMAN], None, signed)
        self.assertTrue(out['ok'])

    def test_non_str_grade_and_signoff_fields_are_refused(self):
        with self.assertRaises(ValueError):
            compliance_gate.evaluate([_CODE], [], [
                {'requirementKey': 17, 'by': 'player'}])
        with self.assertRaises(ValueError):
            compliance_gate.evaluate([_CODE], [], [
                {'requirementKey': REQ(_CODE), 'by': 17}])

    def test_malformed_inputs_raise(self):
        with self.assertRaises(ValueError):
            compliance_gate.evaluate('nope', [], [])
        with self.assertRaises(ValueError):
            compliance_gate.evaluate([_CODE], 'nope', [])
        with self.assertRaises(ValueError):
            compliance_gate.evaluate([_CODE], [], 'nope')
        with self.assertRaises(ValueError):
            compliance_gate.evaluate([{'question': 'q', 'type': 'vibe'}],
                                     [], [])
        with self.assertRaises(ValueError):
            compliance_gate.evaluate([{'section': 's', 'question': '   '}],
                                     [], [])


class SignoffStore(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get('COMPLIANCE_DB')
        os.environ['COMPLIANCE_DB'] = self.path = os.path.join(
            os.environ.get('TMPDIR', '/tmp'),
            f'compliance-gate-test-{os.getpid()}.db')
        if os.path.exists(self.path):
            os.remove(self.path)

    def tearDown(self):
        if self._old is None:
            os.environ.pop('COMPLIANCE_DB', None)
        else:
            os.environ['COMPLIANCE_DB'] = self._old
        if os.path.exists(self.path):
            os.remove(self.path)

    def test_roundtrip_and_latest_wins(self):
        compliance_gate.signoff('site-1', REQ(_HUMAN), 'player', 'v1')
        compliance_gate.signoff('site-1', REQ(_HUMAN), 'player', 'v2')
        rows = compliance_gate.signoffs_for('site-1')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['note'], 'v2')
        self.assertEqual(rows[0]['requirementKey'], REQ(_HUMAN))

    def test_forget_withdraws(self):
        compliance_gate.signoff('site-1', REQ(_HUMAN), 'player')
        compliance_gate.forget('site-1', REQ(_HUMAN))
        self.assertEqual(compliance_gate.signoffs_for('site-1'), [])

    def test_forget_missing_row_is_a_noop(self):
        compliance_gate.forget('site-9', REQ(_HUMAN))
        self.assertEqual(compliance_gate.signoffs_for('site-9'), [])

    def test_validation(self):
        with self.assertRaises(ValueError):
            compliance_gate.signoff('', REQ(_HUMAN), 'player')
        with self.assertRaises(ValueError):
            compliance_gate.signoff('site-1', '   ', 'player')
        with self.assertRaises(ValueError):
            compliance_gate.signoff('site-1', REQ(_HUMAN), '')

    def test_db_path_prefers_the_override(self):
        self.assertEqual(compliance_gate._db_path(), self.path)

    def test_rollback_on_error_keeps_the_store_consistent(self):
        # A failing write must roll back, leaving the earlier sign-off in
        # place (the context manager's except branch closes the store
        # without committing the half-write).
        compliance_gate.signoff('site-1', REQ(_HUMAN), 'player', 'first')
        real_connect = compliance_gate.sqlite3.connect

        class ExplodingConn:
            def __init__(self, conn):
                self._conn = conn

            def execute(self, sql, *params):
                if sql.startswith('INSERT'):
                    raise RuntimeError('disk went away')
                return self._conn.execute(sql, *params)

            def commit(self):
                pass

            def close(self):
                self._conn.close()

        @contextlib.contextmanager
        def exploding():
            conn = ExplodingConn(real_connect(self.path))
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback = lambda: None
                raise
            finally:
                conn.close()

        with unittest.mock.patch.object(compliance_gate, '_connect',
                                        exploding):
            with self.assertRaises(RuntimeError):
                compliance_gate.signoff('site-1', REQ(_HUMAN), 'player', 'second')
        rows = compliance_gate.signoffs_for('site-1')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['note'], 'first')

    def test_postgres_routing_uses_the_backend_adapter(self):
        class FakeBackend:
            @staticmethod
            def is_postgres():
                return True

            @staticmethod
            def connect(_path):
                return FakeConn()

        class FakeConn:
            def __init__(self):
                self.calls = []

            def execute(self, sql, params=()):
                self.calls.append(sql)

            def commit(self):
                pass

            def close(self):
                pass

        fake_conn = FakeConn()
        fake = FakeBackend()
        fake.connect = lambda _p: fake_conn
        with unittest.mock.patch.dict(sys.modules, {'db_backend': fake}):
            os.environ.pop('COMPLIANCE_DB', None)
            os.environ.pop('THINK_TANK_DB', None)
            with unittest.mock.patch.object(
                    compliance_gate, 'sqlite3',
                    unittest.mock.MagicMock()):
                compliance_gate.signoff('pg-site', 'r1', 'player')
        # The fake adapter was connected to, not sqlite (sqlite was mocked
        # out and would have raised on any real call).
        self.assertIn('INSERT INTO compliance_signoffs', fake_conn.calls[2])
        os.environ['COMPLIANCE_DB'] = self.path


if __name__ == '__main__':
    unittest.main()
