"""Free-pool empty-success pivot (operator, 2026-12-30): a free dial that
answers HTTP 200 with NO content and no tool calls is a FAILED attempt --
the fallback chain serves the call from the free alternates or the band's
PAID pick, and the (agent, band) paid ladder marks paid-next. Handing the
executor an empty body is what closed the deer-flow ratifier (task-48399)
with "the model call returned nothing usable" and nothing done."""
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-fpempty-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
        LIBRARY_DIR=os.path.join(_TMP, 'library'),
        PASSPORT_PATH=os.path.join(_TMP, 'library', '.passport.json'),
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


def _resp(content=''):
    return {'choices': [{'finish_reason': 'stop',
                         'message': {'role': 'assistant',
                                     'content': content}}],
            'usage': {'cost': 0.0}}


def _free_provider():
    return {'provider': 'openrouter', 'free': True, 'is_custom': True,
            'openrouter_free': True, 'base_url': 'https://example.invalid',
            'model': 'some/free-model', 'api_key': 'k'}


class FreeRouteEmptySuccessTests(unittest.TestCase):
    def setUp(self):
        serve._FREE_PAID_LADDER.clear()

    def tearDown(self):
        serve._FREE_PAID_LADDER.clear()

    def test_empty_200_on_a_free_route_fails_and_marks_the_paid_ladder(self):
        provider = _free_provider()
        serve._FREE_POOL_ACTOR_AGENT.set('leo-test')
        with unittest.mock.patch.object(
                serve, '_model_provider_for', return_value=provider), \
             unittest.mock.patch.object(
                 serve, '_openrouter_chat_post', return_value=_resp('')), \
             unittest.mock.patch.object(
                 serve, 'record_model_result', lambda *a, **k: None), \
             unittest.mock.patch.object(
                 serve, '_note_api_key_success', lambda *a, **k: None), \
             unittest.mock.patch.object(
                 serve, 'log_action', lambda *a, **k: None), \
             unittest.mock.patch.object(
                 serve, '_freepool_note_rejected', lambda *a, **k: None):
            with self.assertRaises(RuntimeError) as ctx:
                serve._call_openrouter_once_sync(
                    '@freepool:low:openrouter-free',
                    [{'role': 'user', 'content': 'q'}], 300)
        self.assertIn('empty content', str(ctx.exception))
        self.assertTrue(serve._free_ladder_marked('low'),
                        'the paid ladder must mark this (agent, band) so the '
                        'next attempt dials the paid pick')

    def test_nonempty_free_reply_stays_a_success(self):
        provider = _free_provider()
        serve._FREE_POOL_ACTOR_AGENT.set('leo-test')
        with unittest.mock.patch.object(
                serve, '_model_provider_for', return_value=provider), \
             unittest.mock.patch.object(
                 serve, '_openrouter_chat_post',
                 return_value=_resp('a real answer')), \
             unittest.mock.patch.object(
                 serve, 'record_model_result', lambda *a, **k: None), \
             unittest.mock.patch.object(
                 serve, '_note_api_key_success', lambda *a, **k: None), \
             unittest.mock.patch.object(
                 serve, 'log_action', lambda *a, **k: None):
            out = serve._call_openrouter_once_sync(
                '@freepool:low:openrouter-free',
                [{'role': 'user', 'content': 'q'}], 300)
        self.assertEqual(out, _resp('a real answer'))
        self.assertFalse(serve._free_ladder_marked('low'),
                         'a successful free dial clears the ladder mark')

    def test_tool_calls_only_reply_is_not_empty(self):
        provider = _free_provider()
        serve._FREE_POOL_ACTOR_AGENT.set('leo-test')
        result = _resp('')
        result['choices'][0]['message']['tool_calls'] = [
            {'id': 'c1', 'function': {'name': 't', 'arguments': '{}'}}]
        with unittest.mock.patch.object(
                serve, '_model_provider_for', return_value=provider), \
             unittest.mock.patch.object(
                 serve, '_openrouter_chat_post', return_value=result), \
             unittest.mock.patch.object(
                 serve, 'record_model_result', lambda *a, **k: None), \
             unittest.mock.patch.object(
                 serve, '_note_api_key_success', lambda *a, **k: None), \
             unittest.mock.patch.object(
                 serve, 'log_action', lambda *a, **k: None):
            out = serve._call_openrouter_once_sync(
                '@freepool:low:openrouter-free',
                [{'role': 'user', 'content': 'q'}], 300)
        self.assertIs(out, result)

    def test_paid_route_empty_reply_stays_the_callers_problem(self):
        provider = {'provider': 'straitly', 'free': False, 'is_custom': True,
                    'base_url': 'https://example.invalid',
                    'model': 'paid/model', 'api_key': 'k'}
        serve._FREE_POOL_ACTOR_AGENT.set('leo-test')
        with unittest.mock.patch.object(
                serve, '_model_provider_for', return_value=provider), \
             unittest.mock.patch.object(
                 serve, '_openrouter_chat_post', return_value=_resp('')), \
             unittest.mock.patch.object(
                 serve, 'record_model_result', lambda *a, **k: None), \
             unittest.mock.patch.object(
                 serve, '_note_api_key_success', lambda *a, **k: None), \
             unittest.mock.patch.object(
                 serve, 'log_action', lambda *a, **k: None):
            out = serve._call_openrouter_once_sync(
                'paid/model', [{'role': 'user', 'content': 'q'}], 300)
        self.assertEqual(out, _resp(''))
        self.assertFalse(serve._free_ladder_marked('low'))


if __name__ == '__main__':
    unittest.main()
