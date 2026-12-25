"""Shared tenancy: the owner-customer stamp survives the mint path
(2026-12-24).

queue_work resolves a card's owning customer from the assigned agent's
bank binding (a customer record's `agents` list) so the task-surface gate
can hide one renter's cards from another renter's workers. An explicit
stamp on the item wins; an unassigned card stays unowned (visible to
everyone, billable to no one)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))
import sim  # noqa: E402


class OwnerCustomerStamp(unittest.TestCase):
    def _state(self):
        return {'tasks': {}, 'workQueue': [], 'agents': {}, 'agentRoster': [],
                'issues': {}, 'teams': []}

    def test_assigned_bound_agent_stamps_the_owner(self):
        state = self._state()
        with mock.patch.object(
                sim, '_owner_customer_for_assignee',
                side_effect=lambda aid: 'acme' if aid == 'a1' else None):
            sim.queue_work(state, [{
                'title': 'Acme sweep batch 2',
                'room': 'observatory',
                'taskType': 'report',
                'assignedTo': 'a1',
            }])
        item = state['workQueue'][0]
        self.assertEqual(item.get('ownerCustomer'), 'acme')

    def test_explicit_stamp_wins_over_the_resolver(self):
        state = self._state()
        with mock.patch.object(
                sim, '_owner_customer_for_assignee', return_value='acme'):
            sim.queue_work(state, [{
                'title': 'Explicit collab card',
                'room': 'observatory',
                'ownerCustomer': 'beta',
            }])
        self.assertEqual(state['workQueue'][0].get('ownerCustomer'), 'beta')

    def test_unassigned_card_stays_unowned(self):
        state = self._state()
        with mock.patch.object(
                sim, '_owner_customer_for_assignee', return_value=None):
            sim.queue_work(state, [{
                'title': 'Wiki upkeep pass',
                'room': 'observatory',
            }])
        self.assertIsNone(state['workQueue'][0].get('ownerCustomer'))

    def test_resolver_failure_fails_open_to_unowned(self):
        state = self._state()
        # The resolver itself catches internally (import edge, bank edge):
        # a failing lookup just means no owner stamp, never a mint failure.
        with mock.patch.object(
                sim, '_owner_customer_for_assignee',
                side_effect=lambda aid: None):
            sim.queue_work(state, [{
                'title': 'Resolver edge card',
                'room': 'observatory',
                'assignedTo': 'a1',
            }])
        self.assertIsNone(state['workQueue'][0].get('ownerCustomer'))

    def test_resolver_maps_through_the_bank_binding(self):
        # The real resolver: the bank's agent->customer binding.
        from integrations import bank
        state = {'pilotCustomers': {
            'acme': {'id': 'acme', 'name': 'Acme', 'villageId': 'south',
                     'status': 'active', 'budgetMonthUsd': 10.0,
                     'agents': ['a1']},
        }}
        # The serve layer injects the resolver at boot (module boundary,
        # CI-checked); the test injects it the same way, bound to the
        # real bank binding.
        with mock.patch.object(sim, '_owner_customer_resolver',
                               create=True,
                               side_effect=bank._pilot_customer_for_agent), \
                mock.patch('serve.get_state_from_db',
                           create=True, side_effect=lambda *a, **k: state), \
                mock.patch('serve._db',
                           unittest.mock.MagicMock(side_effect=RuntimeError)):
            bank.pilot_customer_cache_invalidate()
            self.assertEqual(sim._owner_customer_for_assignee('a1'), 'acme')
            self.assertIsNone(sim._owner_customer_for_assignee('nobody'))
            self.assertIsNone(sim._owner_customer_for_assignee(None))


if __name__ == '__main__':
    unittest.main()
