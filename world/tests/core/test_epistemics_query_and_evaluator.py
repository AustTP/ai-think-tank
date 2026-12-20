"""Coverage for the epistemic dimension query (query_items + index
fallback) and the structural evaluator (evaluate_item)."""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import core.epistemics as epistemics  # noqa: E402
import core.evidence as evidence  # noqa: E402


def _ledger(items):
    return {'items': {it['id']: it for it in items},
            'validations': {}, 'contradictions': {}, 'decisions': {}}


def _item(iid, kind='unknown', status='unknown', sources=0, cx=None,
          created=100.0, owner=None, validation=None):
    ev = []
    for sid, url, ctype in (sources if isinstance(sources, list)
                            else []) or []:
        ev.append({'sourceId': sid, 'source': {'url': url},
                   'claimId': None, 'strength': 'observed',
                   'identity': url, 'supports': True})
    return {'id': iid, 'kind': kind, 'status': status,
            'text': f'item {iid}', 'owner': owner,
            'created_ts': created, 'evidence': ev,
            'contradictionIds': cx or [], 'validationIds': validation or [],
            'history': [], 'reviewAfterMs': None}


class QueryItems(unittest.TestCase):
    def test_scan_matches_all_dimensions(self):
        items = [
            _item('a', kind='unknown', status='unknown', owner='o1',
                  created=300.0, cx=['cx1']),
            _item('b', kind='hypothesis', status='evidenced', owner='o2',
                  created=100.0),
            _item('c', kind='unknown', status='unknown', owner='o1',
                  created=200.0),
        ]
        led = _ledger(items)
        led['contradictions']['cx1'] = {'status': 'open'}
        with unittest.mock.patch.object(epistemics, '_ledger_read',
                                        return_value=led), \
                unittest.mock.patch.object(epistemics, '_index_query',
                                           side_effect=RuntimeError(
                                               'no index')):
            # status by effective_status fallback
            out = epistemics.query_items(status='unknown')
            self.assertEqual(out['source'], 'scan')
            self.assertEqual(sorted(i['id'] for i in out['items']),
                             ['a', 'c'])
            self.assertEqual(out['total'], 2)
            # kind filter
            out = epistemics.query_items(kind='hypothesis')
            self.assertEqual([i['id'] for i in out['items']], ['b'])
            # owner filter
            out = epistemics.query_items(owner='o1')
            self.assertEqual(out['total'], 2)
            # creation window
            out = epistemics.query_items(created_after=150.0,
                                         created_before=250.0)
            self.assertEqual([i['id'] for i in out['items']], ['c'])
            # oldest order
            out = epistemics.query_items(order='oldest')
            self.assertEqual([i['id'] for i in out['items']],
                             ['b', 'c', 'a'])
            # limit
            out = epistemics.query_items(limit=1)
            self.assertEqual(len(out['items']), 1)

    def test_scan_min_sources(self):
        one = _item('one', status='evidenced')
        one['evidence'] = [
            {'sourceId': 's1', 'source': {'url': 'http://a'},
             'claimId': None, 'strength': 'observed',
             'identity': 'http://a', 'supports': True},
        ]
        two = _item('two', status='evidenced')
        two['evidence'] = [
            {'sourceId': 's1', 'source': {'url': 'http://a'},
             'claimId': None, 'strength': 'observed',
             'identity': 'http://a', 'supports': True},
            {'sourceId': 's2', 'source': {'url': 'http://b'},
             'claimId': None, 'strength': 'observed',
             'identity': 'http://b', 'supports': True},
        ]
        led = _ledger([one, two])
        with unittest.mock.patch.object(epistemics, '_ledger_read',
                                        return_value=led), \
                unittest.mock.patch.object(epistemics, '_index_query',
                                           side_effect=RuntimeError('x')):
            out = epistemics.query_items(min_sources=2,
                                         order='sources')
            self.assertEqual([i['id'] for i in out['items']], ['two'])

    def test_scan_open_contradiction_flag(self):
        a = _item('a', cx=['cx1'])
        led = _ledger([a])
        led['contradictions']['cx1'] = {'status': 'open'}
        with unittest.mock.patch.object(epistemics, '_ledger_read',
                                        return_value=led), \
                unittest.mock.patch.object(epistemics, '_index_query',
                                           side_effect=RuntimeError('x')):
            self.assertEqual(
                epistemics.query_items(has_open_contradiction=True)['total'],
                1)
        led['contradictions']['cx1'] = {'status': 'resolved'}
        with unittest.mock.patch.object(epistemics, '_ledger_read',
                                        return_value=led), \
                unittest.mock.patch.object(epistemics, '_index_query',
                                           side_effect=RuntimeError('x')):
            # Pinned: the scan path matches on the raw contradictionIds
            # list, so a RESOLVED contradiction still counts here (the SQL
            # index path uses a maintained open_contradictions column
            # instead -- the two paths can disagree on this edge).
            self.assertEqual(
                epistemics.query_items(has_open_contradiction=True)['total'],
                1)

    def test_index_path_returns_views(self):
        led = _ledger([_item('a'), _item('b')])
        with unittest.mock.patch.object(epistemics, '_ledger_read',
                                        return_value=led), \
                unittest.mock.patch.object(
                    epistemics, '_index_query',
                    return_value=(['a'], 'index')):
            out = epistemics.query_items(kind='unknown')
        self.assertEqual(out['source'], 'index')
        self.assertEqual([i['id'] for i in out['items']], ['a'])
        self.assertEqual(out['total'], 1)


class Evaluator(unittest.TestCase):
    def _write(self, item):
        led = _ledger([item])
        with unittest.mock.patch.object(epistemics, '_ledger_read',
                                        return_value=dict(led)), \
                unittest.mock.patch.object(epistemics, '_ledger_write',
                                           side_effect=lambda l: led.update(l)):
            return led

    def test_unknown_item(self):
        with unittest.mock.patch.object(epistemics, '_ledger_read',
                                        return_value=_ledger([])):
            out = epistemics.evaluate_item('ghost')
        self.assertFalse(out['evaluated'])
        self.assertEqual(out['reason'], 'unknown_item')

    def test_official_claims_boost_and_promote_apply(self):
        import core.evidence as evidence
        two = _item('p1', status='hypothesized')
        two['evidence'] = [
            {'sourceId': 's1', 'source': {'url': 'http://a'},
             'claimId': 'c1', 'strength': 'observed',
             'identity': 'http://a', 'supports': True},
            {'sourceId': 's2', 'source': {'url': 'http://b'},
             'claimId': 'c2', 'strength': 'observed',
             'identity': 'http://b', 'supports': True},
        ]
        led = _ledger([two])
        led['claims'] = {'c1': {'claim_type': 'official_announcement'},
                         'c2': {'claim_type': 'official_announcement'}}
        saved = []
        with unittest.mock.patch.object(epistemics, '_ledger_read',
                                        return_value=dict(led)), \
                unittest.mock.patch.object(
                    epistemics, '_ledger_write',
                    side_effect=lambda l: saved.append(l)), \
                unittest.mock.patch.object(
                    evidence, 'get_claim',
                    side_effect=lambda cid: led.get('claims', {}).get(cid)
                    or {}):
            out = epistemics.evaluate_item('p1', apply=True, actor='ev')
        # 2 sources (0.7) + 2 official claims (capped +0.16) = 0.86.
        self.assertEqual(out['score'], 0.86)
        self.assertEqual(out['recommendation'], 'promote')
        self.assertTrue(out['applied'])
        self.assertEqual(saved[0]['items']['p1']['status'], 'evidenced')

    def test_open_contradiction_caps_score(self):
        it = _item('c1', cx=['cx1'])
        it['evidence'] = [
            {'sourceId': 's1', 'source': {'url': 'http://a'},
             'claimId': None, 'strength': 'observed',
             'identity': 'http://a', 'supports': True},
            {'sourceId': 's2', 'source': {'url': 'http://b'},
             'claimId': None, 'strength': 'observed',
             'identity': 'http://b', 'supports': True},
        ]
        led = _ledger([it])
        led['contradictions']['cx1'] = {'status': 'open'}
        with unittest.mock.patch.object(epistemics, '_ledger_read',
                                        return_value=led):
            out = epistemics.evaluate_item('c1')
        self.assertEqual(out['score'], 0.2)
        self.assertEqual(out['recommendation'], 'resolve_contradiction')

    def test_unsupported_assertion_flagged(self):
        it = _item('a1', kind='assertion')
        with unittest.mock.patch.object(epistemics, '_ledger_read',
                                        return_value=_ledger([it])):
            out = epistemics.evaluate_item('a1')
        self.assertEqual(out['recommendation'], 'flag_unsupported')
        self.assertIn('unsupported assertion', out['reasons'])

    def test_evidenced_without_validation_proposes_validation(self):
        it = _item('e1', status='evidenced')
        it['evidence'] = [
            {'sourceId': 's1', 'source': {'url': 'http://a'},
             'claimId': None, 'strength': 'observed',
             'identity': 'http://a', 'supports': True},
            {'sourceId': 's2', 'source': {'url': 'http://b'},
             'claimId': None, 'strength': 'observed',
             'identity': 'http://b', 'supports': True},
        ]
        with unittest.mock.patch.object(epistemics, '_ledger_read',
                                        return_value=_ledger([it])):
            out = epistemics.evaluate_item('e1')
        self.assertEqual(out['recommendation'], 'propose_validation')

    def test_no_apply_without_promotion(self):
        # One corroborating source (score 0.35) lands in the 'none' band.
        it = _item('u1', status='evidenced')
        it['validationIds'] = ['v1']
        it['evidence'] = [
            {'sourceId': 's1', 'source': {'url': 'http://a'},
             'claimId': None, 'strength': 'observed',
             'identity': 'http://a', 'supports': True},
        ]
        saved = []
        with unittest.mock.patch.object(epistemics, '_ledger_read',
                                        return_value=_ledger([it])), \
                unittest.mock.patch.object(
                    epistemics, '_ledger_write',
                    side_effect=lambda l: saved.append(l)):
            out = epistemics.evaluate_item('u1', apply=True)
        self.assertEqual(out['recommendation'], 'none')
        self.assertFalse(out['applied'])
        self.assertEqual(saved, [])
