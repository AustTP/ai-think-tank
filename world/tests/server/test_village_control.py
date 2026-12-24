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
import time
import urllib.request
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402
from integrations import bank as bank_mod  # noqa: E402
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
        self.assertEqual(resp, {'ok': True, 'enabled': True,
                                'customerBudget': None,
                                'customerBudgets': []})

    def test_reply_carries_enabled_false_when_disabled(self):
        self.conn.execute(
            'UPDATE villages_registry SET disabled = ?', ('1',))
        self.conn.commit()
        resp = asyncio.run(serve.village_heartbeat('south', _req({'ok': True})))
        self.assertEqual(resp, {'ok': True, 'enabled': False,
                                'customerBudget': None,
                                'customerBudgets': []})

    def test_reply_carries_customer_budget_status(self):
        with mock.patch.object(serve, '_customer_spend_status',
                               create=True,
                               return_value={'customerId': 'acme',
                                             'villageId': 'north',
                                             'cap': 5.0, 'used': 5.0}):
            resp = asyncio.run(serve.village_heartbeat(
                'north', _req({'ok': True})))
        self.assertEqual(resp['customerBudget']['customerId'], 'acme')

    def test_shared_village_heartbeat_carries_per_customer_agent_records(self):
        # Shared tenancy (2026-12-24): customers bound to the village's
        # agents ride the same heartbeat reply, each with its agents
        # list, so the spun-out village's agent-keyed gate can enforce
        # them. Single-tenant records (no agents list) stay out of the
        # list -- the village-level `customerBudget` covers those.
        state = {'pilotCustomers': {
            'acme': {'id': 'acme', 'name': 'Acme LLP', 'villageId': 'north',
                     'status': 'active', 'budgetMonthUsd': 5.0,
                     'agents': ['a1', 'a2']},
            'beta': {'id': 'beta', 'name': 'Beta Inc', 'villageId': 'north',
                     'status': 'active', 'budgetMonthUsd': 50.0,
                     'agents': ['b1']},
            'solo': {'id': 'solo', 'name': 'Solo Ltd', 'villageId': 'north',
                     'status': 'active', 'budgetMonthUsd': 5.0},
            'elsewhere': {'id': 'elsewhere', 'name': 'Other', 'villageId':
                          'faraway', 'status': 'active',
                          'budgetMonthUsd': 5.0, 'agents': ['z9']},
        }}
        # The bank's TTL cache is warm from other tests' state mocks.
        serve.pilot_customer_cache_invalidate()
        self.addCleanup(serve.pilot_customer_cache_invalidate)
        with mock.patch.object(serve, 'get_state_from_db', create=True,
                               side_effect=lambda *a, **k: state), \
             mock.patch.object(serve, '_spend_ledger_read', create=True,
                               return_value={}), \
             mock.patch.object(serve, '_customer_spend_status',
                               create=True, return_value=None):
            resp = asyncio.run(serve.village_heartbeat(
                'north', _req({'ok': True})))
        by_id = {b['customerId']: b for b in resp['customerBudgets']}
        self.assertEqual(sorted(by_id), ['acme', 'beta'])
        self.assertEqual(by_id['acme']['agents'], ['a1', 'a2'])
        self.assertEqual(by_id['beta']['cap'], 50.0)
        self.assertFalse(by_id['acme']['overBudget'])
        self.assertNotIn('solo', by_id, 'no agents binding: village-level')
        self.assertNotIn('elsewhere', by_id, 'other village: not ours')

    def test_reply_budget_failure_never_breaks_the_beat(self):
        with mock.patch.object(serve, '_customer_spend_status',
                               create=True,
                               side_effect=RuntimeError('boom')):
            resp = asyncio.run(serve.village_heartbeat(
                'north', _req({'ok': True})))
        self.assertEqual(resp, {'ok': True, 'enabled': True,
                                'customerBudget': None,
                                'customerBudgets': []})

    def test_heartbeat_stores_the_work_manifest(self):
        # 2026-12-24, the cross-village who-is-on-what feed: work rows
        # ride the same beat as the agents directory and are replaced
        # wholesale (snapshot semantics).
        body = {'ok': True, 'openTasks': 3, 'queued': 1, 'alerts24h': 0,
                'agents': [{'id': 'ben', 'name': 'Ben', 'role': 'Engineer',
                            'room': 'observatory'}],
                'work': [
                    {'agentId': 'ben', 'taskId': 't1', 'title': 'Fix the pump',
                     'taskType': 'report', 'status': 'working',
                     'startedAtMs': 1000},
                    {'agentId': 'zoe', 'taskId': 't2', 'title': 'Review',
                     'taskType': 'report', 'status': 'needs_review',
                     'startedAtMs': None},
                    {'garbage': True},
                    {'agentId': 'x', 'taskId': ''},
                ]}
        asyncio.run(serve.village_heartbeat('north', _req(body)))
        with serve._db() as conn:
            rows = {(r[0], r[1], r[2], r[3], r[4])
                    for r in conn.execute(
                        'SELECT agent_id, task_id, title, task_type, status'
                        ' FROM villages_work WHERE village_id = ?',
                        ('north',)).fetchall()}
        self.assertEqual(rows, {('ben', 't1', 'Fix the pump', 'report',
                                 'working'),
                                ('zoe', 't2', 'Review', 'report',
                                 'needs_review')})

    def test_next_beat_replaces_the_work_snapshot(self):
        asyncio.run(serve.village_heartbeat('north', _req(
            {'ok': True, 'work': [{'agentId': 'ben', 'taskId': 't1',
                                   'title': 'A', 'taskType': 'code',
                                   'status': 'working',
                                   'startedAtMs': 1}]})))
        asyncio.run(serve.village_heartbeat('north', _req(
            {'ok': True, 'work': [{'agentId': 'zoe', 'taskId': 't9',
                                   'title': 'B', 'taskType': 'code',
                                   'status': 'working',
                                   'startedAtMs': 2}]})))
        with serve._db() as conn:
            rows = [r[0] for r in conn.execute(
                'SELECT task_id FROM villages_work WHERE village_id = ?',
                ('north',)).fetchall()]
        self.assertEqual(rows, ['t9'], 'stale rows never survive a beat')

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


class SpendOutboxTests(_DbHarness):
    def _outbox(self, *calls):
        serve._VILLAGE_SPEND_OUTBOX = list(calls)
        self.addCleanup(setattr, serve, '_VILLAGE_SPEND_OUTBOX', [])
        return serve._VILLAGE_SPEND_OUTBOX

    def test_flush_posts_batch_and_empties_outbox(self):
        outbox = self._outbox({'service': 'm', 'cost': 0.01, 'agentId': 'a1',
                               'key': 'r1'})
        posted = {}

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def _fake_urlopen(req, timeout=10):
            posted['url'] = req.full_url
            posted['payload'] = json.loads(req.data)
            posted['token'] = req.get_header('X-parent-token')
            return _Resp()

        with mock.patch.object(serve, 'VILLAGE_ID', 'north', create=True), \
                mock.patch.object(serve, 'PARENT_URL', 'http://p',
                                  create=True), \
                mock.patch.object(serve, 'urllib', create=True) as urlmod:
            urlmod.request.urlopen = mock.MagicMock(
                side_effect=_fake_urlopen)
            urlmod.request.Request = urllib.request.Request
            n = serve._village_flush_spend_outbox('tok')
        self.assertEqual(n, 1)
        self.assertTrue(posted['url'].endswith('/api/villages/north/spend'))
        self.assertEqual(posted['payload']['calls'][0]['key'], 'r1')
        self.assertEqual(posted['token'], 'tok')
        self.assertEqual(outbox, [])

    def test_flush_failure_refills_outbox_in_order(self):
        outbox = self._outbox({'service': 'm', 'cost': 0.01, 'key': 'r1'},
                              {'service': 'n', 'cost': 0.02, 'key': 'r2'})

        def _boom(req, timeout=10):
            raise OSError('parent down')

        with mock.patch.object(serve, 'VILLAGE_ID', 'north', create=True), \
                mock.patch.object(serve, 'PARENT_URL', 'http://p',
                                  create=True), \
                mock.patch.object(serve, 'urllib', create=True) as urlmod:
            urlmod.request.urlopen = mock.MagicMock(side_effect=_boom)
            urlmod.request.Request = urllib.request.Request
            n = serve._village_flush_spend_outbox('tok')
        self.assertEqual(n, 0)
        self.assertEqual([c['key'] for c in outbox], ['r1', 'r2'])

    def test_flush_empty_outbox_is_a_noop(self):
        self._outbox()
        self.assertEqual(serve._village_flush_spend_outbox('tok'), 0)


class VillageSpendEndpointTests(_DbHarness):
    def _call(self, body, headers=None):
        return asyncio.run(serve.village_spend_receipt(
            'north', _req(body, headers=headers)))

    def test_requires_parent_token(self):
        with mock.patch.object(serve, '_parent_token_ok', create=True,
                               return_value=False):
            resp = self._call({'calls': [{'service': 'm', 'cost': 0.01}]})
        self.assertEqual(resp.status_code, 401)

    def test_unknown_village_404(self):
        with mock.patch.object(serve, '_parent_token_ok', create=True,
                               return_value=True), \
                mock.patch.object(serve, '_village_known', create=True,
                                  return_value=False):
            resp = self._call({'calls': [{'service': 'm', 'cost': 0.01}]})
        self.assertEqual(resp.status_code, 404)

    def test_records_idempotent_receipts_and_warms_replay(self):
        recorded = []
        warmed = []
        with mock.patch.object(serve, '_parent_token_ok', create=True,
                               return_value=True), \
                mock.patch.object(serve, '_village_known', create=True,
                                  return_value=True), \
                mock.patch.object(serve, '_record_usage_receipt',
                                  create=True,
                                  side_effect=lambda service, cost, **kw:
                                  recorded.append((service, cost, kw))
                                  or 'rid'), \
                mock.patch.object(bank_mod, '_replay_usage_receipts',
                                  side_effect=lambda: warmed.append(1)):
            resp = self._call({'calls': [
                {'service': 'm', 'cost': 0.01, 'agentId': 'a1',
                 'key': 'r1'},
                {'service': 'n', 'cost': 0.02}]})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(json.loads(resp.body)['recorded'], 2)
        self.assertEqual(recorded[0][2]['village_id'], 'north')
        self.assertEqual(recorded[0][2]['agent_id'], 'a1')
        self.assertEqual(recorded[0][2]['idempotency_key'],
                         'village:north:r1')
        self.assertEqual(warmed, [1])

    def test_malformed_and_out_of_range_calls_skipped(self):
        recorded = []
        with mock.patch.object(serve, '_parent_token_ok', create=True,
                               return_value=True), \
                mock.patch.object(serve, '_village_known', create=True,
                                  return_value=True), \
                mock.patch.object(serve, '_record_usage_receipt',
                                  create=True,
                                  side_effect=lambda service, cost, **kw:
                                  recorded.append(1) or 'rid'):
            resp = self._call({'calls': [
                {'service': 'm', 'cost': 'oops'},
                {'service': 'm', 'cost': -1},
                {'service': 'm', 'cost': 5_000},
                {'service': '', 'cost': 1},
                'not-a-dict',
                {'service': 'ok', 'cost': 0.01}]})
        self.assertEqual(json.loads(resp.body)['recorded'], 1)
        self.assertEqual(len(recorded), 1)

    def test_empty_calls_list_400(self):
        with mock.patch.object(serve, '_parent_token_ok', create=True,
                               return_value=True), \
                mock.patch.object(serve, '_village_known', create=True,
                                  return_value=True):
            resp = self._call({'calls': []})
        self.assertEqual(resp.status_code, 400)


class FleetWorkView(unittest.TestCase):
    """GET /api/ops/fleet/work: the operator's cross-village
    who-is-on-what view (2026-12-24), built from the heartbeat-carried
    snapshots. Operator-facing only."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db_file = os.path.join(self.tmp.name, 'fleet-work.db')
        self._patches = [
            mock.patch.object(serve, 'DB_PATH', db_file),
            mock.patch.object(serve, 'verify_session', create=True,
                              return_value=True),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)
        serve._ensure_village_registry_table()
        with serve._db() as conn:
            conn.execute(
                'CREATE TABLE IF NOT EXISTS villages_work ('
                ' village_id TEXT NOT NULL, agent_id TEXT NOT NULL,'
                ' task_id TEXT NOT NULL, title TEXT, task_type TEXT,'
                ' status TEXT, started_at_ms REAL, updated_at REAL,'
                ' PRIMARY KEY (village_id, agent_id, task_id))')
            conn.execute(
                'INSERT OR REPLACE INTO villages_registry'
                ' (id, name, api_base, created_at, last_heartbeat_at,'
                ' last_status, launchd_label, db_url, disabled)'
                " VALUES ('north', 'North', 'http://x/north', 1, ?, '{}',"
                " NULL, NULL, '0')", (time.time(),))
            conn.execute(
                'INSERT OR REPLACE INTO villages_registry'
                ' (id, name, api_base, created_at, last_heartbeat_at,'
                ' last_status, launchd_label, db_url, disabled)'
                " VALUES ('south', 'South', 'http://x/south', 1, NULL,"
                " '{}', NULL, NULL, '0')")
            conn.execute(
                'INSERT INTO villages_work (village_id, agent_id, task_id,'
                ' title, task_type, status, started_at_ms, updated_at)'
                " VALUES ('north', 'ben', 't1', 'Fix the pump', 'report',"
                " 'working', 1000, ?)", (time.time() - 5,))

    def test_view_reports_active_work_and_staleness(self):
        resp = asyncio.run(serve.ops_fleet_work_view(_FakeRequest()))
        data = json.loads(resp.body)
        by_id = {v['villageId']: v for v in data['villages']}
        self.assertFalse(by_id['north']['stale'])
        self.assertEqual(len(by_id['north']['activeWork']), 1)
        row = by_id['north']['activeWork'][0]
        self.assertEqual((row['agentId'], row['taskId'],
                          row['title'], row['status']),
                         ('ben', 't1', 'Fix the pump', 'working'))
        # South has never heartbeated: stale with no rows, never "idle".
        self.assertTrue(by_id['south']['stale'])
        self.assertEqual(by_id['south']['activeWork'], [])

    def test_view_requires_operator_session(self):
        with mock.patch.object(serve, 'verify_session', create=True,
                               return_value=False):
            resp = asyncio.run(serve.ops_fleet_work_view(_FakeRequest()))
        self.assertEqual(resp.status_code, 401)
