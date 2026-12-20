"""Second fast-path test file: the stages and helpers the first file
does not touch (price observation, log facts, executor failure paths,
model degradation, env parsing, lane log internals)."""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))), 'server'))
import fast_path  # noqa: E402
from tests.core.test_fast_path import FastPathBase  # noqa: E402


class EnvFile(unittest.TestCase):
    def test_parses_quotes_comments_and_skips(self):
        path = os.path.join(self._tmp(), 'env')
        with open(path, 'w') as f:
            f.write('# comment\n\n'
                    'A=plain\n'
                    'B="quoted"\n'
                    "C='single'\n"
                    'nonsense line\n'
                    '  D = spaced  \n')
        env = fast_path._load_env_file(path)
        self.assertEqual(env, {'A': 'plain', 'B': 'quoted', 'C': 'single',
                               'D': 'spaced'})

    def test_missing_file_is_empty(self):
        self.assertEqual(fast_path._load_env_file('/nonexistent/env'), {})

    @staticmethod
    def _tmp():
        import tempfile
        return tempfile.mkdtemp(prefix='fp-env-')


class PriceSpot(FastPathBase):
    def _stage(self):
        lane = fast_path.Lane(
            {'name': 'markets-px', 'enabled': True, 'cadence_s': 60,
             'pipeline': [{'kind': 'price_spot',
                           'symbols': ['BTC-USD', 'ETH-USD']}]},
            self.log, self.model)
        return lane.stages[0]

    def test_happy_parses_and_collects(self):
        stage = self._stage()

        class R:
            def __init__(self, url):
                self.url = url

            def raise_for_status(self):
                pass

            def json(self):
                symbol = self.url.split('/prices/')[1].split('/')[0]
                return {'data': {'amount': {'BTC-USD': 101.0,
                                            'ETH-USD': 100.0}[symbol]}}
        stage._client = unittest.mock.MagicMock()

        async def fake_get(url):
            return R(url)
        stage._client.get = fake_get
        facts = {}
        asyncio.run(stage.run(facts))
        self.assertEqual(facts['prices'],
                         {'BTC-USD': 101.0, 'ETH-USD': 100.0})

    def test_bad_symbol_logs_degraded_and_survives(self):
        stage = self._stage()

        class R:
            def raise_for_status(self):
                raise RuntimeError('upstream down')

            def json(self):
                return {}
        stage._client = unittest.mock.MagicMock()
        stage._client.get = _async(lambda url: R())
        facts = {}
        asyncio.run(stage.run(facts))
        self.assertEqual(facts['prices'], {})
        events = [e for e in self._events('markets-px')
                  if e['kind'] == 'price_degraded']
        self.assertEqual(len(events), 2)   # both symbols degraded


def _async(fn):
    async def wrapped(*a, **k):
        return fn(*a, **k)
    return wrapped


class LogFacts(FastPathBase):
    def test_records_the_cycle_facts_verbatim(self):
        lane = fast_path.Lane(
            {'name': 'watch-log', 'enabled': True, 'cadence_s': 60,
             'pipeline': [{'kind': 'log'}]},
            self.log, self.model)
        facts = {'observations': [{'n': 1}], 'anything': 'goes'}
        asyncio.run(lane.stages[0].run(facts))
        events = [e for e in self._events('watch-log')
                  if e['kind'] == 'facts']
        self.assertEqual(events[0]['payload']['anything'], 'goes')


class VpsExecutorPaths(FastPathBase):
    def _executor(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = os.path.join(tmp, 'key')
            kh = os.path.join(tmp, 'known_hosts')
            open(key, 'w').write('KEY')
            open(kh, 'w').write('pin')
            return fast_path.VpsExecutor({
                'host': 'vps.example', 'user': 'worker', 'key_path': key,
                'known_hosts': kh}), tmp

    def test_missing_pieces_are_listed(self):
        ex = fast_path.VpsExecutor({})
        self.assertIn('host/user', ex.missing())
        self.assertIn('key_path (must exist on this machine)',
                      ex.missing())
        self.assertIn('known_hosts (pin it', ex.missing()[2])

    def test_timeout_returns_error_receipt(self):
        ex, _ = self._executor()
        with unittest.mock.patch.object(
                subprocess, 'run',
                side_effect=subprocess.TimeoutExpired(cmd='ssh', timeout=5)):
            out = ex.run('anything', timeout_s=5)
        self.assertIsNone(out['exit_code'])
        self.assertIn('timeout after 5s', out['error'])

    def test_generic_failure_returns_error_receipt(self):
        ex, _ = self._executor()
        with unittest.mock.patch.object(
                subprocess, 'run', side_effect=OSError('no ssh')):
            out = ex.run('anything')
        self.assertIsNone(out['exit_code'])
        self.assertIn('no ssh', out['error'])

    def test_success_caps_captured_output(self):
        ex, _ = self._executor()
        proc = unittest.mock.MagicMock()
        proc.returncode = 0
        proc.stdout = 'x' * 30000
        proc.stderr = 'e' * 10000
        with unittest.mock.patch.object(subprocess, 'run',
                                        return_value=proc):
            out = ex.run('anything')
        self.assertEqual(len(out['stdout']), 20000)
        self.assertEqual(len(out['stderr']), 8000)


class ModelDegradation(FastPathBase):
    def test_no_key_returns_none(self):
        with unittest.mock.patch.object(fast_path, 'OPENROUTER_API_KEY',
                                        ''):
            self.assertIsNone(asyncio.run(self.model.ask(
                'lane', 'agent', 'sys', 'user')))

    def test_http_failure_logs_degraded(self):
        model = self.model
        model.client = unittest.mock.MagicMock()

        async def fake_post(*a, **k):
            raise RuntimeError('429 forever')
        model.client.post = fake_post
        with unittest.mock.patch.object(fast_path, 'OPENROUTER_API_KEY',
                                        'sk'):
            out = asyncio.run(model.ask('lane-a', 'agent', 'sys', 'user'))
        self.assertIsNone(out)
        events = [e for e in self._events('lane-a')
                  if e['kind'] == 'model_degraded']
        self.assertIn('429 forever', events[0]['payload']['error'])

    def test_happy_call_records_cost_and_returns_text(self):
        model = self.model
        model.client = unittest.mock.MagicMock()

        class R:
            def raise_for_status(self):
                pass

            def json(self):
                return {'choices': [{'message': {'content': 'the analysis'}}],
                        'usage': {'cost': 0.0123}}
        model.client.post = _async(lambda *a, **k: R())
        with unittest.mock.patch.object(fast_path, 'OPENROUTER_API_KEY',
                                        'sk'):
            out = asyncio.run(model.ask('lane-a', 'agent', 'sys', 'user'))
        self.assertEqual(out, 'the analysis')
        events = [e for e in self._events('lane-a')
                  if e['kind'] == 'model_call']
        self.assertEqual(events[0]['payload']['cost'], 0.0123)


class LaneLogInternals(FastPathBase):
    def test_head_and_recent_scoping(self):
        self.log.emit('lane-a', 'ag', 'kind1', {'v': 1})
        self.log.emit('lane-b', 'ag', 'kind2', {'v': 2})
        self._drain()
        head = self.log.head()
        self.assertTrue(head['id'] >= 2)
        self.assertEqual(len(head['hash']), 64)
        self.assertEqual([e['kind'] for e in self.log.recent(lane='lane-a')],
                         ['kind1'])
        # recent returns newest-first; unscoped results include the
        # housekeeping '__sync__' lane
        kinds = [e['kind'] for e in self.log.recent(limit=10)]
        self.assertEqual([k for k in kinds if k != 'sync'],
                         ['kind2', 'kind1'])
        # verify returns [] when the chain is intact
        self.assertEqual(self.log.verify(), [])

    def test_save_and_load_state_roundtrip(self):
        self.log.save_state('lane-x', {'n': 7})
        self.assertEqual(self.log.load_state('lane-x'), {'n': 7})
        self.assertEqual(self.log.load_state('lane-missing', {'d': 1}),
                         {'d': 1})

    def test_build_lanes_reports_rejections_and_continues(self):
        cfg = {'lanes': [
            {'name': 'good', 'enabled': False, 'cadence_s': 60,
             'pipeline': [{'kind': 'log'}]},
            {'name': 'good', 'enabled': False, 'cadence_s': 60,
             'pipeline': [{'kind': 'log'}]},
            {'name': 'bad-kind', 'enabled': False, 'cadence_s': 60,
             'pipeline': [{'kind': 'nope'}]},
        ]}
        lanes = fast_path.build_lanes(cfg, self.log, self.model)
        self.assertEqual([l.name for l in lanes], ['good'])
        self._drain()
        events = self.log.recent(lane='system', limit=50)
        rejects = [e for e in reversed(events)
                   if e['kind'] == 'lane_rejected']
        self.assertEqual(len(rejects), 2)
        self.assertIn('duplicate lane name', rejects[0]['payload']['error'])


if __name__ == '__main__':
    unittest.main()
