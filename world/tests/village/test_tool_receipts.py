"""Tool receipts + ambient trace correlation (C1/C2 substrate).

Hermetic, modeled on test_ask_tool_loop.py: the model call and the DB are
mocked/sandboxed. Verifies that one run of _call_agent_tool_loop
(1) writes one receipt per tool call with the sha256 + byte count of the
    output the model actually saw,
(2) writes a receipt for a policy-denied commit-tier call,
(3) stamps the ambient trace_id onto action_log rows written inside the
    run, and
(4) joins nested loops in the same round to ONE trace id.
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve


def _tool_call(name, args_json):
    return {'id': 'call_1', 'type': 'function',
            'function': {'name': name, 'arguments': args_json}}


_TMP_DIR = None
_PATCHER = None


def setUpModule():
    global _TMP_DIR, _PATCHER
    _TMP_DIR = tempfile.mkdtemp(prefix='think tank-receipt-test-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP_DIR, 'test.db'),
        THINK_TANK_DIR=_TMP_DIR,
        AGENTS_DIR=os.path.join(_TMP_DIR, 'agents'),
        LIBRARY_DIR=os.path.join(_TMP_DIR, 'library'),
        PASSPORT_PATH=os.path.join(_TMP_DIR, 'library', '.passport.json'),
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP_DIR, ignore_errors=True)


def _receipts():
    # The loop writes through the patched serve.DB_PATH global (the module
    # setUp temp DB), NOT the THINK_TANK_DB copy the tests/conftest.py
    # session fixture hands to unpatched tests. Read the same file.
    conn = sqlite3.connect(serve.DB_PATH)
    try:
        rows = conn.execute(
            'SELECT ts, trace_id, task_id, tool, ok, status, output_sha256, '
            'output_bytes, error FROM tool_receipts ORDER BY id').fetchall()
    finally:
        conn.close()
    return rows


def _run_loop(executor, calls, policy=None, task_id='task-100'):
    """Drive one tool-loop run with a scripted model: every entry in
    `calls` is one turn; the last one settles with plain text."""
    turns = {'n': 0}

    def fake_post(model, messages, tools=None, max_tokens=None, tool_choice=None):
        turns['n'] += 1
        if turns['n'] <= len(calls):
            return {'choices': [{'message': {'role': 'assistant', 'content': None,
                                             'tool_calls': [calls[turns['n'] - 1]]}}]}
        return {'choices': [{'message': {'role': 'assistant', 'content': 'done.'}}]}

    with unittest.mock.patch.object(serve, '_post_openrouter_raw', side_effect=fake_post):
        return serve._call_agent_tool_loop(
            'test-model', [{'role': 'user', 'content': 'go'}],
            [], executor, max_iterations=5, task_id=task_id,
            return_transcript=True, conversation_policy=policy)


class ToolReceipts(unittest.TestCase):
    def setUp(self):
        # One temp DB for the whole module (setUpModule); each test starts
        # from an empty receipt/action ledger so row-count assertions hold.
        conn = sqlite3.connect(serve.DB_PATH)
        try:
            conn.execute('DELETE FROM tool_receipts')
            conn.execute("DELETE FROM action_log WHERE action='executor_side_effect'")
            conn.commit()
        finally:
            conn.close()

    def test_executed_call_writes_receipt_with_output_digest(self):
        def executor(name, args):
            return 'the model saw exactly this'

        _run_loop(executor, [_tool_call('search_library', '{}')])
        rows = _receipts()
        self.assertEqual(len(rows), 1)
        (ts, trace_id, task_id, tool, ok, status, sha, nbytes, err) = rows[0]
        self.assertEqual(tool, 'search_library')
        self.assertEqual(ok, 1)
        self.assertEqual(status, 'ok')
        self.assertEqual(task_id, 'task-100')
        self.assertTrue(trace_id and trace_id.startswith('tr-'))
        import hashlib
        expected = hashlib.sha256(b'the model saw exactly this').hexdigest()
        self.assertEqual(sha, expected)
        self.assertEqual(nbytes, len(b'the model saw exactly this'))
        self.assertIsNone(err)

    def test_policy_denial_writes_a_refused_receipt(self):
        def executor(name, args):
            raise AssertionError('a denied tool must never execute')

        def policy(name):
            return False  # every tool is commit-tier and unapproved

        _run_loop(executor, [_tool_call('self_edit', '{}')], policy=policy)
        rows = _receipts()
        self.assertEqual(len(rows), 1)
        (ts, trace_id, task_id, tool, ok, status, sha, nbytes, err) = rows[0]
        self.assertEqual(tool, 'self_edit')
        self.assertEqual(ok, 0)
        self.assertEqual(status, 'policy_denied')
        self.assertIsNone(sha)
        self.assertTrue(err)

    def test_raised_tool_writes_a_failed_receipt(self):
        # The loop surfaces tool exceptions to the model as a __TOOL_ERROR__
        # tool-result (it never crashes the run on one bad call); the
        # receipt must still record the failure before that conversion.
        def executor(name, args):
            raise RuntimeError('sandbox exploded')

        text, transcript = _run_loop(executor,
                                     [_tool_call('execute_script', '{}')])
        rows = _receipts()
        self.assertEqual(len(rows), 1)
        (ts, trace_id, task_id, tool, ok, status, sha, nbytes, err) = rows[0]
        self.assertEqual(tool, 'execute_script')
        self.assertEqual(ok, 0)
        self.assertEqual(status, 'raised')
        self.assertIn('sandbox exploded', err)
        tool_msgs = [m for m in transcript if m.get('role') == 'tool']
        self.assertTrue(any('__TOOL_ERROR__' in str(m.get('content', ''))
                            for m in tool_msgs))

    def test_loops_inside_one_bound_round_share_one_trace(self):
        # The sim dispatch binds ONE trace per task round; the spike
        # reflection wrapper's repeated loop calls inside that round must
        # all JOIN it. A bare loop call with no ambient round mints fresh
        # (the ask lane: one trace per request).
        from core import tool_trace

        def executor(name, args):
            return 'ok'

        token = tool_trace.bind_round(tool_trace.mint_trace_id(),
                                      task_id='task-200')
        _run_loop(executor, [_tool_call('search_library', '{}')],
                  task_id='task-200')
        _run_loop(executor, [_tool_call('search_library', '{}')],
                  task_id='task-200')
        round_rows = _receipts()
        tool_trace.unbind_round(token)
        _run_loop(executor, [_tool_call('search_library', '{}')],
                  task_id='task-400')
        rows = _receipts()
        # Both in-round receipts share the round trace; the post-round bare
        # call minted its own.
        self.assertEqual(len(round_rows), 2)
        self.assertEqual(round_rows[0][1], round_rows[1][1])
        self.assertEqual(len(rows), 3)
        self.assertNotEqual(rows[2][1], round_rows[0][1])

    def test_new_dispatch_thread_gets_a_fresh_trace(self):
        # A separate dispatch runs in its own thread (sim._dispatch_content_work
        # fans out per task): a fresh context means a fresh round identity.
        import threading

        box = {}

        def run_in_thread():
            def executor(name, args):
                return 'ok'
            _run_loop(executor, [_tool_call('search_library', '{}')],
                      task_id='task-300')
            box['rows'] = _receipts()

        _run_loop(lambda n, a: 'ok', [_tool_call('search_library', '{}')],
                  task_id='task-100')
        main_rows = _receipts()
        t = threading.Thread(target=run_in_thread)
        t.start()
        t.join()
        rows = _receipts()
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0][1], rows[1][1])
        self.assertTrue(box['rows'][0][1].startswith('tr-'))

    def test_run_logs_its_offered_toolbelt_once(self):
        # Class 2 (toolbelt starvation) needs the OFFERED set on record, not
        # just executed calls: one tools_offered row per run, joined by the
        # run's trace.
        def executor(name, args):
            return 'ok'

        tools = [{'type': 'function', 'function': {'name': 'search_library'}},
                 {'type': 'function', 'function': {'name': 'read_db_records'}}]
        turns = {'n': 0}

        def fake_post(model, messages, tools=None, max_tokens=None, tool_choice=None):
            turns['n'] += 1
            if turns['n'] == 1:
                return {'choices': [{'message': {'role': 'assistant', 'content': 'done.'}}]}
            raise AssertionError('only one model turn expected')

        with unittest.mock.patch.object(serve, '_post_openrouter_raw', side_effect=fake_post):
            serve._call_agent_tool_loop(
                'test-model', [{'role': 'user', 'content': 'go'}], tools, executor,
                max_iterations=3, task_id='task-500')
        conn = sqlite3.connect(serve.DB_PATH)
        try:
            row = conn.execute(
                "SELECT trace_id, details FROM action_log WHERE action='tools_offered' "
                'ORDER BY id DESC LIMIT 1').fetchone()
        finally:
            conn.close()
        self.assertTrue(row and row[0].startswith('tr-'))
        details = json.loads(row[1])
        self.assertEqual(details['count'], 2)
        self.assertEqual(details['tools'], ['read_db_records', 'search_library'])
        self.assertEqual(details['taskId'], 'task-500')

    def test_action_log_rows_inside_the_run_carry_the_ambient_trace(self):
        def executor(name, args):
            # Any executor-side log_action must inherit the run's trace.
            serve.log_action('tester', 'executor_side_effect', {'x': 1},
                             authorized=True)
            return 'ok'

        _run_loop(executor, [_tool_call('search_library', '{}')])
        conn = sqlite3.connect(serve.DB_PATH)
        try:
            row = conn.execute(
                "SELECT trace_id FROM action_log WHERE action='executor_side_effect' "
                'ORDER BY id DESC LIMIT 1').fetchone()
        finally:
            conn.close()
        self.assertTrue(row and row[0] and row[0].startswith('tr-'))
        # And the receipt for the same call carries the SAME trace.
        receipt_trace = _receipts()[-1][1]
        self.assertEqual(row[0], receipt_trace)


if __name__ == '__main__':
    unittest.main()
