"""Regression (2026-12-29): the read_db_records executor wiring returned a
raw dict, which the tool loop inserted into the transcript as message
content -- the next model call died with "messages[N].content must be a
string or a list of content parts; got an object" and killed five auditor
passes. Every db executor must JSON-stringify its result.
"""
import json
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve


class ReadDbRecordsExecutorShape(unittest.TestCase):
    def setUp(self):
        self._tmp = None
        self._patcher = None

    def _wire(self):
        pass

    def test_supervisor_executor_returns_string(self):
        run = None
        # _make_supervisor_db_executor lives in the content namespace; the
        # supervisor path already stringifies -- assert the pattern exists.
        try:
            import content
            run = content._make_supervisor_db_executor('lydia')('db_records', {'op': 'tables'})
        except (ImportError, AttributeError):
            self.skipTest('content namespace not importable here')
        self.assertIsInstance(run, str)

    def test_spike_and_header_wiring_stringify(self):
        # Read the two wiring sites and assert both wrap in json.dumps.
        base = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))))
        for path in ('world/agents/content_parts/00_header.py',
                     'world/agents/content_parts/80_body_09.py'):
            src = open(os.path.join(base, path), encoding='utf-8').read()
            idx = src.index("if tool_name == 'read_db_records':")
            block = src[idx:idx + 700]
            self.assertIn('_json.dumps', block, path)


if __name__ == '__main__':
    unittest.main()
