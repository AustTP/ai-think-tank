"""Trace identity context (C2 substrate, core/tool_trace).

Hermetic: no DB, no network. Verifies the mint/ambient semantics the tool
loop and log_action rely on: ids are unique, a nested run joins the ambient
trace instead of forking, and the getters read the ambient context.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))))

from core import tool_trace


class ToolTraceTest(unittest.TestCase):
    def setUp(self):
        # Each test starts with a clean context; ContextVar defaults are
        # per-context, and unittest runs tests in one thread, so reset via
        # a fresh token set to None.
        self._token = tool_trace._CURRENT.set(None)

    def tearDown(self):
        tool_trace._CURRENT.reset(self._token)

    def test_minted_ids_are_unique_and_prefixed(self):
        a = tool_trace.mint_trace_id()
        b = tool_trace.mint_trace_id()
        self.assertTrue(a.startswith('tr-'))
        self.assertTrue(b.startswith('tr-'))
        self.assertNotEqual(a, b)

    def test_set_current_makes_getters_read_it(self):
        trace_id = tool_trace.mint_trace_id()
        tool_trace.set_current(trace_id, task_id='task-1')
        self.assertEqual(tool_trace.current_trace_id(), trace_id)
        self.assertEqual(tool_trace.current_task_id(), 'task-1')
        ctx = tool_trace.current()
        self.assertEqual(ctx, {'trace_id': trace_id, 'task_id': 'task-1',
                               'agent_id': None})

    def test_bind_round_carries_agent_id(self):
        # F3 (auditor pass 14): tool receipts could not be attributed to an
        # agent because the trace context never carried one.
        trace_id = tool_trace.mint_trace_id()
        token = tool_trace.bind_round(trace_id, task_id='task-1',
                                      agent_id='agent-a')
        try:
            ctx = tool_trace.current()
            self.assertEqual(ctx, {'trace_id': trace_id, 'task_id': 'task-1',
                                   'agent_id': 'agent-a'})
        finally:
            tool_trace.unbind_round(token)

    def test_nested_set_current_joins_the_existing_trace(self):
        outer = tool_trace.mint_trace_id()
        tool_trace.set_current(outer, task_id='task-1')
        inner_attempt = tool_trace.mint_trace_id()
        joined = tool_trace.set_current(inner_attempt, task_id='task-2')
        # The nested run must JOIN the round, not fork a new identity.
        self.assertEqual(joined, outer)
        self.assertEqual(tool_trace.current_trace_id(), outer)
        self.assertEqual(tool_trace.current_task_id(), 'task-1')

    def test_empty_context_reads_none(self):
        self.assertIsNone(tool_trace.current())
        self.assertIsNone(tool_trace.current_trace_id())
        self.assertIsNone(tool_trace.current_task_id())


if __name__ == '__main__':
    unittest.main()
