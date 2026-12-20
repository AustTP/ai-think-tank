"""Investigations HTTP surface (447): operator gating on every verb, the
thin index bindings over the epistemic ledger truth store, and the
conclusion discipline errors surfaced as 400/404."""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import core.investigations as investigations  # noqa: E402
import core.epistemics as epistemics  # noqa: E402
import core.evidence as evidence  # noqa: E402
import serve  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402


class InvestigationsApi(unittest.TestCase):
    def setUp(self):
        stores = {'investigations': {}, 'epistemic': {}, 'evidence': {},
                  'coverage': {}}
        patchers = [
            unittest.mock.patch('core.investigations._store_read',
                                lambda: stores['investigations']),
            unittest.mock.patch('core.investigations._store_write',
                                lambda blob: stores.__setitem__(
                                    'investigations', blob)),
            unittest.mock.patch('core.epistemics._ledger_read',
                                lambda: stores['epistemic']),
            unittest.mock.patch('core.epistemics._ledger_write',
                                lambda blob: stores.__setitem__(
                                    'epistemic', blob)),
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
            unittest.mock.patch.object(serve, 'verify_session',
                                       return_value=False),
            unittest.mock.patch.object(serve, 'log_action',
                                       lambda *a, **k: None),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(serve.app)

    def _gate(self, ok=True):
        # verify_session passes the require_login middleware; _operator_gate
        # passes the per-endpoint operator check.
        return unittest.mock.patch.multiple(
            serve,
            verify_session=lambda token: True,
            _operator_gate=(lambda request: (ok, 'nora' if ok else None)))


    def _validated_item(self, text='The pipeline is audited'):
        item = epistemics.record_assertion(text, actor='ada')
        claim = evidence.record_source_claim(
            {'source_url': f'https://x.example/{item["id"]}',
             'claim': f'Evidence for {text}'}, actor='ada')
        v = epistemics.propose_validation(item['id'], 'check it', actor='ada')
        epistemics.start_validation(v['id'], cost_ok=True, actor='ada')
        epistemics.complete_validation(v['id'], 'Confirmed',
                                       claim_id=claim['id'], actor='ben')
        epistemics.review_validation(v['id'], True, reviewer='cid')
        return item['id']

    def test_every_verb_is_operator_gated(self):
        with self._gate(ok=False):
            for method, path in (
                    ('get', '/api/investigations'),
                    ('get', '/api/investigations/x'),
                    ('post', '/api/investigations'),
                    ('patch', '/api/investigations/x'),
                    ('post', '/api/investigations/x/conclude')):
                if method == 'get':
                    r = getattr(self.client, method)(path)
                else:
                    r = getattr(self.client, method)(path, json={})
                self.assertEqual(r.status_code, 401, path)
                self.assertIn('operator only', r.json()['error'])

    def test_list_and_filters(self):
        with self._gate():
            self.assertEqual(
                self.client.get('/api/investigations').json(),
                {'ok': True, 'investigations': [], 'count': 0})
            out = investigations.create_investigation(
                'Q one', owner='nora', actor='nora')
            investigations.create_investigation(
                'Q two', owner='paz', actor='nora')
            investigations.update_investigation(
                out['id'], add_ledger_item_ids=(self._validated_item(),),
                actor='nora')
            concluded = investigations.conclude_investigation(
                out['id'], 'done', confidence='high', actor='nora')
            self.assertTrue(concluded.get('concluded'), concluded)
            r = self.client.get('/api/investigations')
            self.assertEqual(r.json()['count'], 2)
            r = self.client.get('/api/investigations',
                                params={'disposition': 'concluded'})
            self.assertEqual(r.json()['count'], 1)
            r = self.client.get('/api/investigations',
                                params={'owner': 'nora'})
            self.assertEqual(r.json()['count'], 1)

    def test_get_shapes(self):
        with self._gate():
            self.assertEqual(
                self.client.get('/api/investigations/nope').status_code, 404)
            case_id = investigations.create_investigation(
                'Q', actor='nora')['id']
            r = self.client.get(f'/api/investigations/{case_id}')
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()['investigation']['question'], 'Q')

    def test_create_guards_and_success(self):
        with self._gate():
            r = self.client.post('/api/investigations',
                                 content=b'not json')
            self.assertEqual(r.status_code, 400)
            r = self.client.post('/api/investigations', json=[1])
            self.assertEqual(r.status_code, 400)
            self.assertIn('JSON object', r.json()['error'])
            r = self.client.post('/api/investigations', json={})
            self.assertEqual(r.status_code, 400)
            r = self.client.post('/api/investigations',
                                 json={'question': 'Is it leaking?',
                                       'owner': 'nora'})
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r.json()['created'])
            self.assertEqual(r.json()['case']['owner'], 'nora')

    def test_update_guards_and_success(self):
        with self._gate():
            r = self.client.patch('/api/investigations/ghost',
                                  json={'owner': 'nora'})
            self.assertEqual(r.status_code, 404)
            r = self.client.patch('/api/investigations/ghost',
                                  content=b'x')
            self.assertEqual(r.status_code, 400)
            case_id = investigations.create_investigation(
                'Q', actor='nora')['id']
            r = self.client.patch(f'/api/investigations/{case_id}',
                                  json={'owner': 'paz',
                                        'deadlineMs': 5_000_000_000_000})
            self.assertEqual(r.status_code, 200)
            self.assertIn('owner', r.json()['changed'])
            self.assertEqual(
                investigations.get_investigation(case_id)['owner'], 'paz')

    def test_conclude_guards_and_success(self):
        item = self._validated_item()
        with self._gate():
            case_id = investigations.create_investigation(
                'Q', actor='nora')['id']
            r = self.client.post(f'/api/investigations/{case_id}/conclude',
                                 json={'conclusion': 'done'})
            self.assertEqual(r.status_code, 400)   # no confidence/ledger
            r = self.client.post('/api/investigations/ghost/conclude',
                                 json={'conclusion': 'c',
                                       'confidence': 'high'})
            self.assertEqual(r.status_code, 404)
            investigations.update_investigation(
                case_id, add_ledger_item_ids=(item,), actor='nora')
            r = self.client.post(f'/api/investigations/{case_id}/conclude',
                                 json={'conclusion': 'the roof leaks',
                                       'confidence': 'high',
                                       'disposition': 'concluded'})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()['disposition'], 'concluded')
            case = investigations.get_investigation(case_id)
            self.assertEqual(case['disposition'], 'concluded')


if __name__ == '__main__':
    unittest.main()
