"""Village resource policy HTTP surface (366): who may read or change a
village's share of the laptop, the validation guards on that share, and
the token-gated sandbox lease acquire/release the village loop calls."""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402


def _state(**extra):
    st = {'villages': [{'id': 'north', 'name': 'North'},
                       {'id': 'south', 'name': 'South'}],
          'agents': {'dir-n': {'mailbox': []}},
          'agentRoster': [
              {'id': 'dir-n', 'isDirector': True},
              {'id': 'ada', 'isAdmin': True}],
          'settings': {}, 'workQueue': []}
    st.update(extra)
    return st


class VillageResourcesApi(unittest.TestCase):
    def setUp(self):
        self.st = _state()
        patchers = [
            unittest.mock.patch.object(serve, '_state_begin',
                                       return_value=self.st),
            unittest.mock.patch.object(serve, '_state_abort',
                                       return_value=None),
            unittest.mock.patch.object(serve, 'save_state_to_db',
                                       lambda s: None),
            unittest.mock.patch.object(serve, 'log_action',
                                       lambda *a, **k: None),
            unittest.mock.patch.object(serve, 'get_state_from_db',
                                       return_value=self.st),
            unittest.mock.patch.object(serve, '_require_player_session',
                                       return_value=False),
            unittest.mock.patch.object(serve, '_resolve_requester',
                                       return_value=None),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(serve.app)
        self._gov = unittest.mock.patch.object(
            serve._resources.GOVERNOR, 'snapshot',
            return_value={'global': {'light': 1},
                          'villages': {'north': {
                              'total': 1, 'heavy': 0,
                              'classes': {'light': 1}}}})
        self._gov.start()
        self.addCleanup(self._gov.stop)

    def _gate(self, ok=True):
        return unittest.mock.patch.object(
            serve, '_operator_gate',
            lambda request: (ok, 'player' if ok else None))

    def _actor(self, name):
        return unittest.mock.patch.object(
            serve, '_resolve_requester', return_value=name)

    def _as_director_of(self, village):
        return unittest.mock.patch.object(
            serve, '_is_director_or_admin', return_value=True), \
            unittest.mock.patch('sim.village_of_agent',
                                return_value=village)

    def test_get_requires_auth_and_village_membership(self):
        r = self.client.get('/api/villages/north/resources')
        self.assertEqual(r.status_code, 401)
        with self._actor('player'):
            r = self.client.get('/api/villages/north/resources')
            self.assertEqual(r.status_code, 200)
            body = r.json()
            self.assertEqual(body['usage']['village']['total'], 1)
            self.assertIn('maxConcurrent', body['policy'])
            self.assertIn('light', body['limits'])
            self.assertIn('maxConcurrent', body['defaults'])
        with self._actor('dir-n'), unittest.mock.patch.object(
                serve, '_is_director_or_admin', return_value=True), \
                unittest.mock.patch('sim.village_of_agent',
                                    return_value='north'):
            self.assertEqual(
                self.client.get(
                    '/api/villages/north/resources').status_code, 200)
            self.assertEqual(
                self.client.get(
                    '/api/villages/south/resources').status_code, 403)
        with self._actor('dir-n'), unittest.mock.patch.object(
                serve, '_is_director_or_admin', return_value=False):
            self.assertEqual(
                self.client.get(
                    '/api/villages/north/resources').status_code, 403)

    def test_get_503_without_state(self):
        with self._actor('player'), unittest.mock.patch.object(
                serve, 'get_state_from_db', return_value=None):
            self.assertEqual(
                self.client.get(
                    '/api/villages/north/resources').status_code, 503)

    def test_set_policy_guards(self):
        r = self.client.post('/api/villages/north/resources',
                             json={'maxConcurrent': 2})
        self.assertEqual(r.status_code, 401)
        with self._gate(ok=False):
            self.assertEqual(
                self.client.post('/api/villages/north/resources',
                                 json={}).status_code, 401)
        with self._gate():
            r = self.client.post('/api/villages/ghost/resources',
                                 json={'maxConcurrent': 2})
            self.assertEqual(r.status_code, 404)
            cases = [({'maxConcurrent': 'x'}, 'maxConcurrent'),
                     ({'maxConcurrent': 0}, '1..'),
                     ({'maxConcurrent': 999}, '1..'),
                     ({'maxHeavy': -1}, 'maxHeavy'),
                     ({'hold': 'media'}, 'must be a list'),
                     ({'hold': ['warp']}, 'unknown hold')]
            for body, err in cases:
                r = self.client.post('/api/villages/north/resources',
                                     json=body)
                self.assertEqual(r.status_code, 400, body)
                self.assertIn(err, r.json()['error'])

    def test_set_policy_success_shape(self):
        with self._gate():
            r = self.client.post('/api/villages/north/resources',
                                 json={'maxConcurrent': 2, 'maxHeavy': 1,
                                       'hold': [' media ', 'heavy'],
                                       'reason': 'render week'})
        self.assertEqual(r.status_code, 200)
        policy = self.st['villages'][0]['resourcePolicy']
        self.assertEqual(policy['maxConcurrent'], 2)
        self.assertEqual(policy['hold'], ['heavy', 'media'])
        self.assertEqual(policy['updatedBy'], 'player')
        self.assertEqual(policy['reason'], 'render week')
        self.assertEqual(r.json()['villageId'], 'north')

    def test_acquire_needs_the_village_token(self):
        r = self.client.post('/api/villages/north/resource-acquire',
                             json={'resourceClass': 'light'})
        self.assertEqual(r.status_code, 401)

    def test_acquire_denied_and_granted(self):
        with unittest.mock.patch.dict(os.environ,
                                      {'THINK_TANK_PARENT_TOKEN': 'tok'}):
            heads = {'X-Parent-Token': 'tok'}
            r = self.client.post('/api/villages/north/resource-acquire',
                                 headers=heads, content=b'{broken')
            self.assertEqual(r.status_code, 400)
            with unittest.mock.patch.object(
                    serve._resources.GOVERNOR, 'acquire',
                    side_effect=serve._resources.ResourceDenied(
                        'village north is holding the media class')):
                r = self.client.post(
                    '/api/villages/north/resource-acquire',
                    headers=heads, json={'resourceClass': 'media'})
            self.assertEqual(r.status_code, 200)
            self.assertFalse(r.json()['granted'])
            self.assertIn('media class', r.json()['reason'])
            with unittest.mock.patch.object(
                    serve._resources.GOVERNOR, 'acquire',
                    return_value={'id': 'lease-1'}) as acquire:
                r = self.client.post(
                    '/api/villages/north/resource-acquire',
                    headers=heads,
                    json={'resourceClass': 'light', 'taskId': 't1',
                          'agentId': 'ora'})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()['lease']['id'], 'lease-1')
            self.assertEqual(acquire.call_args.args[0], 'north')
            self.assertEqual(acquire.call_args.args[1], 'light')

    def test_release_consumes_the_lease(self):
        with unittest.mock.patch.dict(os.environ,
                                      {'THINK_TANK_PARENT_TOKEN': 'tok'}):
            heads = {'X-Parent-Token': 'tok'}
            with unittest.mock.patch.object(
                    serve._resources.GOVERNOR, 'release') as release:
                r = self.client.post('/api/villages/north/resource-release',
                                     headers=heads,
                                     json={'leaseId': 'lease-9'})
            self.assertEqual(r.status_code, 200)
            release.assert_called_once_with('lease-9')
            with unittest.mock.patch.object(
                    serve._resources.GOVERNOR, 'release') as release:
                r = self.client.post('/api/villages/north/resource-release',
                                     headers=heads, json={})
            self.assertEqual(release.call_count, 0)   # no lease, no call


if __name__ == '__main__':
    unittest.main()
