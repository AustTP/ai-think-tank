"""Covers the cross-village supervisor-brief relay and the attention
reason / recent-abandoned helpers of sim_parts/140__supervisor_brief.py.
Village imports are routed through serve like the production village."""
import json
import os
import sys
import unittest
import unittest.mock
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve  # noqa: E402
import sim  # noqa: E402


def _sim():
    return sim


class RelayBrief(unittest.TestCase):
    def _state(self):
        return {}

    def test_no_village_id_returns_false(self):
        sim = _sim()
        with unittest.mock.patch.dict(serve.__dict__,
                                      {'VILLAGE_ID': '', 'PARENT_URL': ''}):
            self.assertFalse(sim._relay_supervisor_brief(
                self._state(), {'id': 't1'}, 'theo',
                {'text': 'brief'}, now_ms=1000))

    def test_happy_relay_posts_with_token(self):
        sim = _sim()
        posted = []

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{}'
        with unittest.mock.patch.dict(serve.__dict__, {
                'VILLAGE_ID': 'v1', 'PARENT_URL': 'http://parent'}), \
                unittest.mock.patch.dict(os.environ,
                                         {'THINK_TANK_PARENT_TOKEN': 'tok'}), \
                unittest.mock.patch.object(urllib.request, 'urlopen',
                                           return_value=Resp()) as url:
            ok = sim._relay_supervisor_brief(
                self._state(), {'id': 't1', 'name': 'X'}, 'theo',
                {'text': 'the brief'}, now_ms=2000)
        self.assertTrue(ok)
        sent = url.call_args[0][0]
        self.assertIn('/api/villages/v1/relay-brief', sent.full_url)
        body = json.loads(sent.data)
        self.assertEqual(body['directorId'], 'theo')
        self.assertEqual(body['teamId'], 't1')
        self.assertEqual(body['text'], 'the brief')
        self.assertIn('tok', str(sent.get_header('X-parent-token')))

    def test_failed_relay_is_false(self):
        sim = _sim()
        with unittest.mock.patch.dict(serve.__dict__, {
                'VILLAGE_ID': 'v1', 'PARENT_URL': 'http://parent'}), \
                unittest.mock.patch.object(urllib.request, 'urlopen',
                                           side_effect=OSError('down')):
            self.assertFalse(sim._relay_supervisor_brief(
                self._state(), {'id': 't1'}, 'theo', {'text': 'x'}))


class AttentionReason(unittest.TestCase):
    def test_budget_then_failure_then_review_then_ok(self):
        sim = _sim()
        now_ms = 10 ** 9

        def state(cards):
            return {'tasks': {c['id']: c for c in cards}}

        over = {'id': 'c1', 'teamId': 't1', 'status': 'working',
                'budgetUsd': 1.0, 'ownSpendUsd': 0.9}
        self.assertIn('at budget', sim._supervisor_attention_reason(
            state([over]), 't1', now_ms))
        failed = {'id': 'c2', 'teamId': 't1', 'status': 'failed'}
        self.assertIn('failed', sim._supervisor_attention_reason(
            state([failed]), 't1', now_ms))
        stuck = {'id': 'c3', 'teamId': 't1', 'status': 'needs_review',
                 'updatedAt': now_ms - 45 * 60 * 1000}
        self.assertIn('stuck in review', sim._supervisor_attention_reason(
            state([stuck]), 't1', now_ms))
        fresh = {'id': 'c4', 'teamId': 't1', 'status': 'needs_review',
                 'updatedAt': now_ms}
        self.assertEqual(sim._supervisor_attention_reason(
            state([fresh]), 't1', now_ms), '')

    def test_team_scope(self):
        sim = _sim()
        card = {'id': 'c1', 'teamId': 'other', 'status': 'failed'}
        self.assertEqual(sim._supervisor_attention_reason(
            {'tasks': {'c1': card}}, 't1', 10 ** 9), '')


class RecentAbandoned(unittest.TestCase):
    def test_window_and_scope(self):
        sim = _sim()
        now_ms = 10 ** 10
        state = {'_abandonedCards': [
            {'id': 'a', 'teamId': 't1', 'at': now_ms - 1000,
             'title': 'new', 'attempts': 2},
            {'id': 'b', 'teamId': 't1',
             'at': now_ms - 25 * 3600 * 1000},
            {'id': 'c', 'teamId': 't2', 'at': now_ms - 1000},
            'not-a-dict',
        ]}
        out = sim._recent_abandoned(state, 't1', now_ms)
        self.assertEqual([o['id'] for o in out], ['a'])
        # no team filter -> all recent regardless of team
        out = sim._recent_abandoned(state, None, now_ms)
        self.assertEqual([o['id'] for o in out], ['a', 'c'])


class TeamHelpers(unittest.TestCase):
    def test_has_active_workers_and_member_ids(self):
        sim = _sim()
        state = {
            'agents': {
                'w1': {'id': 'w1', 'teamId': 't1'},
                'w2': {'id': 'w2', 'teamId': 't2'},
                'd1': {'id': 'd1'},
            },
            'teams': [{'id': 't1', 'memberIds': ['w1', 'd1']}],
            'tasks': {'x': {'id': 'x', 'teamId': 't1',
                            'status': 'working'}},
        }
        self.assertTrue(sim._team_has_active_workers(state, 't1'))
        # w1 by teamId, d1 via the team row's memberIds
        self.assertEqual(sorted(sim._team_member_ids(state, 't1')),
                         ['d1', 'w1'])
        # memberIds on the team row only surface agents that EXIST in
        # state['agents'] (the loop keys off the agents dict)
        self.assertEqual(sorted(sim._team_member_ids(
            {'agents': {'w1': {'id': 'w1'}, 'd1': {'id': 'd1'}},
             'teams': [{'id': 't1', 'memberIds': ['w1', 'd1']}]}, 't1')),
            ['d1', 'w1'])
        self.assertFalse(sim._team_has_active_workers({'tasks': {}}, 't1'))
        self.assertFalse(sim._team_member_ids({'teams': [], 'agents': {}},
                                              't1'))
