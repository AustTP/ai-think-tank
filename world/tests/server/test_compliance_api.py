"""The compliance gate API (server/serve_parts/469_compliance_gate.py):
operator-gated sign-offs, the fail-closed check, and the deploy proposal
that only exists when the gate passes.

State is persisted to a throwaway temp DB (the a2a-protocol test pattern --
no get_state_from_db mocking, so the auth path runs for real). The gate's
own store and the confirmation store are pointed at temp files via
COMPLIANCE_DB / THINK_TANK_DB, so the repo's live databases are never
touched from a test.
"""
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402
from core import confirmations  # noqa: E402

_TMP_DIR = None
_PATCHER = None
_ENV = {}


def setUpModule():
    global _TMP_DIR, _PATCHER
    _TMP_DIR = tempfile.mkdtemp(prefix='think-tank-compliance-api-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP_DIR, 'test.db'),
        THINK_TANK_DIR=_TMP_DIR,
        AGENTS_DIR=os.path.join(_TMP_DIR, 'agents'),
        LIBRARY_DIR=os.path.join(_TMP_DIR, 'library'),
        PASSPORT_PATH=os.path.join(_TMP_DIR, 'library', '.passport.json'),
        BROWSE_TRAIL_PATH=os.path.join(_TMP_DIR, 'browse_trail.json'),
    )
    _PATCHER.start()
    serve.init_db()
    _ENV['COMPLIANCE_DB'] = os.environ.get('COMPLIANCE_DB')
    _ENV['THINK_TANK_DB'] = os.environ.get('THINK_TANK_DB')
    os.environ['COMPLIANCE_DB'] = os.path.join(_TMP_DIR, 'compliance.db')
    os.environ['THINK_TANK_DB'] = os.path.join(_TMP_DIR, 'confirmations.db')


def tearDownModule():
    _PATCHER.stop()
    for key, value in _ENV.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    shutil.rmtree(_TMP_DIR, ignore_errors=True)


ROSTER = [
    {'id': 'theo', 'name': 'Theo', 'role': 'admin', 'isAdmin': True},
    {'id': 'ada', 'name': 'Ada', 'villageId': 'main'},
]

_CODE = {'section': 'pipeline', 'question': 'tests green', 'type': 'code'}
_HUMAN = {'section': 'legal', 'question': 'DPA signed', 'type': 'human'}
_RELEASE = 'website-launch-1'


def _client():
    from starlette.testclient import TestClient
    return TestClient(serve.app)


def _key_of(req):
    return f"{req['section']}||{req['question']}"


class ComplianceApiBase(unittest.TestCase):
    def setUp(self):
        # A fresh sign-off store per test: a sign-off left behind by an
        # earlier test would otherwise satisfy a later gate (the store is
        # durable by design, so the test must not inherit it).
        for stale in ('compliance.db', 'confirmations.db'):
            path = os.path.join(_TMP_DIR, stale)
            if os.path.exists(path):
                os.remove(path)
        self.client = _client()
        self.client.cookies.set(serve.SESSION_COOKIE_NAME,
                                serve.create_session())

    def _as_worker(self):
        self.client.cookies.clear()
        self.client.headers['X-Agent-Key'] = serve.get_or_create_agent_key(
            'ada')

    def _pass_check(self):
        return {'releaseId': _RELEASE, 'checklist': [_CODE, _HUMAN],
                'grades': [{'section': _CODE['section'],
                            'question': _CODE['question'],
                            'verdict': 'meets_requirement'}]}


class AuthGates(ComplianceApiBase):
    def test_anonymous_is_refused(self):
        self.client.cookies.clear()
        r = self.client.post('/api/compliance/signoff', json={
            'releaseId': _RELEASE, 'requirementKey': _key_of(_HUMAN)})
        self.assertEqual(r.status_code, 401)

    def test_worker_key_is_refused(self):
        self._as_worker()
        r = self.client.post('/api/compliance/signoff', json={
            'releaseId': _RELEASE, 'requirementKey': _key_of(_HUMAN)})
        self.assertEqual(r.status_code, 401)

    def test_malformed_body_is_400(self):
        r = self.client.post('/api/compliance/signoff',
                             content=b'not json',
                             headers={'content-type': 'application/json'})
        self.assertEqual(r.status_code, 400)


class SignoffFlow(ComplianceApiBase):
    def test_signoff_roundtrip_through_check(self):
        r = self.client.post('/api/compliance/signoff', json={
            'releaseId': _RELEASE, 'requirementKey': _key_of(_HUMAN),
            'note': 'DPA countersigned'})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['signoff']['by'], 'player')
        r = self.client.post('/api/compliance/check', json={
            'releaseId': _RELEASE, 'checklist': [_HUMAN], 'grades': []})
        self.assertEqual(r.status_code, 200, r.text)
        out = r.json()
        self.assertTrue(out['ok'])
        self.assertEqual(out['signedOff'], [_key_of(_HUMAN)])

    def test_check_blocked_lists_open_requirements(self):
        r = self.client.post('/api/compliance/check', json={
            'releaseId': _RELEASE,
            'checklist': [_CODE, _HUMAN],
            'grades': [{'section': _CODE['section'],
                        'question': _CODE['question'],
                        'verdict': 'fails_requirement'}]})
        self.assertEqual(r.status_code, 200, r.text)
        out = r.json()
        self.assertFalse(out['ok'])
        reasons = {o['key']: o['reason'] for o in out['open']}
        self.assertEqual(reasons[_key_of(_CODE)], 'failed')
        self.assertEqual(reasons[_key_of(_HUMAN)], 'operator sign-off required')

    def test_forget_reopens_the_requirement(self):
        self.client.post('/api/compliance/signoff', json={
            'releaseId': _RELEASE, 'requirementKey': _key_of(_HUMAN)})
        r = self.client.post('/api/compliance/forget-signoff', json={
            'releaseId': _RELEASE, 'requirementKey': _key_of(_HUMAN)})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.client.post('/api/compliance/check', json={
            'releaseId': _RELEASE, 'checklist': [_HUMAN], 'grades': []})
        self.assertFalse(r.json()['ok'])

    def test_malformed_checklist_is_refused_not_passed(self):
        r = self.client.post('/api/compliance/check', json={
            'releaseId': _RELEASE, 'checklist': 'not a list', 'grades': []})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn('gate refused', r.json()['error'])


class DeployProposal(ComplianceApiBase):
    def test_blocked_gate_proposes_nothing(self):
        r = self.client.post('/api/compliance/deploy-proposal', json={
            'releaseId': _RELEASE, 'checklist': [_HUMAN], 'grades': []})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()['error'], 'compliance gate blocked')
        self.assertEqual(len(r.json()['open']), 1)
        pending = confirmations.list_for_actor('player', status='pending')
        self.assertEqual([c for c in pending
                          if c.get('action') == 'deploy'], [])

    def test_passed_gate_registers_a_phrase_bound_proposal(self):
        self.client.post('/api/compliance/signoff', json={
            'releaseId': _RELEASE, 'requirementKey': _key_of(_HUMAN)})
        payload = self._pass_check()
        r = self.client.post('/api/compliance/deploy-proposal',
                             json=payload)
        self.assertEqual(r.status_code, 200, r.text)
        proposal = r.json()['proposal']
        self.assertEqual(proposal['action'], 'deploy')
        self.assertEqual(proposal['status'], 'pending')
        self.assertEqual(proposal['target'], {'releaseId': _RELEASE})
        self.assertIn('phrase', proposal)
        confirmed = confirmations.confirm(
            proposal['id'], proposal['phrase'], actor='player')
        self.assertEqual(confirmed['status'], 'confirmed')
        # The payload hash binds the release: a changed target cannot ride
        # the same approval.
        with self.assertRaises(confirmations.ConfirmationError):
            confirmations.assert_ready(
                proposal['id'], 'deploy', {'releaseId': 'other-release'},
                proposal['args'], 'player')

    def test_gate_stays_blocked_until_human_signoff_lands(self):
        payload = self._pass_check()
        r = self.client.post('/api/compliance/deploy-proposal', json=payload)
        self.assertEqual(r.status_code, 409, r.text)
        self.client.post('/api/compliance/signoff', json={
            'releaseId': _RELEASE, 'requirementKey': _key_of(_HUMAN)})
        r = self.client.post('/api/compliance/deploy-proposal', json=payload)
        self.assertEqual(r.status_code, 200, r.text)


if __name__ == '__main__':
    unittest.main()
