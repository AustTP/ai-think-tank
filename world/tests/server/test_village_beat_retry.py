"""DEV-553: the village heartbeat write retries bounded on deadlock-class
contention and answers 503 with a wedged-writer diagnostic when every
attempt fails, instead of surfacing a 500 loop."""
import os
import sqlite3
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
    _TMP_DIR = tempfile.mkdtemp(prefix='think-tank-village-beat-retry-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP_DIR, 'test.db'),
        THINK_TANK_DIR=_TMP_DIR,
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    import shutil
    shutil.rmtree(_TMP_DIR, ignore_errors=True)


def client():
    return TestClient(serve.app)


class VillageBeatRetry(unittest.TestCase):
    def setUp(self):
        self._env = os.environ.get('THINK_TANK_PARENT_TOKEN')
        os.environ['THINK_TANK_PARENT_TOKEN'] = 'tok-123'
        self.addCleanup(
            lambda: os.environ.__setitem__(
                'THINK_TANK_PARENT_TOKEN', self._env)
            if self._env is not None
            else os.environ.pop('THINK_TANK_PARENT_TOKEN', None))
        r = client().post(
            '/api/villages/registry',
            json={'id': 'north', 'name': 'North', 'apiBase': 'http://x:1'},
            headers={'X-Parent-Token': 'tok-123'})
        self.assertEqual(r.status_code, 200, r.text)

    def test_contention_is_retried_and_beat_lands(self):
        real_write = serve._write_village_beat
        state = {'calls': 0}

        def flaky_write(village_id, status, body):
            state['calls'] += 1
            if state['calls'] <= 2:
                raise sqlite3.OperationalError('deadlock detected')
            return real_write(village_id, status, body)

        with unittest.mock.patch.object(serve, '_write_village_beat',
                                        flaky_write):
            resp = client().post(
                '/api/villages/north/heartbeat',
                json={'ok': True, 'openTasks': 2},
                headers={'X-Parent-Token': 'tok-123'})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(state['calls'], 3)
        with serve._db() as conn:
            row = conn.execute(
                'SELECT last_heartbeat_at FROM villages_registry'
                ' WHERE id = "north"').fetchone()
        self.assertIsNotNone(row[0])

    def test_exhausted_retries_answer_503_with_diagnostic(self):
        state = {'calls': 0}

        def wedged_write(village_id, status, body):
            state['calls'] += 1
            raise sqlite3.OperationalError('deadlock detected')

        with unittest.mock.patch.object(serve, '_write_village_beat',
                                        wedged_write), \
                unittest.mock.patch('builtins.print') as printer:
            resp = client().post(
                '/api/villages/north/heartbeat',
                json={'ok': True},
                headers={'X-Parent-Token': 'tok-123'})
        self.assertEqual(resp.status_code, 503, resp.text)
        self.assertIn('wedged', resp.json()['error'])
        self.assertEqual(state['calls'], serve._HEARTBEAT_WRITE_ATTEMPTS)
        printed = ''.join(str(c.args[0]) for c in printer.call_args_list
                          if c.args)
        self.assertIn('village-registry', printed)
        self.assertIn('village=north', printed)

    def test_unknown_village_still_answers_404(self):
        r = client().post(
            '/api/villages/ghost/heartbeat', json={'ok': True},
            headers={'X-Parent-Token': 'tok-123'})
        self.assertEqual(r.status_code, 404, r.text)


if __name__ == '__main__':
    unittest.main()
