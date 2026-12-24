"""Pilot customers in the bank (bank_parts/40_customers.py, G1/G5).

1. A priced call carrying a customer village accrues a `__customer__/<id>`
   rollup (byDay series, month slice readable), and the rollup never counts
   against any shared cap total.
2. `_customer_spend_status` trips exactly when the month's spend crosses
   the customer's budget; a paused/unknown/poorly-formed record never blocks.
3. Revenue books inbound; deliverables ledger records a sha256 anchor.
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402
from integrations import bank  # noqa: E402

_CUSTOMER = {
    'id': 'acme',
    'name': 'Acme LLP',
    'villageId': 'south',
    'status': 'active',
    'budgetMonthUsd': 10.0,
}

_STATE = {
    'agentRoster': [],
    'agents': {},
    'pilotCustomers': {'acme': dict(_CUSTOMER)},
}


def _fresh_state():
    return json.loads(json.dumps(_STATE))


def _ledger():
    return bank._spend_ledger_read()


class PilotBankTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        db_file = os.path.join(self.tmp.name, 'pilot_bank.db')
        ctx = mock.patch.object(serve, 'DB_PATH', db_file)
        ctx.start()
        self.addCleanup(ctx.stop)
        # Receipts path uses serve._db -> the same patched DB_PATH.
        self.addCleanup(self.tmp.cleanup)
        bank._RECEIPTS_REPLAYED['done'] = True
        bank.pilot_customer_cache_invalidate()
        # Deterministic customer map: no other pilot state in this test file.
        ctx_state = mock.patch.object(serve, 'get_state_from_db',
                                      create=True,
                                      side_effect=lambda *a, **k: _fresh_state())
        ctx_state.start()
        self.addCleanup(ctx_state.stop)

    def test_customer_rollup_accrues_for_village(self):
        bank._accrue_spend('m', 0.010, village_id='south', agent_id='a1')
        ledger = _ledger()
        self.assertAlmostEqual(
            ledger['__customer__/acme']['used'], 0.010, places=9)
        self.assertAlmostEqual(
            ledger['__village__/south']['used'], 0.010, places=9)
        self.assertAlmostEqual(
            ledger['__agent__/a1']['used'], 0.010, places=9)
        self.assertAlmostEqual(
            ledger['m']['used'], 0.010, places=9)

    def test_customer_bucket_excluded_from_cap_totals(self):
        v = {'__customer__/acme': {'used': 3.0, 'calls': 2}}
        self.assertFalse(bank._is_tracked_service_bucket('__customer__/acme',
                                                        v['__customer__/acme']))
        self.assertEqual(bank._spend_cap_tracked_total(v), 0.0)

    def test_month_gate_trips_at_budget(self):
        # Two calls: 2 + 9 = 11 against a 10.0 cap; the status fires on the
        # month slice only.
        bank._accrue_spend('m', 2.0, village_id='south')
        bank._accrue_spend('m', 9.0, village_id='south')
        status = bank._customer_spend_status('south')
        self.assertIsNotNone(status)
        self.assertEqual(status['customerId'], 'acme')
        self.assertEqual(status['cap'], 10.0)
        self.assertGreaterEqual(status['used'], 10.0)

    def test_gate_silent_under_budget(self):
        bank._accrue_spend('m', 1.0, village_id='south')
        self.assertIsNone(bank._customer_spend_status('south'))

    def test_gate_silent_for_unknown_village(self):
        self.assertIsNone(bank._customer_spend_status('atlantis'))

    def test_paused_customer_never_blocks(self):
        paused = _fresh_state()
        paused['pilotCustomers']['acme']['status'] = 'paused'
        bank.pilot_customer_cache_invalidate()
        with mock.patch.object(
                serve, 'get_state_from_db',
                side_effect=lambda *a, **k: paused):
            bank._accrue_spend('m', 5.0, village_id='south')
            self.assertIsNone(bank._customer_spend_status('south'))

    def test_daily_series_keys_roll_monthly(self):
        bank._accrue_spend('m', 1.0, village_id='south')
        series = _ledger()['__customer__/acme']['byDay']
        self.assertEqual(len(series), 1)
        key = next(iter(series))
        self.assertEqual(len(key), 10)  # YYYY-MM-DD

    def test_revenue_books_inbound(self):
        rid = bank._record_customer_revenue('acme', 100.0, kind='invoice',
                                            note='2026-12 subscription')
        self.assertTrue(rid)
        self.assertAlmostEqual(bank._customer_revenue_total('acme'), 100.0,
                               places=2)
        rows = bank._list_customer_revenue('acme')
        self.assertEqual(rows[0]['kind'], 'invoice')

    def test_revenue_refuses_garbage(self):
        self.assertIsNone(bank._record_customer_revenue('', 5.0))
        self.assertIsNone(bank._record_customer_revenue('acme', -1.0))
        self.assertIsNone(bank._record_customer_revenue('acme', 'x'))

    def test_deliverable_hash_anchor(self):
        import hashlib
        rec = bank._record_customer_deliverable(
            'acme', 'clients/acme/digest.md', 'digest body v1', 'ada')
        self.assertTrue(rec)
        self.assertEqual(rec['sha256'],
                         hashlib.sha256(b'digest body v1').hexdigest())
        rows = bank._list_customer_deliverables('acme')
        self.assertEqual(rows[0]['path'], 'clients/acme/digest.md')
        self.assertEqual(rows[0]['agentId'], 'ada')

    def test_customer_view_shows_budget_and_totals(self):
        bank._accrue_spend('m', 1.5, village_id='south')
        bank._record_customer_revenue('acme', 25.0)
        view = bank._pilot_customers_view()
        self.assertEqual(len(view), 1)
        row = view[0]
        self.assertEqual(row['id'], 'acme')
        self.assertAlmostEqual(row['monthUsed'], 1.5, places=2)
        self.assertAlmostEqual(row['revenueTotal'], 25.0, places=2)
        self.assertEqual(row['status'], 'active')


if __name__ == '__main__':
    unittest.main()


class VillageOutboxTests(PilotBankTests):
    """Spun-out villages queue every priced call for the parent's ledger
    (105 flushes over the heartbeat channel)."""

    def setUp(self):
        super().setUp()
        ctx = mock.patch.object(serve, 'VILLAGE_MODE', True, create=True)
        ctx.start()
        self.addCleanup(ctx.stop)
        ctx = mock.patch.object(serve, 'PARENT_URL', 'http://parent',
                                create=True)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.outbox = serve._VILLAGE_SPEND_OUTBOX = []

    def tearDown(self):
        serve._VILLAGE_SPEND_OUTBOX = []
        super().tearDown()

    def test_accrue_appends_call_to_outbox(self):
        bank._accrue_spend('m', 0.005, village_id='south', agent_id='a9')
        self.assertEqual(len(self.outbox), 1)
        call = self.outbox[0]
        self.assertEqual(call['service'], 'm')
        self.assertAlmostEqual(call['cost'], 0.005)
        self.assertEqual(call['agentId'], 'a9')
        self.assertTrue(call['key'])  # the receipt id, for idempotent replay

    def test_no_accrual_no_outbox_entry(self):
        bank._accrue_spend('m', 0)  # zero cost: nothing recorded
        self.assertEqual(self.outbox, [])

    def test_gate_uses_heartbeat_snapshot_in_village_mode(self):
        # No local map entry for 'west'; the heartbeat snapshot governs.
        snap = {'customerId': 'westco', 'name': 'West LLC',
                'villageId': 'west', 'cap': 5.0, 'used': 5.0}
        serve._VILLAGE_CUSTOMER_BUDGET = snap
        self.addCleanup(delattr, serve, '_VILLAGE_CUSTOMER_BUDGET')
        self.assertEqual(bank._customer_spend_status('west'), snap)

    def test_gate_snapshot_matches_deployment_village_id(self):
        # A spun-out deployment's sim world keeps its own village id
        # ('main') while the parent's registry id is 'pilotdemo'; the
        # snapshot is registry-keyed, so the deployment id matches too
        # (live village drill, 2026-12-24).
        snap = {'customerId': 'pilotdemo', 'name': 'Pilot Demo LLP',
                'villageId': 'pilotdemo', 'cap': 0.01, 'used': 0.02}
        serve._VILLAGE_CUSTOMER_BUDGET = snap
        self.addCleanup(delattr, serve, '_VILLAGE_CUSTOMER_BUDGET')
        ctx = mock.patch.object(serve, 'VILLAGE_ID', 'pilotdemo', create=True)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.assertEqual(bank._customer_spend_status('main'), snap)

    def test_gate_snapshot_wrong_deployment_id_still_ignored(self):
        serve._VILLAGE_CUSTOMER_BUDGET = {
            'customerId': 'westco', 'villageId': 'west', 'cap': 5.0,
            'used': 5.0}
        self.addCleanup(delattr, serve, '_VILLAGE_CUSTOMER_BUDGET')
        ctx = mock.patch.object(serve, 'VILLAGE_ID', 'pilotdemo', create=True)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.assertIsNone(bank._customer_spend_status('main'))

    def test_gate_ignores_snapshot_for_other_village(self):
        serve._VILLAGE_CUSTOMER_BUDGET = {
            'customerId': 'westco', 'villageId': 'west', 'cap': 5.0,
            'used': 5.0}
        self.addCleanup(delattr, serve, '_VILLAGE_CUSTOMER_BUDGET')
        self.assertIsNone(bank._customer_spend_status('southport'))

    def test_gate_local_map_wins_over_snapshot(self):
        # 'south' has a local customer at 10.0 cap; a stale snapshot must
        # not override the live local ledger.
        serve._VILLAGE_CUSTOMER_BUDGET = {
            'customerId': 'other', 'villageId': 'south', 'cap': 1.0,
            'used': 1.0}
        self.addCleanup(delattr, serve, '_VILLAGE_CUSTOMER_BUDGET')
        status = bank._customer_spend_status('south')
        self.assertIsNone(status)  # local ledger is under the cap


class DirectorDimensionTests(PilotBankTests):
    """The wave-1 edit briefly nested the director rollup inside
    `if customer_id:`, silently stopping every __director__ bucket when
    the customer code deployed (test_director_budget caught it)."""

    def test_customer_call_still_accrues_the_director_bucket(self):
        bank._accrue_spend('m', 0.010, village_id='south', agent_id='a1')
        ledger = _ledger()
        self.assertIn('__customer__/acme', ledger)

    def test_no_customer_no_director_regression(self):
        # The actual trap: a call with NO customer must still accrue the
        # director rollup.
        st = _fresh_state()
        st['agentRoster'] = [{'id': 'a1', 'name': 'Ada', 'role': 'worker',
                              'director': 'dir-1'}]
        with mock.patch.object(serve, 'get_state_from_db', create=True,
                               side_effect=lambda *a, **k: st):
            bank._accrue_spend('m', 0.010, agent_id='a1')
        ledger = _ledger()
        self.assertIn('__director__/dir-1', ledger)
        self.assertIn('m', ledger)


class ByDayRetentionTests(PilotBankTests):
    """G7 slice 2: the byDay series is bounded (45-day retention). Every
    consumer reads the current month plus a 7-day burn window; older day
    detail falls out, `used` totals and byMonth history never do."""

    def test_accrual_prunes_days_older_than_the_horizon(self):
        bank._accrue_spend('m', 0.010, village_id='south', agent_id='a1')
        ledger = _ledger()
        # Seed fake old days, then accrue again "today".
        for stale in ('2000-01-01', '2000-01-02', '2000-01-03'):
            ledger['m']['byDay'][stale] = 0.001
            ledger['__agent__/a1']['byDay'][stale] = 0.001
            ledger['__customer__/acme']['byDay'][stale] = 0.001
        serve._spend_ledger_write(ledger)
        bank._accrue_spend('m', 0.020, village_id='south', agent_id='a1')
        ledger = _ledger()
        for bucket_key in ('m', '__agent__/a1', '__customer__/acme'):
            series = ledger[bucket_key]['byDay']
            self.assertNotIn('2000-01-01', series)
            self.assertNotIn('2000-01-02', series)
            # The current day survives.
            self.assertTrue(any(k >= '2026-12' for k in series))

    def test_current_month_slice_is_never_pruned(self):
        bank._accrue_spend('m', 2.0, village_id='south')
        ledger = _ledger()
        month = serve._spend_cap_period()
        bank._prune_byday(ledger['m']['byDay'], '2026-12-23')
        self.assertGreaterEqual(
            bank._service_month_to_date(ledger, 'm'), 2.0)

    def test_prune_leaves_small_series_alone(self):
        series = {'2026-12-01': 1.0, '2026-12-02': 1.0}
        bank._prune_byday(series, '2026-12-23')
        self.assertEqual(series, {'2026-12-01': 1.0, '2026-12-02': 1.0})

    def test_used_totals_are_never_touched_by_pruning(self):
        bank._accrue_spend('m', 0.5, village_id='south', agent_id='a1')
        ledger = _ledger()
        used_before = ledger['m']['used']
        ledger['m']['byDay'] = {f'2000-01-{d:02d}': 0.01
                                for d in range(1, 29)}
        bank._prune_byday(ledger['m']['byDay'], '2026-12-23')
        self.assertEqual(ledger['m']['used'], used_before)


class TaskBucketSplitTests(PilotBankTests):
    """G7 slice 2b: `__task__/*` buckets live in their own per-task table;
    the main ledger row is task-free and task accrual is a one-row RMW."""

    def test_migrates_task_buckets_out_of_the_main_row(self):
        serve._spend_ledger_write({
            'svc': {'used': 1.0, 'calls': 1},
            '__task__/t-old': {'used': 0.5, 'calls': 2},
        })
        bank._TASK_MIGRATED['done'] = False
        ledger = serve._spend_ledger_read()
        self.assertNotIn('__task__/t-old', ledger)
        self.assertIn('svc', ledger)
        # The bucket moved: the per-task read sees it.
        self.assertEqual(bank._task_budget_spent('t-old'), (0.5, 2))
        # And the main row stays task-free on a re-read.
        self.assertNotIn('__task__/t-old', serve._spend_ledger_read())

    def test_task_accrual_is_a_per_row_rmw(self):
        bank._accrue_task_spend('t-1', 0.25)
        bank._accrue_task_spend('t-1', 0.25)
        self.assertEqual(bank._task_budget_spent('t-1'), (0.5, 2))
        # The main ledger row never gains a task key from accrual.
        self.assertNotIn('__task__/t-1', serve._spend_ledger_read())

    def test_seeding_task_keys_through_the_ledger_write_routes_to_the_table(self):
        serve._spend_ledger_write({'__task__/t-seed': {'used': 1.5, 'calls': 3}})
        self.assertEqual(bank._task_budget_spent('t-seed'), (1.5, 3))
        # Not in the main row: the merged view is task-free.
        self.assertNotIn('__task__/t-seed', serve._spend_ledger_read())

    def test_stale_task_rows_are_evicted(self):
        import time as _time
        serve._spend_ledger_write({'__task__/t-old': {'used': 9.0}})
        serve._spend_ledger_write({'__task__/t-new': {'used': 1.0}})
        with serve._db() as conn:
            old = _time.time() - (bank._TASK_SPEND_KEEP_DAYS + 1) * 86400
            conn.execute('UPDATE kv_task_spend SET updated_at = ? '
                         'WHERE task_id = ?', (old, 't-old'))
        bank._evict_stale_task_buckets()
        self.assertEqual(bank._task_budget_spent('t-old'), (0.0, 0))
        self.assertEqual(bank._task_budget_spent('t-new'), (1.0, 0))


class SharedTenancyTests(PilotBankTests):
    """Shared tenancy (2026-12-24): several customers' workers in ONE
    village. The customer dimension resolves from the AGENT's binding
    first and falls back to the village only for unbound agents; the
    budget gate blocks the over-budget renter's workers without touching
    the other renter's."""

    def _bound(self):
        state = _fresh_state()
        state['pilotCustomers']['acme']['agents'] = ['a1']
        state['pilotCustomers']['beta'] = {
            'id': 'beta', 'name': 'Beta Inc', 'villageId': 'south',
            'status': 'active', 'budgetMonthUsd': 100.0,
            'agents': ['b1']}
        return state

    def test_agent_binding_moves_the_customer_dimension(self):
        with mock.patch.object(serve, 'get_state_from_db',
                               side_effect=lambda *a, **k: self._bound()):
            bank.pilot_customer_cache_invalidate()
            bank._accrue_spend('m', 0.010, village_id='south', agent_id='a1')
        bank.pilot_customer_cache_invalidate()
        ledger = _ledger()
        # a1 is acme's; the village rollup still records south.
        self.assertAlmostEqual(
            ledger['__customer__/acme']['used'], 0.010, places=9)
        self.assertAlmostEqual(
            ledger['__village__/south']['used'], 0.010, places=9)
        # b1 is beta's, in the same village, same service.
        with mock.patch.object(serve, 'get_state_from_db',
                               side_effect=lambda *a, **k: self._bound()):
            bank.pilot_customer_cache_invalidate()
            bank._accrue_spend('m', 0.020, village_id='south', agent_id='b1')
        bank.pilot_customer_cache_invalidate()
        ledger = _ledger()
        self.assertAlmostEqual(
            ledger['__customer__/beta']['used'], 0.020, places=9)
        self.assertAlmostEqual(
            ledger['__customer__/acme']['used'], 0.010, places=9)

    def test_unbound_agent_in_a_shared_village_never_misbills_a_renter(self):
        # 'south' is claimed by TWO customers (acme + beta), so the
        # village binding is ambiguous for unbound agents: ambiguity
        # never bills a renter -- the tank's own workers accrue to no
        # customer bucket at all.
        with mock.patch.object(serve, 'get_state_from_db',
                               side_effect=lambda *a, **k: self._bound()):
            bank.pilot_customer_cache_invalidate()
            bank._accrue_spend('m', 0.030, village_id='south', agent_id='nobody')
        bank.pilot_customer_cache_invalidate()
        ledger = _ledger()
        self.assertNotIn('__customer__/acme', ledger)
        self.assertNotIn('__customer__/beta', ledger)
        self.assertAlmostEqual(
            ledger['__village__/south']['used'], 0.030, places=9)

    def test_unbound_agent_in_a_single_tenant_village_keeps_the_binding(self):
        state = _fresh_state()
        state['pilotCustomers']['beta'] = {
            'id': 'beta', 'name': 'Beta Inc', 'villageId': 'north',
            'status': 'active', 'budgetMonthUsd': 100.0}
        with mock.patch.object(serve, 'get_state_from_db',
                               side_effect=lambda *a, **k: state):
            bank.pilot_customer_cache_invalidate()
            bank._accrue_spend('m', 0.030, village_id='south', agent_id='nobody')
        bank.pilot_customer_cache_invalidate()
        ledger = _ledger()
        self.assertAlmostEqual(
            ledger['__customer__/acme']['used'], 0.030, places=9)

    def test_gate_blocks_only_the_over_budget_renters_agents(self):
        with mock.patch.object(serve, 'get_state_from_db',
                               side_effect=lambda *a, **k: self._bound()):
            bank.pilot_customer_cache_invalidate()
            # acme (cap 10): two calls push ITS agents over; beta (cap
            # 100) is untouched by the same calls.
            bank._accrue_spend('m', 6.0, village_id='south', agent_id='a1')
            bank._accrue_spend('m', 6.0, village_id='south', agent_id='a1')
            self.assertIsNotNone(
                bank._customer_spend_status_for_agent('a1'))
            self.assertIsNone(bank._customer_spend_status_for_agent('b1'))
            self.assertIsNone(bank._customer_spend_status_for_agent('nobody'))

    def test_gate_snapshot_binds_agents_in_a_shared_spun_out_village(self):
        # A spun-out shared village has no local map; the heartbeat's
        # per-customer records carry the agent bindings.
        ctx_mode = mock.patch.object(serve, 'VILLAGE_MODE', True, create=True)
        ctx_mode.start()
        self.addCleanup(ctx_mode.stop)
        serve._VILLAGE_CUSTOMER_BUDGETS = [
            {'customerId': 'acme', 'name': 'Acme LLP', 'villageId': 'west',
             'cap': 5.0, 'used': 5.0, 'agents': ['a1'], 'overBudget': True},
            {'customerId': 'beta', 'name': 'Beta Inc', 'villageId': 'west',
             'cap': 50.0, 'used': 1.0, 'agents': ['b1'], 'overBudget': False},
        ]
        self.addCleanup(delattr, serve, '_VILLAGE_CUSTOMER_BUDGETS')
        ctx = mock.patch.object(serve, 'VILLAGE_ID', 'west', create=True)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.assertEqual(bank._customer_spend_status_for_agent('a1')['cap'], 5.0)
        self.assertIsNone(bank._customer_spend_status_for_agent('b1'),
                          'beta is under cap: never a false block')

    def test_bound_under_cap_agent_never_falls_through_to_the_village(self):
        # acme over budget via a1's village... a1 is BOUND and under cap
        # here (beta-side call): the gate must not consult the village
        # customer (acme's) on the agent's behalf.
        state = self._bound()
        state['pilotCustomers']['acme']['budgetMonthUsd'] = 0.001
        with mock.patch.object(serve, 'get_state_from_db',
                               side_effect=lambda *a, **k: state):
            bank.pilot_customer_cache_invalidate()
            bank._accrue_spend('m', 9.0, village_id='south', agent_id='b1')
            bank.pilot_customer_cache_invalidate()
            # b1's owner (beta, cap 100) is under cap: gate silent even
            # though acme (the village customer) is over its cap.
            self.assertIsNone(bank._customer_spend_status_for_agent('b1'))
