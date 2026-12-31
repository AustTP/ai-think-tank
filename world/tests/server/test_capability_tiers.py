"""The capability wall (operator, 2026-12-30): a capability runs only when
the operator names it in TANK_CAPABILITIES, and its tier sits on the
read -> prepare -> execute ladder. Malformed config fails closed (an
unparseable value disables everything, never the reverse), unnamed
capabilities are disabled by default, and tier 3 (real sends, orders,
messages) is unreachable by agents until the operator promotes it in env."""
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
    _TMP = tempfile.mkdtemp(prefix='tt-caps-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
        LIBRARY_DIR=os.path.join(_TMP, 'library'),
        PASSPORT_PATH=os.path.join(_TMP, 'library', '.passport.json'),
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


class CapabilityTierTests(unittest.TestCase):
    def test_nothing_is_enabled_when_the_key_is_absent(self):
        with unittest.mock.patch.object(serve, '_load_env',
                                        return_value={}):
            self.assertIsNone(serve._capability_tier('finance-data'))
            self.assertFalse(
                serve._capability_allowed('finance-data', 'read'))

    def test_malformed_json_fails_closed(self):
        with unittest.mock.patch.object(
                serve, '_load_env',
                return_value={'TANK_CAPABILITIES': '{oops'}):
            self.assertEqual(serve._capability_config(), {})
            self.assertFalse(
                serve._capability_allowed('finance-data', 'read'))

    def test_an_unknown_tier_name_is_rejected(self):
        with unittest.mock.patch.object(
                serve, '_load_env',
                return_value={'TANK_CAPABILITIES':
                              '{"finance-data": "full-control"}'}):
            self.assertEqual(serve._capability_config(), {})

    def test_the_ladder_is_read_prepare_execute(self):
        cases = [
            ('read', 'read', True),
            ('read', 'prepare', False),
            ('prepare', 'read', True),
            ('prepare', 'prepare', True),
            ('prepare', 'execute', False),
            ('execute', 'execute', True),
            ('execute', 'prepare', True),
        ]
        for configured, required, expected in cases:
            with unittest.mock.patch.object(
                    serve, '_load_env',
                    return_value={'TANK_CAPABILITIES':
                                  '{"finance-data": "%s"}' % configured}):
                self.assertEqual(
                    serve._capability_allowed('finance-data', required),
                    expected,
                    f'configured={configured} required={required}')

    def test_the_note_form_is_accepted_and_capped(self):
        with unittest.mock.patch.object(
                serve, '_load_env',
                return_value={'TANK_CAPABILITIES':
                              '{"coordination": {"tier": "read", '
                              '"note": "%s"}}' % ('x' * 500)}):
            config = serve._capability_config()
            self.assertEqual(config['coordination']['tier'], 'read')
            self.assertEqual(len(config['coordination']['note']), 200)

    def test_an_execute_tier_is_never_implied_by_a_missing_request(self):
        with unittest.mock.patch.object(
                serve, '_load_env',
                return_value={'TANK_CAPABILITIES':
                              '{"finance-data": "execute"}'}):
            self.assertFalse(serve._capability_allowed('finance-data', ''))
            self.assertFalse(
                serve._capability_allowed('finance-data', 'robot-overlord'))
