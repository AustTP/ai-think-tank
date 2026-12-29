"""Artifact validity gate on write_spike_report (2026-12-29, task-48017):
a model that emits its tool call AS TEXT had that pseudo-XML fragment filed
verbatim as the task's report, and the gate graded the task done on
artifactExists alone. The writer now refuses tool-call fragments.
"""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve
import content


class SpikeReportValidity(unittest.TestCase):
    def _writer(self):
        return content._make_spike_report_writer(
            'lydia', 'k', 'archive/test-report.md', task_id='task-x')

    def test_tool_call_fragment_is_refused(self):
        writer = self._writer()
        out = writer('write_spike_report', {'content':
            '<function=search_library>\n<parameter=query>\ntask-47997</parameter>\n'
            '</function>'})
        self.assertIn('TOOL_ERROR', out)
        self.assertIn('tool-call fragment', out)

    def test_prose_report_still_saves(self):
        writer = self._writer()
        with unittest.mock.patch.object(serve, '_http_json', return_value={'ok': True}):
            with unittest.mock.patch('sim.content_heartbeat_keepalive',
                                            unittest.mock.MagicMock()):
                out = writer('write_spike_report', {'content':
                    '# Findings\n\nThe audit checked three invariants.'})
        self.assertIn('Saved the report', out)


if __name__ == '__main__':
    unittest.main()
