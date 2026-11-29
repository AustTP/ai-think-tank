"""Outcome metrics tests (coherence Priority 5): the readout is computed
from already-recorded data, missing metrics stay honestly 'unavailable',
and the route-shadow agreement rate (the promotion signal for the foundry
net) is counted from action_log. Hermetic: ledger + spend + DB seams
patched in-memory."""

import json
import os
import sys
import time
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402
import core.evidence as evidence  # noqa: E402
import core.epistemics as epistemics  # noqa: E402


class _FakeConn:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, _sql, _params=None):
        return self

    def fetchall(self):
        return list(self._rows)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _seed_and_patch(shadow_rows=(), spend=None, archived=None):
    """Patch every seam FIRST (in-memory ledger), then seed through the
    real APIs. Ordering matters: seeding through the live DB seam would
    pollute across tests (the ledger dedupes by text and its kv row
    persists), so each test would see the previous test's validations."""
    stores = {'ledger': {}, 'evidence': {}, 'coverage': {}}
    patchers = [
        unittest.mock.patch('core.epistemics._ledger_read',
                            lambda: stores['ledger']),
        unittest.mock.patch('core.epistemics._ledger_write',
                            lambda blob: stores.__setitem__('ledger', blob)),
        unittest.mock.patch('core.evidence._evidence_read',
                            lambda: stores['evidence']),
        unittest.mock.patch('core.evidence._evidence_write',
                            lambda rows: stores.__setitem__(
                                'evidence', rows)),
        unittest.mock.patch('core.evidence._coverage_read',
                            lambda: stores['coverage']),
        unittest.mock.patch('core.evidence._coverage_write',
                            lambda rows: stores.__setitem__(
                                'coverage', rows)),
        unittest.mock.patch('core.evidence.append_audit',
                            return_value=None),
        unittest.mock.patch('serve._db',
                            return_value=_FakeConn(shadow_rows)),
        unittest.mock.patch('serve._spend_ledger_read',
                            return_value=spend or {}),
        unittest.mock.patch('serve._archived_tasks',
                            return_value=archived or {}),
    ]
    for p in patchers:
        p.start()
    item = epistemics.record_assertion('The bus route 11 runs on Sundays',
                                       actor='ada')
    claim = evidence.record_source_claim(
        {'source_url': 'https://transit.example/11',
         'claim': 'Schedule shows Sunday service'}, actor='ada')
    v = epistemics.propose_validation(item['id'], 'check the schedule',
                                      actor='ada')
    epistemics.start_validation(v['id'], cost_ok=True, actor='ada')
    epistemics.complete_validation(v['id'], 'Sunday service confirmed',
                                   claim_id=claim['id'], actor='ben')
    epistemics.review_validation(v['id'], True, reviewer='cid')
    epistemics.record_unknown('Is route 22 ADA compliant?', actor='eli')
    return patchers


class OutcomeMetrics(unittest.TestCase):
    def test_review_gate_rates_and_unavailable_honesty(self):
        patchers = _seed_and_patch()
        try:
            out = serve._outcome_metrics()
            m = out['metrics']
            self.assertEqual(m['knowledge']['establishedCount'], 1)
            self.assertEqual(m['validation']['reviewGateRate'], 1.0)
            self.assertEqual(m['validation']['byStatus'].get('reviewed'), 1)
            # The three not-yet-derivable metrics are named, not faked.
            names = {u['metric'] for u in m['unavailable']}
            self.assertEqual(names, {'taskReopenRate', 'duplicateWorkRate',
                                     'humanAcceptanceRate'})
        finally:
            for p in patchers:
                p.stop()

    def test_shadow_agreement_counted_from_action_log(self):
        rows = [
            (json.dumps({'agree': True, 'liveLane': 'story',
                         'netLane': 'story'}),),
            (json.dumps({'agree': False, 'liveLane': 'ask',
                         'netLane': 'story'}),),
            (json.dumps({'agree': True, 'liveLane': 'spike',
                         'netLane': 'spike'}),),
        ]
        patchers = _seed_and_patch(shadow_rows=rows)
        try:
            out = serve._outcome_metrics()
            self.assertEqual(out['metrics']['routingShadow'],
                             {'shadowRows': 3, 'agree': 2,
                              'agreeRate': 0.667})
        finally:
            for p in patchers:
                p.stop()

    def test_no_shadow_rows_reported_as_unknown_not_zero(self):
        patchers = _seed_and_patch(shadow_rows=[])
        try:
            out = serve._outcome_metrics()
            self.assertEqual(out['metrics']['routingShadow'],
                             {'shadowRows': 0, 'agreeRate': None})
        finally:
            for p in patchers:
                p.stop()

    def test_spend_totals_from_the_ledger(self):
        patchers = _seed_and_patch(spend={
            'task:t-1': {'used': 0.125, 'calls': 3},
            'task:t-2': {'used': 0.375, 'calls': 7},
        })
        try:
            out = serve._outcome_metrics()
            self.assertEqual(out['metrics']['spend']['trackedSpendUsd'], 0.5)
            self.assertEqual(out['metrics']['spend']['pricedCalls'], 10)
        finally:
            for p in patchers:
                p.stop()


class ProductionTrustMap(unittest.TestCase):
    """The factory readout: per class, accept rate, cost per accepted
    result, and same-root reissue count, from archive + spend data."""

    def _seed(self, tasks, spend):
        patchers = _seed_and_patch(archived=tasks, spend=spend)
        try:
            out = serve._outcome_metrics()
            return out['metrics']['production']
        finally:
            for p in patchers:
                p.stop()

    def test_accept_rate_and_cost_per_accepted(self):
        now = int(time.time() * 1000)
        tasks = {
            't1': {'id': 't1', 'title': 'Ship the quarterly report',
                   'taskType': 'report', 'deliverable': 'report',
                   'status': 'done', 'createdAt': now - 3600_000},
            't2': {'id': 't2', 'title': 'Draft the retro',
                   'taskType': 'task', 'status': 'failed',
                   'createdAt': now - 7200_000},
        }
        spend = {'__task__/t1': {'used': 0.4, 'calls': 5},
                 '__task__/t2': {'used': 0.2, 'calls': 3}}
        prod = self._seed(tasks, spend)
        report = prod['classes']['report']
        self.assertEqual(report['attempts'], 1)
        self.assertEqual(report['accepted'], 1)
        self.assertEqual(report['acceptRate'], 1.0)
        self.assertEqual(report['spendPerAcceptedUsd'], 0.4)
        other = prod['classes']['task']
        self.assertEqual(other['acceptRate'], 0.0)
        self.assertIsNone(other['spendPerAcceptedUsd'])

    def test_repair_chain_counts_one_root_reissued(self):
        now = int(time.time() * 1000)
        tasks = {
            't1': {'id': 't1', 'title': 'Design the fix for the CI failure',
                   'taskType': 'code', 'status': 'done',
                   'createdAt': now - 3600_000},
            't2': {'id': 't2', 'title': 'Fix: Design the fix for the CI '
                                        'failure',
                   'taskType': 'code', 'status': 'failed',
                   'createdAt': now - 1800_000},
            't3': {'id': 't3', 'title': 'Fix: Design the fix for the CI '
                                        'failure',
                   'taskType': 'code', 'status': 'failed',
                   'createdAt': now - 900_000},
        }
        prod = self._seed(tasks, {})
        repair = prod['classes']['repair']
        self.assertEqual(repair['attempts'], 2)
        self.assertEqual(repair['accepted'], 0)
        self.assertEqual(repair['reissueExtras'], 1)
        self.assertEqual(repair['acceptRate'], 0.0)
        self.assertEqual(prod['classes']['code']['attempts'], 1)
        self.assertEqual(prod['classes']['code']['accepted'], 1)

    def test_cancelled_and_old_rows_excluded(self):
        now = int(time.time() * 1000)
        tasks = {
            't1': {'id': 't1', 'title': 'old work', 'taskType': 'code',
                   'status': 'done',
                   'createdAt': now - 10 * 24 * 3600_000},
            't2': {'id': 't2', 'title': 'cancelled work',
                   'taskType': 'code', 'status': 'cancelled',
                   'createdAt': now - 3600_000},
        }
        prod = self._seed(tasks, {})
        self.assertEqual(prod['classes'], {})

    def test_honesty_metadata_present(self):
        prod = self._seed({}, {})
        self.assertEqual(prod['windowDays'], 7)
        self.assertEqual(prod['sampledRows'], 0)
        self.assertTrue(prod['limitations'])


class VerifierMeasurements(unittest.TestCase):
    def _seed(self, tasks, lane_rows=()):
        patchers = _seed_and_patch(shadow_rows=lane_rows, archived=tasks)
        try:
            out = serve._outcome_metrics()
            return out['metrics']['verifier']
        finally:
            for p in patchers:
                p.stop()

    def test_review_outcome_split(self):
        now = int(time.time() * 1000)
        tasks = {
            'r1': {'id': 'r1', 'taskType': 'review',
                   'title': 'Review: story A', 'status': 'done',
                   'note': 'Filed a review on "story A" (text + visual), '
                           'nothing actionable found',
                   'createdAt': now - 3600_000},
            'r2': {'id': 'r2', 'taskType': 'review',
                   'title': 'Review: story B', 'status': 'done',
                   'note': 'Filed a review on "story B" (text + visual), '
                           'queued a fix',
                   'createdAt': now - 7200_000},
        }
        verifier = self._seed(tasks)
        self.assertEqual(verifier['reviews']['clean'], 1)
        self.assertEqual(verifier['reviews']['sentBack'], 1)
        self.assertEqual(verifier['reviews']['sentBackRate'], 0.5)

    def test_frozen_gates_counted(self):
        now = int(time.time() * 1000)
        tasks = {
            'f1': {'id': 'f1', 'taskType': 'code', 'title': 'story C',
                   'status': 'failed',
                   'failNote': 'frozen after 3 infrastructure-failure '
                               'retries: timeouts',
                   'createdAt': now - 3600_000},
        }
        verifier = self._seed(tasks)
        self.assertEqual(verifier['gatesFrozen'], 1)

    def test_change_lane_counts_defensive(self):
        verifier = self._seed({}, lane_rows=())
        self.assertEqual(verifier['changeLaneByAction'], {})


class EndpointGate(unittest.TestCase):
    def test_metrics_requires_operator(self):
        from starlette.testclient import TestClient
        response = TestClient(serve.app).get('/api/outcome-metrics')
        self.assertEqual(response.status_code, 401)


if __name__ == '__main__':
    unittest.main()
