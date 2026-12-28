"""Tool-selection feedback (2026-12-28): the loop is the only place that
knows both what the model was offered and what it actually called. Covered
here: malformed argument JSON never executes the tool (mirrors the
truncated-call handling); a model that keeps reaching for unoffered tools
gets the real menu attached to tool results; and repeated unknown-name calls
escalate the model exactly once when the caller configured a chain --
spend only on the failure path.

Hermetic: the model call (_post_openrouter_raw) is mocked; no network, DB
writes land in a throwaway temp file.
"""
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve  # noqa: E402

_TMP_DIR = None
_PATCHER = None


def setUpModule():
    global _TMP_DIR, _PATCHER
    _TMP_DIR = tempfile.mkdtemp(prefix='think tank-tool-feedback-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP_DIR, 'test.db'),
        THINK_TANK_DIR=_TMP_DIR,
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP_DIR, ignore_errors=True)


_TOOL = {'type': 'function', 'function': {
    'name': 'search_web',
    'parameters': {'type': 'object', 'properties': {'query': {'type': 'string'}},
                   'required': ['query']}}}


def _tool_call(name, args_json='{}', cid='c1'):
    return {'id': cid, 'type': 'function',
            'function': {'name': name, 'arguments': args_json}}


class MalformedArgumentJson(unittest.TestCase):
    def test_malformed_arguments_are_never_executed_and_tell_the_model(self):
        # The upstream sanitizer (2026-10-25) repairs EVERY invalid argument
        # JSON -- truncation AND plain garbage -- and the loop then refuses to
        # run the repaired-away call, telling the model what happened. Pin
        # that contract for non-truncation garbage too: a weak model that
        # emits '{"query": "x", broken]' must get a NOT-run result, never a
        # silently-empty-args execution.
        executed = []

        def fake_post(model, messages, tools=None, max_tokens=None, tool_choice=None):
            n = len([m for m in messages if m.get('role') == 'tool'])
            if n == 0:
                return {'choices': [{'message': {'role': 'assistant', 'content': None,
                        'tool_calls': [_tool_call('search_web', '{"query": "x", broken]')]}}]}
            return {'choices': [{'message': {'role': 'assistant', 'content': 'settled'}}]}

        with unittest.mock.patch.object(serve, '_post_openrouter_raw', side_effect=fake_post):
            text, transcript = serve._call_agent_tool_loop(
                'm', [{'role': 'user', 'content': 'q'}], [_TOOL],
                lambda n, a: executed.append((n, a)) or 'ran',
                return_transcript=True)
        self.assertEqual(executed, [])  # the unparseable call never ran
        self.assertEqual(text, 'settled')
        tool_msg = [m for m in transcript if m.get('role') == 'tool'][0]['content']
        self.assertIn('NOT run', tool_msg)

    def test_valid_arguments_still_execute(self):
        executed = []

        def fake_post(model, messages, tools=None, max_tokens=None, tool_choice=None):
            n = len([m for m in messages if m.get('role') == 'tool'])
            if n == 0:
                return {'choices': [{'message': {'role': 'assistant', 'content': None,
                        'tool_calls': [_tool_call('search_web', '{"query": "x"}')]}}]}
            return {'choices': [{'message': {'role': 'assistant', 'content': 'done'}}]}

        with unittest.mock.patch.object(serve, '_post_openrouter_raw', side_effect=fake_post):
            serve._call_agent_tool_loop(
                'm', [{'role': 'user', 'content': 'q'}], [_TOOL],
                lambda n, a: executed.append((n, a)) or 'ok')
        self.assertEqual(executed, [('search_web', {'query': 'x'})])


class UnknownToolMenu(unittest.TestCase):
    def test_menu_attaches_to_results_after_two_unknown_calls(self):
        def fake_post(model, messages, tools=None, max_tokens=None, tool_choice=None):
            n = len([m for m in messages if m.get('role') == 'tool'])
            if n < 2:
                return {'choices': [{'message': {'role': 'assistant', 'content': None,
                        'tool_calls': [_tool_call('browse_pagee', '{}',
                                                  'c%d' % (n + 1))]}}]}
            return {'choices': [{'message': {'role': 'assistant', 'content': 'settled'}}]}

        with unittest.mock.patch.object(serve, '_post_openrouter_raw', side_effect=fake_post):
            text, transcript = serve._call_agent_tool_loop(
                'm', [{'role': 'user', 'content': 'q'}], [_TOOL],
                lambda n, a: 'page text', return_transcript=True)
        self.assertEqual(text, 'settled')
        results = [m['content'] for m in transcript if m.get('role') == 'tool']
        # First miss: the plain result (the executor's own unknown-tool error
        # is the per-call correction). Second miss and every result after it
        # in this run carry the real menu.
        self.assertEqual(results[0], 'page text')
        self.assertTrue(results[1].startswith('Valid tools: search_web'))
        self.assertIn('page text', results[1])

    def test_valid_tool_results_are_untouched(self):
        def fake_post(model, messages, tools=None, max_tokens=None, tool_choice=None):
            n = len([m for m in messages if m.get('role') == 'tool'])
            if n == 0:
                return {'choices': [{'message': {'role': 'assistant', 'content': None,
                        'tool_calls': [_tool_call('search_web', '{"query": "x"}')]}}]}
            return {'choices': [{'message': {'role': 'assistant', 'content': 'done'}}]}

        with unittest.mock.patch.object(serve, '_post_openrouter_raw', side_effect=fake_post):
            _text, transcript = serve._call_agent_tool_loop(
                'm', [{'role': 'user', 'content': 'q'}], [_TOOL],
                lambda n, a: 'search results', return_transcript=True)
        results = [m['content'] for m in transcript if m.get('role') == 'tool']
        self.assertEqual(results, ['search results'])

    def test_policy_denials_do_not_count_or_attach_the_menu(self):
        def fake_post(model, messages, tools=None, max_tokens=None, tool_choice=None):
            n = len([m for m in messages if m.get('role') == 'tool'])
            if n < 3:
                return {'choices': [{'message': {'role': 'assistant', 'content': None,
                        'tool_calls': [_tool_call('search_web', '{"query": "x"}',
                                                  'c%d' % (n + 1))]}}]}
            return {'choices': [{'message': {'role': 'assistant', 'content': 'settled'}}]}

        with unittest.mock.patch.object(serve, '_post_openrouter_raw', side_effect=fake_post):
            _text, transcript = serve._call_agent_tool_loop(
                'm', [{'role': 'user', 'content': 'q'}], [_TOOL],
                lambda n, a: 'ran', max_iterations=4, return_transcript=True,
                conversation_policy=lambda name: False)
        results = [m['content'] for m in transcript if m.get('role') == 'tool']
        self.assertEqual(len(results), 3)
        for r in results:
            self.assertNotIn('Valid tools:', r)  # a known-but-denied tool is not a selection error
            self.assertIn('commit-tier tool', r)


class UnknownToolEscalation(unittest.TestCase):
    def _drive(self, model, escalate_model):
        seen_models = []

        def fake_post(m, messages, tools=None, max_tokens=None, tool_choice=None):
            seen_models.append(m)
            n = len([x for x in messages if x.get('role') == 'tool'])
            if n < 3:
                return {'choices': [{'message': {'role': 'assistant', 'content': None,
                        'tool_calls': [_tool_call('browse_pagee', '{}',
                                                  'c%d' % (n + 1))]}}]}
            return {'choices': [{'message': {'role': 'assistant', 'content': 'settled'}}]}

        with unittest.mock.patch.object(serve, '_post_openrouter_raw', side_effect=fake_post):
            serve._call_agent_tool_loop(
                model, [{'role': 'user', 'content': 'q'}], [_TOOL],
                lambda n, a: 'x', max_iterations=5,
                escalate_model=escalate_model)
        return seen_models

    def test_repeated_unknown_calls_escalate_once_to_the_strongest(self):
        self.assertEqual(self._drive('low', ['mid', 'high']),
                         ['low', 'low', 'high', 'high'])

    def test_no_chain_means_no_escalation(self):
        self.assertEqual(self._drive('low', None),
                         ['low', 'low', 'low', 'low'])

    def test_already_on_the_strongest_model_stays(self):
        self.assertEqual(self._drive('high', ['high']),
                         ['high', 'high', 'high', 'high'])


if __name__ == '__main__':
    unittest.main()
