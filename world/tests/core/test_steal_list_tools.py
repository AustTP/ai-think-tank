"""The steal-list ask-tool dispatcher and the harness optimizer endpoints
(446_steal_list_api.py): the epistemics tool layering, self-scope rules,
harness category/page writes, and the operator-gated optimize/measure
cycle with its failure shapes."""
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

_TMP_DIR = None
_PATCHER = None
_KEY = 'key-ben'


class _FakeConn(object):
    pass


class _FakeDb(object):
    def __enter__(self):
        return _FakeConn()

    def __exit__(self, *exc):
        return False


def setUpModule():
    global _TMP_DIR, _PATCHER
    _TMP_DIR = tempfile.mkdtemp(prefix='think-tank-steal-tools-')
    _PATCHER = unittest.mock.patch.object(
        serve, 'DB_PATH', os.path.join(_TMP_DIR, 'test.db'))
    _PATCHER.start()
    serve.init_db()
    with serve._db() as conn:
        conn.execute('INSERT OR REPLACE INTO agent_keys (agent_id, '
                     'secret_key, created_at) VALUES (?, ?, ?)',
                     ('ben', _KEY, 0.0))


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP_DIR, ignore_errors=True)


def client():
    return TestClient(serve.app)


def _hdr():
    return {'X-Agent-Key': _KEY}


def _patch_db(fake=None):
    return unittest.mock.patch.object(serve, '_db', fake or _FakeDb)


class ToolQuery(unittest.TestCase):
    def test_query_formats_and_empty(self):
        view = {'id': 'i1', 'status': 'evidenced', 'independentSources': 2,
                'text': 'T' * 200}
        with unittest.mock.patch.object(
                serve.epistemics, 'query_items',
                return_value={'items': [view], 'source': 'index'}):
            out = serve._epistemics_tool('ada', {'action': 'query'})
        self.assertIn('1 item(s) [index]:', out)
        self.assertIn('- i1 (evidenced, 2 src)', out)
        self.assertIn('T' * 100, out)   # text clipped at 100 chars
        with unittest.mock.patch.object(
                serve.epistemics, 'query_items',
                return_value={'items': [], 'source': 'index'}):
            self.assertEqual(serve._epistemics_tool('ada',
                                                    {'action': 'query'}),
                             'No matching ledger items.')

    def test_replay_is_self_scoped(self):
        out = serve._epistemics_tool('ada', {'action': 'replay',
                                             'itemId': 'sam'})
        self.assertIn('replay is self-scoped', out)
        rendered = '[replay rendered]'
        with _patch_db(), \
            unittest.mock.patch.object(
                serve.agent_replay, 'replay',
                return_value={'frames': []}) as replay, \
            unittest.mock.patch.object(
                serve.agent_replay, 'render_text',
                return_value=rendered):
            out = serve._epistemics_tool(
                'ada', {'action': 'replay', 'windowS': '3600'})
        self.assertEqual(out, rendered)
        self.assertEqual(replay.call_args.kwargs['agent_id'], 'ada')
        self.assertEqual(replay.call_args.kwargs['limit'], 120)
        # empty itemId falls back to the caller
        with _patch_db(), \
            unittest.mock.patch.object(
                serve.agent_replay, 'replay',
                return_value={'frames': []}) as replay, \
            unittest.mock.patch.object(
                serve.agent_replay, 'render_text', return_value=''):
            serve._epistemics_tool('ada', {'action': 'replay'})
        self.assertEqual(replay.call_args.kwargs['agent_id'], 'ada')

    def test_evaluate_shapes(self):
        with unittest.mock.patch.object(
                serve.epistemics, 'evaluate_item',
                return_value={'evaluated': False,
                              'reason': 'unknown_item'}) as ev:
            out = serve._epistemics_tool('ada', {'action': 'evaluate',
                                                 'itemId': 'ghost'})
        self.assertEqual(out, 'epistemics: unknown_item')
        self.assertEqual(ev.call_args.kwargs['apply'], True)
        with unittest.mock.patch.object(
                serve.epistemics, 'evaluate_item',
                return_value={'evaluated': True, 'score': 61,
                              'reasons': ['two sources'],
                              'recommendation': 'keep',
                              'applied': True}):
            out = serve._epistemics_tool('ada', {'action': 'evaluate',
                                                 'itemId': 'i1'})
        self.assertIn('Score 61: two sources -> keep', out)
        self.assertIn('(applied: item is now evidenced', out)
        with unittest.mock.patch.object(
                serve.epistemics, 'evaluate_item',
                return_value={'evaluated': True, 'score': 10,
                              'reasons': [], 'recommendation': 'hold',
                              'applied': False}):
            out = serve._epistemics_tool('ada', {'action': 'evaluate',
                                                 'itemId': 'i1'})
        self.assertIn('no signals', out)
        self.assertNotIn('(applied', out)

    def test_investigate_is_self_scoped_and_records(self):
        out = serve._epistemics_tool('ada', {'action': 'investigate',
                                             'itemId': 'sam'})
        self.assertIn('investigate is self-scoped', out)
        ok = {'investigated': True, 'symptom': 'timeout',
              'hypothesis': 'too-short budgets',
              'question': {'id': 'q1'},
              'precursors': [{'action': 'browse'}]}
        with _patch_db(), \
            unittest.mock.patch.object(
                serve.seer, 'investigate_failure',
                return_value=ok) as inv:
            out = serve._epistemics_tool(
                'ada', {'action': 'investigate', 'itemId': 'ada',
                        'kind': 'infra', 'taskId': 't1',
                        'failureCount': '3'})
        self.assertIn('Investigation recorded (timeout)', out)
        self.assertIn('Hypothesis: too-short budgets', out)
        self.assertIn('q1', out)
        self.assertIn('browse', out)
        self.assertEqual(inv.call_args.args[0], 'ada')
        self.assertEqual(inv.call_args.kwargs['failure_count'], 3)
        with _patch_db(), \
            unittest.mock.patch.object(
                serve.seer, 'investigate_failure',
                return_value={'investigated': False,
                              'reason': 'quiet window'}):
            out = serve._epistemics_tool('ada', {'action': 'investigate',
                                                 'itemId': 'ada'})
        self.assertEqual(out, 'seer: quiet window')

    def test_unknown_action_falls_to_the_original_tool(self):
        with unittest.mock.patch.object(
                serve, '_epistemics_tool_orig',
                return_value='original tool') as orig:
            out = serve._epistemics_tool('ada', {'action': 'sources'})
        self.assertEqual(out, 'original tool')
        self.assertEqual(orig.call_args.args, ('ada', {'action': 'sources'}))


class HarnessSeams(unittest.TestCase):
    def setUp(self):
        self.state = {'wiki': {}}

    def test_category_created_once(self):
        cats = serve._ensure_harness_category(self.state, 'ben')
        self.assertEqual(cats['harness']['order'], 85)
        again = serve._ensure_harness_category(self.state, 'ben')
        self.assertIs(again, cats)

    def test_apply_registry_page_writes_sim_and_disk(self):
        proposal = {'pageId': 'h1', 'title': 'Retry doctrine',
                    'body': 'B', 'symptomKey': 'timeout'}
        record = {'id': 'h1', 'title': 'Retry doctrine', 'version': 1}
        calls = []
        with unittest.mock.patch('sim.village_of_agent',
                                 return_value='v1') as voa, \
            unittest.mock.patch(
                'sim.wiki_write_page',
                return_value=(record, True)) as wwp, \
            unittest.mock.patch(
                'sim.record_memory_provenance') as rmp, \
            unittest.mock.patch.object(
                serve, '_wiki_page_target',
                return_value=os.path.join(_TMP_DIR, 'h1.md')), \
            unittest.mock.patch.object(
                serve, '_write_file',
                side_effect=lambda p, b: calls.append((p, b))):
            out = serve._apply_registry_page(self.state, proposal, 'ben')
        self.assertEqual(out, record)
        self.assertEqual(wwp.call_args.kwargs['village_id'], 'v1')
        self.assertEqual(wwp.call_args.kwargs['owner'], 'ben')
        self.assertEqual(wwp.call_args.kwargs['scope'], 'team')
        self.assertTrue(os.path.isdir(_TMP_DIR))
        self.assertEqual(len(calls), 1)
        self.assertEqual(voa.call_count, 1)
        self.assertEqual(rmp.call_count, 1)

    def test_apply_registry_page_refuses_when_write_fails(self):
        proposal = {'pageId': 'h1', 'title': 'T', 'body': 'B',
                    'symptomKey': 'k'}
        with unittest.mock.patch('sim.village_of_agent',
                                 return_value='v1'), \
            unittest.mock.patch('sim.wiki_write_page',
                                return_value=(None, False)), \
            unittest.mock.patch('sim.record_memory_provenance'), \
            unittest.mock.patch.object(serve, '_wiki_page_target',
                                       return_value=None):
            self.assertIsNone(
                serve._apply_registry_page(self.state, proposal, 'ben'))


class HarnessEndpoints(unittest.TestCase):
    def _gate(self, ok=True, actor='ben'):
        return unittest.mock.patch.object(
            serve, '_operator_gate', return_value=(ok, actor))

    def test_requires_operator(self):
        with self._gate(ok=False):
            r = client().post('/api/harness/optimize', json={}, headers=_hdr())
            self.assertEqual(r.status_code, 401)
            r = client().post('/api/harness/measure', json={}, headers=_hdr())
            self.assertEqual(r.status_code, 401)

    def test_optimize_proposal_only_and_no_proposal(self):
        with self._gate(), \
            unittest.mock.patch.object(
                serve.harness_optimizer, 'propose',
                return_value={'proposed': False, 'reason': 'quiet'}):
            r = client().post('/api/harness/optimize', json={}, headers=_hdr())
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()['proposed'])
        with self._gate(), \
            unittest.mock.patch.object(
                serve.harness_optimizer, 'propose',
                return_value={'proposed': True, 'pageId': 'h1',
                              'itemId': 'i1', 'symptomKey': 'k'}), \
            unittest.mock.patch.object(
                serve, 'get_state_from_db', return_value=None):
            r = client().post('/api/harness/optimize', json={}, headers=_hdr())
        self.assertEqual(r.status_code, 503)
        with self._gate(), \
            unittest.mock.patch.object(
                serve.harness_optimizer, 'propose',
                return_value={'proposed': True, 'pageId': 'h1',
                              'itemId': 'i1', 'symptomKey': 'k'}):
            r = client().post('/api/harness/optimize',
                              json={'apply': False}, headers=_hdr())
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()['applied'])

    def test_optimize_applies_and_marks(self):
        proposal = {'proposed': True, 'pageId': 'h1', 'itemId': 'i1',
                    'symptomKey': 'timeout'}
        record = {'id': 'h1', 'title': 'T'}
        adoption = {'pageVersion': 1}
        with self._gate(), \
            unittest.mock.patch.object(
                serve.harness_optimizer, 'propose',
                return_value=proposal), \
            unittest.mock.patch.object(
                serve.harness_optimizer, 'mark_applied',
                return_value=adoption) as mark, \
            unittest.mock.patch.object(
                serve, 'get_state_from_db',
                return_value={'wiki': {}}), \
            unittest.mock.patch.object(
                serve, 'save_state_to_db') as save, \
            unittest.mock.patch.object(
                serve, '_apply_registry_page',
                return_value=record):
            r = client().post('/api/harness/optimize', json={}, headers=_hdr())
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body['applied'])
        self.assertEqual(body['adoption'], adoption)
        mark.assert_called_once()
        save.assert_called_once()

    def test_optimize_page_failure_is_500(self):
        proposal = {'proposed': True, 'pageId': 'h1', 'itemId': 'i1',
                    'symptomKey': 'timeout'}
        with self._gate(), \
            unittest.mock.patch.object(
                serve.harness_optimizer, 'propose',
                return_value=proposal), \
            unittest.mock.patch.object(
                serve, 'get_state_from_db',
                return_value={'wiki': {}}), \
            unittest.mock.patch.object(
                serve, 'save_state_to_db'), \
            unittest.mock.patch.object(
                serve, '_apply_registry_page', return_value=None):
            r = client().post('/api/harness/optimize', json={}, headers=_hdr())
        self.assertEqual(r.status_code, 500)

    def test_measure_passes_the_window_through(self):
        with self._gate(), \
            unittest.mock.patch.object(
                serve.harness_optimizer, 'measure',
                return_value={'measured': 0}) as meas:
            r = client().post('/api/harness/measure',
                              json={'windowS': 7200}, headers=_hdr())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(meas.call_args.kwargs['window_s'], 7200)
        self.assertEqual(r.json(), {'measured': 0})


if __name__ == '__main__':
    unittest.main()
