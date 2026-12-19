"""The sanctioned queued-card cancel/undo endpoints.

A queued card is not a live task, so the 397 cancel endpoint cannot touch it.
These tests pin the prove-before-mutate check, the exact-undo ticket, auth,
and the action-log provenance that the old out-of-process edits lacked.
"""
import json
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

_TMP_DIR = None
_PATCHER = None


def setUpModule():
    global _TMP_DIR, _PATCHER
    import tempfile
    _TMP_DIR = tempfile.mkdtemp(prefix='think-tank-wq-cancel-test-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP_DIR, 'test.db'),
        THINK_TANK_DIR=_TMP_DIR,
        check_rate_limit=lambda aid: True,
    )
    _PATCHER.start()
    serve.init_db()
    with serve._db() as conn:
        conn.execute('INSERT INTO agent_keys (agent_id, secret_key, '
                     'created_at) VALUES (?, ?, ?)',
                     ('theo', 'key-theo', 0.0))
        conn.execute('INSERT INTO roster_agent (id, seq, blob, updated_at) '
                     'VALUES (?, ?, ?, ?)',
                     ('theo', 0, json.dumps(
                         {'id': 'theo', 'director': None, 'role': 'chief',
                          'isAdmin': True}), 0.0))


def tearDownModule():
    _PATCHER.stop()
    import shutil
    shutil.rmtree(_TMP_DIR, ignore_errors=True)


def client():
    return TestClient(serve.app)


AUTH = {'X-Agent-Key': 'key-theo'}


class WorkQueueCancel(unittest.TestCase):
    def setUp(self):
        self.st = {
            'agentRoster': [{'id': 'theo', 'isAdmin': True, 'role': 'chief'}],
            'workQueue': [
                {'id': 'q1', 'title': 'Real pending work', 'requestId': 'wrq-1'},
                {'id': 'q2', 'title': 'Study the brief and script for sets',
                 'requestId': 'wrq-1051', 'phase': 'research', 'phaseIndex': 0},
                {'id': 'q3', 'title': 'Build and render Office Floor 4',
                 'requestId': 'wrq-1051', 'phase': 'office', 'phaseIndex': 2},
            ],
            'cancelledWorkQueue': [],
        }
        self.logged = []
        for name, val in (('get_state_from_db', lambda *a, **k: self.st),
                          ('save_state_to_db', lambda s: None),
                          ('log_action', lambda aid, action, details=None,
                           **k: self.logged.append((aid, action, details)) or None),
                          ('_state_begin', lambda: self.st),
                          ('verify_session', lambda sess: False)):
            p = unittest.mock.patch.object(serve, name, val)
            p.start()
            self.addCleanup(p.stop)

    def test_requires_auth(self):
        r = client().post('/api/work-queue/1/cancel', json={})
        self.assertEqual(r.status_code, 401)

    def test_cancels_only_the_proven_card(self):
        r = client().post('/api/work-queue/1/cancel', headers=AUTH,
                          json={'reason': 'superseded by the new brief',
                                'expect': {'title': 'Study the brief and script for sets',
                                           'requestId': 'wrq-1051'}})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body['title'], 'Study the brief and script for sets')
        self.assertEqual(len(self.st['workQueue']), 2)
        self.assertEqual([q['id'] for q in self.st['workQueue']], ['q1', 'q3'])
        parked = self.st['cancelledWorkQueue'][0]
        self.assertEqual(parked['cancelTicket'], body['ticket'])
        self.assertEqual(parked['cancelledBy'], 'theo')
        self.assertEqual(parked['cancelledReason'], 'superseded by the new brief')
        self.assertEqual(parked['status'], 'cancelled')
        self.assertEqual(parked['history'][-1]['kind'], 'operator_queue_cancel')
        entry = [x for x in self.logged if x[1] == 'work_queue_card_cancel']
        self.assertEqual(len(entry), 1)
        self.assertEqual(entry[0][0], 'theo')
        self.assertEqual(entry[0][2]['card']['requestId'], 'wrq-1051')

    def test_stale_expect_refuses_without_mutating(self):
        r = client().post('/api/work-queue/1/cancel', headers=AUTH,
                          json={'expect': {'title': 'wrong title'}})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()['current']['title'],
                         'Study the brief and script for sets')
        self.assertEqual(len(self.st['workQueue']), 3)
        self.assertEqual(self.logged, [])

    def test_out_of_range_index(self):
        r = client().post('/api/work-queue/99/cancel', headers=AUTH, json={})
        self.assertEqual(r.status_code, 404)

    def test_restore_is_an_exact_undo(self):
        cancelled = client().post('/api/work-queue/1/cancel', headers=AUTH,
                                  json={'reason': 'duplicate',
                                        'expect': {'id': 'q2'}})
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        ticket = cancelled.json()['ticket']
        restored = client().post('/api/work-queue/restore', headers=AUTH,
                                 json={'ticket': ticket})
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertEqual(restored.json()['index'], 2)
        card = self.st['workQueue'][-1]
        self.assertEqual(card['id'], 'q2')
        self.assertEqual(card['requestId'], 'wrq-1051')
        self.assertEqual(card['phase'], 'research')
        for key in ('status', 'cancelTicket', 'cancelledBy', 'cancelledReason',
                    'cancelledAt', 'note'):
            self.assertNotIn(key, card)
        self.assertEqual(card['history'][-1]['kind'], 'operator_queue_restore')
        self.assertEqual(self.st['cancelledWorkQueue'], [])
        kinds = [x[1] for x in self.logged]
        self.assertIn('work_queue_card_cancel', kinds)
        self.assertIn('work_queue_card_restore', kinds)

    def test_unknown_ticket(self):
        r = client().post('/api/work-queue/restore', headers=AUTH,
                          json={'ticket': 'wqc-nope'})
        self.assertEqual(r.status_code, 404)

    def test_terminal_card_is_not_cancelled_twice(self):
        self.st['workQueue'][0]['status'] = 'cancelled'
        r = client().post('/api/work-queue/0/cancel', headers=AUTH, json={})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(len(self.st['workQueue']), 3)


    def test_expect_must_be_an_object(self):
        r = client().post('/api/work-queue/1/cancel', headers=AUTH,
                          json={'expect': 'wrong'})
        self.assertEqual(r.status_code, 400)

    def test_restore_requires_a_ticket(self):
        r = client().post('/api/work-queue/restore', headers=AUTH, json={})
        self.assertEqual(r.status_code, 400)

    def test_malformed_bodies_are_accepted_as_empty(self):
        r = client().post('/api/work-queue/1/cancel', headers={
            **AUTH, 'content-type': 'application/json'}, data='not-json')
        self.assertEqual(r.status_code, 200)
        r = client().post('/api/work-queue/restore', headers={**AUTH,
            'content-type': 'application/json'}, data='not-json')
        self.assertEqual(r.status_code, 400)

    def test_missing_queue_and_cancel_ledger_are_explicit(self):
        self.st['workQueue'] = None
        r = client().post('/api/work-queue/0/cancel', headers=AUTH, json={})
        self.assertEqual(r.status_code, 503)
        self.st['workQueue'] = []
        self.st['cancelledWorkQueue'] = None
        r = client().post('/api/work-queue/restore', headers=AUTH,
                          json={'ticket': 'wqc-x'})
        self.assertEqual(r.status_code, 404)

    def test_done_card_is_not_cancelled(self):
        self.st['workQueue'][0]['status'] = 'done'
        r = client().post('/api/work-queue/0/cancel', headers=AUTH, json={})
        self.assertEqual(r.status_code, 409)


if __name__ == '__main__':
    unittest.main()
