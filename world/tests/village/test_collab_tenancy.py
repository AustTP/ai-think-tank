"""Shared tenancy slice 3: the cross-renter collaboration contract
(2026-12-24).

A collab card names every participating customer (`collabCustomers`).
Their workers SEE it (task-surface gate, tested in
test_client_clearances) and are ELIGIBLE to claim it; a different
renter's idle worker can neither see it nor be handed it -- the hard
eligibility gate makes the card WAIT rather than leak, the same contract
as the product-ownership pin. Cost stays per-agent (slice 1): a worker
borrowed onto another renter's collab card bills their own owner.

Hermetic: no live server, no DB writes outside temp dirs, no network.
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import sim  # noqa: E402
import serve  # noqa: E402


def _bindings(map_by_agent):
    return lambda aid: map_by_agent.get(aid)


class CollabClaimEligibility(unittest.TestCase):
    """_assign_due_item's hard tenancy gate on the candidate pool."""

    def setUp(self):
        import shutil
        import tempfile
        self.tmp = tempfile.mkdtemp(prefix='collab-tenancy-')
        self._cm = unittest.mock.patch.multiple(
            serve,
            DB_PATH=os.path.join(self.tmp, 'test.db'),
            THINK_TANK_DIR=self.tmp,
            AGENTS_DIR=os.path.join(self.tmp, 'agents'),
            LIBRARY_DIR=os.path.join(self.tmp, 'library'),
            PASSPORT_PATH=os.path.join(self.tmp, 'library', '.passport.json'),
        )
        self._cm.start()
        serve.init_db()
        self.addCleanup(self._cm.stop)
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _state(self):
        # Same small tank shape as test_bell_labs: two teams, idle
        # on-duty workers.
        return {
            'sim': {'owner': 'server'},
            'agentRoster': [
                {'id': 'theo', 'name': 'Theo', 'role': 'Admin', 'isAdmin': True},
                {'id': 'dev', 'name': 'Dev', 'role': 'Director', 'director': 'theo'},
                {'id': 'ben', 'name': 'Ben', 'role': 'Engineer', 'director': 'dev'},
                {'id': 'ada', 'name': 'Ada', 'role': 'Researcher', 'director': 'dev'},
                {'id': 'ops', 'name': 'Ops', 'role': 'Director', 'director': 'theo'},
                {'id': 'zoe', 'name': 'Zoe', 'role': 'Engineer', 'director': 'ops'},
            ],
            'teams': [
                {'id': 'dev', 'name': "Dev's Crew", 'directorId': 'dev',
                 'scrumMasterId': 'ada'},
                {'id': 'ops', 'name': 'Ops Squad', 'directorId': 'ops',
                 'scrumMasterId': 'zoe'},
            ],
            'agents': {
                aid: {'id': aid, 'x': 600, 'y': 340, 'busy': False,
                      'task': None, 'offDuty': False, 'name': aid.title()}
                for aid in ('theo', 'dev', 'ben', 'ada', 'ops', 'zoe')
            },
            'villages': [{'id': 'main', 'name': 'Main Village'}],
            'workQueue': [],
            'tasks': {},
            'backlogRequests': [],
            'researchTopics': [],
        }

    def _pick(self, **over):
        pick = {'title': 'Acme sweep batch 3', 'room': 'observatory',
                'taskType': 'report', 'deliverable': 'report',
                'notBefore': None, 'pair': False}
        pick.update(over)
        return pick

    def _assign(self, state, pick):
        grid, doors = sim._load_outdoor_geometry()
        return sim._assign_due_item(state, pick, True, grid, doors,
                                    1_000_000, task_id_holder=[0])

    def test_owner_only_card_eligible_pool_is_the_owner_and_staff(self):
        state = self._state()
        with mock.patch.object(sim, '_owner_customer_resolver',
                               create=True,
                               side_effect=_bindings(
                                   {'ben': 'acme', 'ada': 'acme',
                                    'zoe': 'gamma', 'dev': None,
                                    'ops': None, 'theo': None})):
            task = self._assign(state, self._pick(ownerCustomer='acme'))
        self.assertIsNotNone(task)
        self.assertIn(task['assignedTo'], ('ben', 'ada', 'dev', 'ops', 'theo'),
                      'a gamma-bound worker must never take an acme card')
        self.assertEqual(task['ownerCustomer'], 'acme')

    def test_other_renters_worker_never_gets_the_card(self):
        # EVERY candidate is bound to a non-participating customer: the
        # card WAITS (hard gate), it does not leak.
        state = self._state()
        with mock.patch.object(sim, '_owner_customer_resolver',
                               create=True,
                               side_effect=_bindings(
                                   {aid: 'gamma' for aid in
                                    ('theo', 'dev', 'ben', 'ada', 'ops',
                                     'zoe')})):
            pick = self._pick(ownerCustomer='acme')
            pick['issueKey'] = 'ACME-1'  # the wait contract returns _ASSIGN_WAIT
            res = self._assign(state, pick)
        self.assertIs(res, sim._ASSIGN_WAIT,
                      'no eligible candidate -> wait, never a leak')

    def test_collab_partner_is_eligible_to_claim(self):
        state = self._state()
        with mock.patch.object(sim, '_owner_customer_resolver',
                               create=True,
                               side_effect=_bindings(
                                   {'ben': 'gamma', 'ada': 'gamma',
                                    'zoe': 'beta', 'dev': None,
                                    'ops': None, 'theo': None})):
            task = self._assign(state, self._pick(
                ownerCustomer='acme', collabCustomers=['beta']))
        self.assertIsNotNone(task)
        self.assertIn(task['assignedTo'], ('ben', 'ada', 'zoe', 'dev',
                                           'ops', 'theo'))
        self.assertEqual(task['collabCustomers'], ['beta'])

    def test_collab_stamp_survives_the_queue_round_trip(self):
        state = self._state()
        with mock.patch.object(
                sim, '_owner_customer_for_assignee',
                side_effect=lambda aid: 'acme' if aid == 'a1' else None):
            sim.queue_work(state, [{
                'title': 'Joint sweep for Acme and Beta',
                'room': 'observatory',
                'ownerCustomer': 'acme',
                'collabCustomers': ['beta'],
            }])
        item = state['workQueue'][0]
        self.assertEqual(item.get('ownerCustomer'), 'acme')
        self.assertEqual(item.get('collabCustomers'), ['beta'])


if __name__ == '__main__':
    unittest.main()
