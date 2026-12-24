"""Customer estate tenancy (2026-12-24).

One customer may own MULTIPLE villages and workers; their estate is the
unit of access. Three gates tested here:
  1. The bank's village->customer map honors the customer record's
     villageIds list (a village claimed by two customers stays ambiguous
     for unbound agents; ambiguity never bills a renter).
  2. Customer-scoped credentials resolve only for that estate's agents;
     the tank's own unbound staff are refused (no one else, including
     the house). Tank-internal rows keep the legacy path.
  3. A bound agent can only VISIT villages inside their customer's
     estate; the tank's unbound staff visit anywhere.
"""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402
from integrations import bank  # noqa: E402


def _bindings(map_by_agent):
    return lambda aid: map_by_agent.get(aid)


def _estate_state():
    return {'pilotCustomers': {
        'acme': {'id': 'acme', 'name': 'Acme LLP', 'villageId': 'south',
                 'status': 'active', 'budgetMonthUsd': 10.0,
                 'villageIds': ['south', 'west']},
        'beta': {'id': 'beta', 'name': 'Beta Inc', 'villageId': 'north',
                 'status': 'active', 'budgetMonthUsd': 10.0},
    }}


class EstateBillingMap(unittest.TestCase):
    def test_village_ids_bind_each_village(self):
        with mock.patch.object(serve, 'get_state_from_db',
                               side_effect=lambda *a, **k: _estate_state()):
            bank.pilot_customer_cache_invalidate()
            self.assertEqual(bank._pilot_customer_for_village('south'),
                             'acme')
            self.assertEqual(bank._pilot_customer_for_village('west'),
                             'acme')
            self.assertEqual(bank._pilot_customer_for_village('north'),
                             'beta')

    def test_village_ids_two_claimants_stay_ambiguous(self):
        state = _estate_state()
        state['pilotCustomers']['beta']['villageIds'] = ['west']
        with mock.patch.object(serve, 'get_state_from_db',
                               side_effect=lambda *a, **k: state):
            bank.pilot_customer_cache_invalidate()
            self.assertIsNone(bank._pilot_customer_for_village('west'),
                              'two claimants: ambiguity never bills')


class CustomerCredentials(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='estate-creds-')
        self._cm = mock.patch.object(serve, 'DB_PATH',
                                     os.path.join(self.tmp, 't.db'))
        self._cm.start()
        self.addCleanup(self._cm.stop)
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        serve.init_db()
        bank.pilot_customer_cache_invalidate()

    def test_customer_scoped_credential_resolves_for_the_estate_only(self):
        serve._store_credential('acme-api-key', 'acme-api',
                                {'kind': 'token', 'token': 'sekrit'},
                                proposed_by='player', customer_id='acme')
        with mock.patch('integrations.bank._pilot_customer_for_agent',
                        _bindings({'a1': 'acme', 'b1': 'beta'})):
            self.assertEqual(
                serve._credential_payload_for_agent('acme-api-key', 'a1'),
                {'kind': 'token', 'token': 'sekrit'})
            self.assertIsNone(
                serve._credential_payload_for_agent('acme-api-key', 'b1'),
                'another customer: refused')
            self.assertIsNone(
                serve._credential_payload_for_agent('acme-api-key', 'theo'),
                'the tank own unbound staff: refused too')
        self.assertIsNone(
            serve._credential_payload_for_agent('acme-api-key', None))

    def test_tank_internal_credential_keeps_the_legacy_path(self):
        serve._store_credential('tank-rss-key', 'rss', 'rawtoken')
        self.assertEqual(
            serve._credential_payload_for_agent('tank-rss-key', 'anyone'),
            {'kind': 'token', 'token': 'rawtoken'})

    def test_revocation_bites_customer_credentials_too(self):
        serve._store_credential('acme-api-key', 'acme-api',
                                {'kind': 'token', 'token': 'sekrit'},
                                customer_id='acme')
        serve._store_credential('acme-api-key', 'acme-api',
                                {'kind': 'token', 'token': 'sekrit'},
                                status='revoked', customer_id='acme')
        with mock.patch('integrations.bank._pilot_customer_for_agent',
                        _bindings({'a1': 'acme'})):
            self.assertIsNone(
                serve._credential_payload_for_agent('acme-api-key', 'a1'))


class EstateVisits(unittest.TestCase):
    def _state(self, agent_id='a1'):
        return {'agentRoster': [{'id': agent_id, 'name': 'A1'}],
                'agents': {agent_id: {'id': agent_id, 'busy': False,
                                      'task': None}},
                'tasks': {}}

    def test_bound_agent_refused_outside_the_estate(self):
        state = self._state()
        with mock.patch.object(serve, '_db', side_effect=RuntimeError), \
                mock.patch.object(serve, 'log_action', create=True), \
                mock.patch('integrations.bank._pilot_customer_for_agent',
                           _bindings({'a1': 'acme'})), \
                mock.patch.object(serve, '_village_customer_id',
                                  create=True,
                                  return_value='beta'), \
                mock.patch.object(serve, '_village_transport',
                                  side_effect=AssertionError(
                                      'must refuse before transport')):
            res = serve._perform_visit(state, 'a1', 'north', 2, 'test',
                                       'operator')
        self.assertEqual(res.status_code, 403)

    def test_bound_agent_inside_the_estate_proceeds(self):
        state = self._state()
        with mock.patch('integrations.bank._pilot_customer_for_agent',
                        _bindings({'a1': 'acme'})), \
                mock.patch.object(serve, '_village_customer_id',
                                  create=True, return_value='acme'), \
                mock.patch.object(serve, '_village_transport',
                                  return_value=None):
            res = serve._perform_visit(state, 'a1', 'west', 2, 'test',
                                       'operator')
        # Past the estate gate: the transport refusal (409) is the next
        # gate, proving the visit proceeded that far.
        self.assertEqual(res.status_code, 409)

    def test_unbound_staff_visit_anywhere(self):
        state = self._state('theo')
        with mock.patch('integrations.bank._pilot_customer_for_agent',
                        _bindings({'a1': 'acme'})), \
                mock.patch.object(serve, '_village_transport',
                                  return_value=None):
            res = serve._perform_visit(state, 'theo', 'north', 2, 'test',
                                       'operator')
        self.assertEqual(res.status_code, 409)


if __name__ == '__main__':
    unittest.main()
