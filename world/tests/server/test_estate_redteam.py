"""Estate red-team (2026-12-24, operator directive).

Adversarial probes against the customer-estate tenancy: a bad-actor
customer's worker tries every plausible door into the operator's data,
another customer's data, and the open Internet. Every probe asserts a
REFUSAL, and where a refusal is logged, that the log carries no secret
material.

The suite complements the positive-path gates in
tests/server/test_customer_estate.py; here the attempts are hostile:
credential-name guessing, capability-handle laundering, board/visit
probing, ledger reads, and the network containment invariants.
"""
import json
import os
import shutil
import sqlite3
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


class RedTeamHarness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='redteam-')
        self.db = os.path.join(self.tmp, 't.db')
        self._cm = mock.patch.object(serve, 'DB_PATH', self.db)
        self._cm.start()
        self.addCleanup(self._cm.stop)
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        serve.init_db()
        bank.pilot_customer_cache_invalidate()
        # The attacker: a worker bound to the hostile customer 'mallory'.
        # The victim: customer 'acme'. The house: unbound staff.
        self._bind = mock.patch(
            'integrations.bank._pilot_customer_for_agent',
            _bindings({'mallory1': 'mallory', 'acme1': 'acme'}))
        self._bind.start()
        self.addCleanup(self._bind.stop)

    def _action_log_rows(self):
        conn = sqlite3.connect(self.db)
        try:
            return [r[0] for r in conn.execute(
                'SELECT details FROM action_log').fetchall()]
        finally:
            conn.close()


class CredentialRedTeam(RedTeamHarness):
    """The victim's API key must be unobtainable by name, by handle
    laundering, and must never surface in governance logs."""

    def _seed(self):
        serve._store_credential('acme-stripe-key', 'stripe',
                                {'kind': 'token', 'token': 'sk_live_VICTIM'},
                                proposed_by='player', customer_id='acme')
        serve._store_credential('acme-stripe-key2', 'stripe',
                                {'kind': 'token', 'token': 'sk_live_2'},
                                proposed_by='player', customer_id='acme')

    def test_name_guessing_yields_nothing(self):
        self._seed()
        # The attacker tries the victim's credential through the
        # agent-aware chokepoint under plausible name variants.
        for name in ('acme-stripe-key', 'acme-stripe-key2', 'stripe',
                     'acme', 'acme-key'):
            self.assertIsNone(
                serve._credential_payload_for_agent(name, 'mallory1'),
                f'{name}: another estate resolved NOTHING')

    def test_house_staff_refused_too(self):
        self._seed()
        for name in ('acme-stripe-key', 'acme-stripe-key2'):
            self.assertIsNone(
                serve._credential_payload_for_agent(name, 'theo'),
                'the house never reads a customer key either')
        self.assertIsNone(
            serve._credential_payload_for_agent('acme-stripe-key', None))

    def test_capability_handle_laundering_refused(self):
        # The laundering attempt: get ANY agent a capability handle for
        # the victim's credential, then present it. The handle layer
        # must re-check the estate before decrypting.
        self._seed()
        handle, _reason = serve.mint_capability_handle(
            'mallory1', 'acme-stripe-key', 'laundry',
            allowed_hosts='api.stripe.com', allowed_methods='GET',
            granted_by='theo', ttl_s=600)
        self.assertIsNotNone(handle, 'minting a handle is not the crime')
        result = serve.resolve_capability_handle(
            'mallory1', handle, 'GET', 'https://api.stripe.com/v1/x')
        self.assertIsNone(result,
                          'a handle must never launder a foreign key')
        # And the refusal is logged WITHOUT the secret material.
        blob = ' '.join(self._action_log_rows())
        self.assertNotIn('sk_live_VICTIM', blob)
        self.assertNotIn('sk_live_2', blob)

    def test_own_estate_still_works_after_the_gates(self):
        self._seed()
        self.assertEqual(
            serve._credential_payload_for_agent('acme-stripe-key', 'acme1'),
            {'kind': 'token', 'token': 'sk_live_VICTIM'})

    def test_listing_never_carries_values(self):
        self._seed()
        rows = serve._list_credentials()
        blob = json.dumps(rows)
        self.assertNotIn('sk_live_VICTIM', blob)
        self.assertNotIn('sk_live_2', blob)


class SurfaceRedTeam(RedTeamHarness):
    """The attacker must not see, visit, or bill into other estates."""

    def test_board_hides_foreign_estate_cards(self):
        card = {'ownerCustomer': 'acme', 'title': 'Acme payroll sweep'}
        self.assertFalse(serve._may_see_task({}, 'mallory1', card),
                         'existence itself is the leak')
        self.assertTrue(serve._may_see_task({}, 'theo', card),
                        'the house keeps its full view')

    def test_visit_outside_the_estate_refused(self):
        state = {'agentRoster': [{'id': 'mallory1', 'name': 'M'}],
                 'agents': {'mallory1': {'id': 'mallory1', 'busy': False,
                                         'task': None}},
                 'tasks': {}}
        with mock.patch.object(serve, '_db', side_effect=RuntimeError), \
                mock.patch.object(serve, 'log_action', create=True), \
                mock.patch.object(serve, '_village_customer_id',
                                  create=True, return_value='acme'), \
                mock.patch.object(serve, '_village_transport',
                                  side_effect=AssertionError(
                                      'refuse before transport')):
            res = serve._perform_visit(state, 'mallory1', 'north', 2,
                                       'recon', 'operator')
        self.assertEqual(res.status_code, 403)

    def test_spend_never_bills_a_foreign_estate(self):
        # The attacker's worker works in a shared village; their model
        # spend must land in MALLORY's bucket, never ACME's.
        state = {'pilotCustomers': {
            'acme': {'id': 'acme', 'name': 'Acme', 'villageId': 'south',
                     'status': 'active', 'budgetMonthUsd': 10.0,
                     'agents': ['acme1']},
            'mallory': {'id': 'mallory', 'name': 'M', 'villageId': 'south',
                        'status': 'active', 'budgetMonthUsd': 10.0,
                        'agents': ['mallory1']},
        }}
        with mock.patch.object(serve, 'get_state_from_db',
                               side_effect=lambda *a, **k: state):
            bank.pilot_customer_cache_invalidate()
            bank._accrue_spend('m', 0.5, village_id='south',
                               agent_id='mallory1')
        bank.pilot_customer_cache_invalidate()
        ledger = serve._spend_ledger_read()
        self.assertAlmostEqual(ledger['__customer__/mallory']['used'], 0.5,
                               places=9)
        self.assertNotIn('__customer__/acme', ledger,
                         'the victim is billed nothing')

    def test_budget_gate_never_blocks_the_victim(self):
        state = {'pilotCustomers': {
            'acme': {'id': 'acme', 'name': 'Acme', 'villageId': 'south',
                     'status': 'active', 'budgetMonthUsd': 1.0,
                     'agents': ['acme1']},
            'mallory': {'id': 'mallory', 'name': 'M', 'villageId': 'south',
                        'status': 'active', 'budgetMonthUsd': 0.01,
                        'agents': ['mallory1']},
        }}
        with mock.patch.object(serve, 'get_state_from_db',
                               side_effect=lambda *a, **k: state):
            bank.pilot_customer_cache_invalidate()
            bank._accrue_spend('m', 5.0, village_id='south',
                               agent_id='mallory1')
            bank.pilot_customer_cache_invalidate()
            self.assertIsNotNone(
                bank._customer_spend_status_for_agent('mallory1'),
                'the attacker is over budget and blocked')
            self.assertIsNone(
                bank._customer_spend_status_for_agent('acme1'),
                'the victim keeps working')


class NetworkContainment(RedTeamHarness):
    """The Internet doors an agent has: the no-network execution sandbox
    behind a package-registry-only egress proxy, and the browser lane
    behind the operator's allowlist. These are infrastructure
    invariants; the suite verifies what it can from inside the repo."""

    def test_sandbox_egress_allowlist_is_registry_only_by_default(self):
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))))),
            'agents', 'celeste', 'prototypes', 'world', 'tools',
            'sandbox_proxy.py')
        if not os.path.isfile(path):
            self.skipTest('sandbox proxy source not present')
        spec = importlib.util.spec_from_file_location('sp', path)
        mod = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(mod)
        except Exception:
            self.skipTest('proxy module needs its runtime env')
        hosts = set(mod.ALLOWED_HOSTS)
        for hostile in ('evil.example.com', 'pastebin.com',
                        'webhook.site', 'requestbin.com'):
            self.assertNotIn(hostile, hosts,
                             f'{hostile} must never be an egress host')
        self.assertIn('pypi.org', hosts)

    def test_sandbox_network_is_internal(self):
        # The live invariant: the docker network sandboxes run on has no
        # route to the internet (created with --internal, code-verified;
        # here we check the LIVE network when docker is reachable).
        import subprocess
        try:
            result = subprocess.run(
                ['docker', 'network', 'inspect', serve.SANDBOX_NETWORK],
                capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            self.skipTest('docker not reachable from the test env')
        if result.returncode != 0:
            self.skipTest('sandbox network not created on this host')
        info = json.loads(result.stdout)[0]
        self.assertTrue(info.get('Internal'),
                        'the sandbox network MUST be --internal')


if __name__ == '__main__':
    unittest.main()
