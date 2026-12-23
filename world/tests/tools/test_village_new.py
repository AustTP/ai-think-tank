"""village_new provisioning extension (G6): env file, customer ledger call,
wait loop. Pure-function tests; the network steps are mocked.
"""
import argparse
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import importlib.util  # noqa: E402

_SPEC = importlib.util.spec_from_file_location(
    'village_new', os.path.join(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))),
        '..', 'tools', 'village_new.py'))
village_new = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(village_new)


def _args(**over):
    base = {'id': 'north', 'name': 'North', 'dsn': 'postgresql://h/db_north',
            'api_base': 'http://127.0.0.1:8938',
            'parent_url': 'http://parent:8937', 'port': None, 'host': None,
            'seed_roster': '', 'seed_director_map': '', 'seed_admin_ids': '',
            'customer': None, 'budget': 500.0, 'launchd': False, 'wait': 0}
    base.update(over)
    return argparse.Namespace(**base)


class EnvFileTests(unittest.TestCase):
    def test_env_file_written_with_seeds_and_0600(self):
        with tempfile.TemporaryDirectory() as tmp:
            village_new.WORLD = tmp  # the module constant the writer uses
            path = village_new._write_env_file(
                'north', _args(seed_roster='ven|Venus|x|Director'),
                'http://parent:8937', 'tok123')
            self.assertTrue(os.path.exists(path))
            self.assertEqual(oct(os.stat(path).st_mode & 0o777), '0o600')
            text = open(path).read()
            self.assertIn('THINK_TANK_VILLAGE=north', text)
            self.assertIn('THINK_TANK_SEED_ROSTER=ven|Venus|x|Director',
                          text)
            self.assertIn('THINK_TANK_PARENT_TOKEN=tok123', text)

    def test_env_file_skipped_without_seeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            village_new.WORLD = tmp
            path = village_new._write_env_file(
                'north', _args(), 'http://parent:8937', 'tok')
            text = open(path).read()
            self.assertNotIn('SEED_ROSTER', text)


class CustomerRegistrationTests(unittest.TestCase):
    def test_customer_posted_to_pilot_endpoint(self):
        captured = {}

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({'ok': True}).encode()

        def _fake_urlopen(req, timeout=10):
            captured.update(url=req.full_url, payload=json.loads(req.data))
            return _Resp()

        with mock.patch.object(village_new.urllib.request, 'urlopen',
                               side_effect=_fake_urlopen):
            rec = village_new._register_customer(
                'http://parent:8937', 'tok', 'north', 'Acme LLP', 250.0)
        self.assertEqual(rec, {'ok': True})
        self.assertTrue(captured['url'].endswith('/api/pilot/customers'))
        self.assertEqual(captured['payload']['budgetMonthUsd'], 250.0)
        self.assertEqual(captured['payload']['villageId'], 'north')

    def test_http_error_is_a_warning_not_a_crash(self):
        def _boom(*a, **k):
            raise HTTPError('url', 401, 'unauthorized', None, None)
        with mock.patch.object(village_new, '_post_json', side_effect=_boom):
            self.assertIsNone(village_new._register_customer(
                'http://parent:8937', 'tok', 'north', 'Acme LLP', 250.0))


class WaitLoopTests(unittest.TestCase):
    def test_wait_returns_on_alive(self):
        replies = [{'villages': [{'id': 'north', 'liveness': 'STALE'}]},
                   {'villages': [{'id': 'north', 'liveness': 'alive'}]}]

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(replies.pop(0)).encode()

        with mock.patch.object(village_new.urllib.request, 'urlopen',
                               side_effect=lambda *a, **k: _Resp()), \
                mock.patch.object(village_new.time, 'sleep'):
            self.assertTrue(village_new._wait_for_heartbeat(
                'http://parent:8937', 'tok', 'north', 10))

    def test_wait_times_out_without_alive(self):
        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(
                    {'villages': [{'id': 'north', 'liveness': 'STALE'}]}
                ).encode()

        with mock.patch.object(village_new.urllib.request, 'urlopen',
                               side_effect=lambda *a, **k: _Resp()), \
                mock.patch.object(village_new.time, 'sleep'), \
                mock.patch.object(village_new.time, 'time',
                                  side_effect=[0, 5, 10, 15, 20, 25]):
            self.assertFalse(village_new._wait_for_heartbeat(
                'http://parent:8937', 'tok', 'north', 10))


if __name__ == '__main__':
    unittest.main()
