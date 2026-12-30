"""Audit spikes open with read_db_records (2026-12-29): five auditor passes
stalled into fabricated one/two-tool claims while their tools_offered
receipt showed 98 tools -- forcing the db call as the first tool puts the
real tables into the transcript and ends the anchoring.
"""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import content


class SpikeFirstToolAudit(unittest.TestCase):
    def test_audit_card_forces_read_db_records(self):
        self.assertEqual(
            content._spike_first_tool(
                '[AUDITOR] invariant audit over tool receipts',
                'check the six failure classes against tool_receipts'),
            'read_db_records')

    def test_internal_review_still_forces_search_library(self):
        self.assertEqual(
            content._spike_first_tool(
                'review the think tank\'s own prior research on DreyX.com', ''),
            'search_library')

    def test_generic_still_defaults_to_web(self):
        # CI runs without TAVILY_API_KEY, where the default is the bare
        # tool-True signal instead of a named search_web pick.
        out = content._spike_first_tool('what is trending on TikTok today', '')
        self.assertIn(out, ('search_web', True))


if __name__ == '__main__':
    unittest.main()
