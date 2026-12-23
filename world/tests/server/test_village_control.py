"""Village kill switch + agent quarantine (G4, serve part 201).

1. Heartbeat replies carry enabled=false for a disabled village, enabled
   for a live one.
2. Disabled villages get relay cards + directives refused (409) and a
   machine-readable villageDisabled flag.
3. A quarantined agent is never an assignment candidate and never keeps a
   pin; quarantine + revoke-key endpoints persist the flag and wipe keys.
"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402
import sim  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

_REGISTRY_COLS = ('id TEXT PRIMARY KEY, name TEXT, api_base TEXT,'
                  ' created_at REAL, last_heartbeat_at REAL,'
                  ' last_status TEXT, launchd_label TEXT, db_url TEXT,'
                  ' disabled TEXT')

_STATE = {
    'agentRoster': [{'id': 'ra1'}, {'id': 'ra2'}, {'id': 'ra3'},
                    {'id': 'boss', 'isAdmin': True}],
    'agents': {'ra1': {'id': 'ra1'}, 'ra2': {'id': 'ra2'},
               'ra3': {'id': 'ra3'}, 'boss': {'id': 'boss'}},
}


def _state(*args, **kwargs):
    return json.loads(json.dumps(_STATE))


class _FakeRequest:
    def __init__(self, body=None, headers=None):
        self._body = body or {}
        self.cookies = {}
        self.headers = headers or {}

    async def json(self):
        return self._body


def _req(body=None, headers=None):
    return _FakeRequest(body, headers)


class _DbHarness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db_file = os.path.join(self.tmp.name, 'killswitch.db')
        conn = sqlite3.connect(db_file)
        conn.execute(f'CREATE TABLE IF NOT EXISTS villages_registry'
                     f' ({_REGISTRY_COLS})')
        conn.commit()
        self.conn = conn
        self.addCleanup(conn.close)
        for patch in [
                mock.patch.object(serve, 'DB_PATH', db_file),
                mock.patch.object(serve, 'verify_session', create=True,
                                  return_value=True),
                mock.patch.object(serve, 'log_action', create=True),
                mock.patch.object(serve, '_load_env', create=True,
                                  return_value={}),
                mock.patch.object(serve, '_heartbeat_token_ok', create=True,
                                  return_value=True),
                mock.patch.object(serve, '_parent_token_ok', create=True,
                                  return_value=True),
                mock.patch.object(serve, '_village_known', create=True,
                                  return_value=True),
                mock.patch.object(serve, '_state_begin',
                                  return_value=_state()),
                mock.patch.object(serve, 'save_state_to_db', create=True),
                mock.patch.object(serve, '_load_env', create=True,
                                  return_value={}),
        ]:
            patch.start()
            self.addCleanup(patch.stop)
        # The DDL helper must see the temp DB as well.
        serve._ensure_village_registry_table()
        self._insert('north', None)
        self._insert('south', None)

    def _insert(self, vid, disabled):
        self.conn.execute(
            'INSERT OR REPLACE INTO villages_registry'
            ' (id, name, api_base, created_at, last_heartbeat_at,'
            ' last_status, launchd_label, db_url, disabled)'
            ' VALUES (?, ?, ?, 1, 1, ?, NULL, NULL, ?)',
            (vid, vid, f'http://x/{vid}', '{}', disabled))
        self.conn.commit()


class HeartbeatTests(_DbHarness):
    def test_reply_carries_enabled_true_when_live(self):
        resp = asyncio.run(serve.village_heartbeat(
            'north', _req({'ok': True})))
        self.assertEqual(resp, {'ok': True, 'enabled': True})

    def test_reply_carries_enabled_false_when_disabled(self):
        self.conn.execute(
            'UPDATE villages_registry SET disabled = ?', ('1',))
        self.conn.commit()
        resp = asyncio.run(serve.village_heartbeat('south', _req({'ok': True})))
        self.assertEqual(resp, {'ok': True, 'enabled': False})

    def test_registry_view_reports_disabled(self):
        self.conn.execute("UPDATE villages_registry SET disabled = '1'"
                          " WHERE id = 'south'")
        self.conn.commit()
        rows = {v['id']: v for v in
                asyncio.run(serve.village_registry_view(_FakeRequest()))['villages']}
        self.assertFalse(rows['north']['disabled'])
        self.assertTrue(rows['south']['disabled'])


class RelayGateTests(_DbHarness):
    def test_disabled_village_cannot_relay_cards(self):
        self.conn.execute("UPDATE villages_registry SET disabled = '1'"
                          " WHERE id = 'south'")
        self.conn.commit()
        resp = asyncio.run(serve.village_relay_card(
            'south', _req({'cards': [{'title': 'pay us'}]})))
        self.assertIsInstance(resp, JSONResponse)
        self.assertEqual(resp.status_code, 409)
        self.assertTrue(json.loads(resp.body)['villageDisabled'])

    def test_live_village_relays_cards(self):
        with mock.patch.object(serve, 'save_state_to_db', create=True):
            resp = asyncio.run(serve.village_relay_card(
                'north', _req({'cards': [{'title': 'x'}]})))
        self.assertEqual(resp, {'ok': True, 'queued': 1})

    def test_disabled_village_gets_no_directives(self):
        self.conn.execute("UPDATE villages_registry SET disabled = '1'"
                          " WHERE id = 'south'")
        self.conn.commit()
        resp = asyncio.run(serve.village_inbox('south', _FakeRequest()))
        self.assertEqual(resp.status_code, 409)
        self.assertTrue(json.loads(resp.body)['villageDisabled'])

    def test_kill_switch_endpoint_persists(self):
        resp = asyncio.run(serve.ops_village_disable('north', _req({})))
        self.assertEqual(resp.status_code, 200)
        row = self.conn.execute(
            'SELECT disabled FROM villages_registry WHERE id = ?', ('north',)
        ).fetchone()
        self.assertEqual(row[0], '1')
        resp = asyncio.run(serve.ops_village_enable('north', _req({})))
        self.assertEqual(resp.status_code, 200)
        row = self.conn.execute(
            'SELECT disabled FROM villages_registry WHERE id = ?', ('north',)
        ).fetchone()
        self.assertEqual(row[0], '0')


class AgentQuarantineTests(_DbHarness):
    def _quarantine(self, agent_id='ra1'):
        return asyncio.run(serve.ops_agent_quarantine(
            agent_id, _FakeRequest({'reason': 'bad turn'})))

    def test_quarantine_endpoint_persists_flag_and_wipes_keys(self):
        st = _state()
        wiped = []
        with mock.patch.object(serve, '_state_begin', return_value=st), \
                mock.patch.object(serve, 'save_state_to_db', create=True), \
                mock.patch.object(serve, 'revoke_agent_credentials',
                                  create=True, side_effect=wiped.append):
            resp = asyncio.run(serve.ops_agent_quarantine(
                'ra1', _FakeRequest({'reason': 'bad turn'})))
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(st['agents']['ra1']['quarantined'])
        self.assertEqual(wiped, ['ra1'])

    def test_unquarantine_clears_flag(self):
        st = _state()
        with mock.patch.object(serve, '_state_begin', return_value=st), \
                mock.patch.object(serve, 'save_state_to_db', create=True), \
                mock.patch.object(serve, 'revoke_agent_credentials',
                                  create=True):
            resp = asyncio.run(serve.ops_agent_quarantine(
                'ra1', _FakeRequest({'reason': 'bad turn'})))
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(st['agents']['ra1']['quarantined'])
            resp = asyncio.run(serve.ops_agent_unquarantine(
                'ra1', _FakeRequest({})))
            self.assertEqual(resp.status_code, 200)
            self.assertIsNone(st['agents']['ra1'].get('quarantined'))

    def test_quarantined_agent_is_not_a_candidate(self):
        agents = {'ra1': {'id': 'ra1', 'quarantined': {'by': 'player'}},
                  'ra2': {'id': 'ra2'}}
        roster = [{'id': 'ra1'}, {'id': 'ra2'}]
        self.assertEqual(
            sim._eligible_candidates({'agentRoster': roster,
                                      'agents': agents}, True), ['ra2'])

    def test_village_parent_pause_stops_card_factories(self):
        self.assertEqual(sim.automation_paused({'automation': {}}), False)
        serve._VILLAGE_PARENT_PAUSE = True
        try:
            self.assertEqual(sim.automation_paused(
                {'automation': {'mode': 'free'}}), True)
        finally:
            del serve._VILLAGE_PARENT_PAUSE
        self.assertEqual(sim.automation_paused({'automation': {}}), False)

    def test_village_parent_pause_blocks_assignment(self):
        with mock.patch.object(serve, 'credits_pause_active_any',
                               create=True, return_value=False):
            self.assertEqual(sim._credits_pause_blocks_assignment(), False)
        serve._VILLAGE_PARENT_PAUSE = True
        try:
            self.assertEqual(sim._credits_pause_blocks_assignment(), True)
        finally:
            del serve._VILLAGE_PARENT_PAUSE
        with mock.patch.object(serve, 'credits_pause_active_any',
                               create=True, return_value=False):
            self.assertEqual(sim._credits_pause_blocks_assignment(), False)


if __name__ == '__main__':
    unittest.main()
