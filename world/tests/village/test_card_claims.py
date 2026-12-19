"""Proactive card claims (operator direction 2026-12-02, s3 paper): when a
worker takes a card the swarm records one structured signal naming who is
on it. Claims are VISIBILITY bookkeeping keyed like the fire decision's
pattern namespace; the mint gates keep owning what blocks. This suite pins
the recording shape and the prune lifecycle (expire with the card or the
TTL, tail-bounded), plus the two assignment call sites.
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import sim  # noqa: E402
import serve  # noqa: E402


def _state():
    return {'tasks': {}, 'workQueue': [], 'issues': {}}


class RecordClaimTest(unittest.TestCase):
    def test_issue_scoped_card_claims_both_namespaces(self):
        st = _state()
        sim.record_card_claim(st, 't-1', 'Fix: build the renderer',
                              issue_key='ISS-1', agent_id='ada', now_ms=1_000)
        claims = st['_cardClaims']
        self.assertEqual(claims['issue:ISS-1'],
                         {'taskId': 't-1', 'agent': 'ada', 'ts': 1000})
        title_keys = [k for k in claims if k.startswith('title:')]
        self.assertEqual(len(title_keys), 1)
        self.assertEqual(claims[title_keys[0]]['taskId'], 't-1')

    def test_unlinked_card_claims_its_title_only(self):
        st = _state()
        sim.record_card_claim(st, 't-2', 'Write the wiki page',
                              agent_id='ben', now_ms=2_000)
        claims = st['_cardClaims']
        self.assertTrue(all(k.startswith('title:') for k in claims))
        self.assertEqual(len(claims), 1)

    def test_latest_claim_wins_per_key(self):
        st = _state()
        sim.record_card_claim(st, 't-1', 'Fix: build the renderer',
                              issue_key='ISS-1', agent_id='ada', now_ms=1_000)
        sim.record_card_claim(st, 't-2', 'Fix: build the renderer',
                              issue_key='ISS-1', agent_id='cy', now_ms=2_000)
        self.assertEqual(st['_cardClaims']['issue:ISS-1']['agent'], 'cy')

    def test_claim_without_a_task_is_a_noop(self):
        st = _state()
        sim.record_card_claim(st, None, 'Fix: nothing', now_ms=1_000)
        self.assertEqual(st.get('_cardClaims'), None)

    def test_assignment_records_the_claim(self):
        # Both task_assigned call sites in _assign_due_item must record the
        # claim next to the audit row (source pin, like the render lane).
        src050 = open(os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__)))),
            'village', 'sim_parts', '050_inject_wiki_context.py')).read()
        self.assertEqual(src050.count('record_card_claim(state, task_id'), 2)


class ClaimPruneTest(unittest.TestCase):
    def test_terminal_or_gone_task_drops_its_claim(self):
        st = _state()
        st['tasks'] = {'t-done': {'id': 't-done', 'status': 'done'},
                       't-live': {'id': 't-live', 'status': 'working'}}
        st['_cardClaims'] = {
            'issue:ISS-1': {'taskId': 't-done', 'agent': 'ada', 'ts': 1_000},
            'issue:ISS-2': {'taskId': 't-gone', 'agent': 'ben', 'ts': 1_000},
            'issue:ISS-3': {'taskId': 't-live', 'agent': 'cy', 'ts': 1_000},
        }
        sim._prune_state_blob(st, 2_000)
        self.assertEqual(list(st['_cardClaims']), ['issue:ISS-3'])

    def test_stale_claim_expires_after_the_ttl(self):
        st = _state()
        st['tasks'] = {'t-1': {'id': 't-1', 'status': 'walking'}}
        st['_cardClaims'] = {
            'issue:ISS-1': {'taskId': 't-1', 'agent': 'ada',
                            'ts': 1_000},
        }
        sim._prune_state_blob(st, 1_000 + sim._CARD_CLAIM_TTL_MS + 1)
        self.assertEqual(st['_cardClaims'], {})

    def test_claim_map_is_tail_bounded(self):
        st = _state()
        now_ms = 1_000_000
        claims = {}
        for i in range(sim._CARD_CLAIMS_MAX + 50):
            tid = f't-{i}'
            st['tasks'][tid] = {'id': tid, 'status': 'working'}
            claims[f'issue:ISS-{i}'] = {'taskId': tid, 'agent': 'ada',
                                        'ts': now_ms - i}
        st['_cardClaims'] = claims
        sim._prune_state_blob(st, now_ms)
        self.assertEqual(len(st['_cardClaims']), sim._CARD_CLAIMS_MAX)
        # The newest claims survive; the oldest were dropped.
        self.assertNotIn('issue:ISS-%d' % (sim._CARD_CLAIMS_MAX + 49 - 1),
                         st['_cardClaims'])
        self.assertIn('issue:ISS-0', st['_cardClaims'])


if __name__ == '__main__':
    unittest.main()
