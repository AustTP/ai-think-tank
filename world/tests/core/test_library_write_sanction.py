"""A spike whose contract names a library/ deliverable path may write it.

The spike toolbelt advertises write_library_file (the one generic Library
write), but spike cards mint with an empty approvedTools grant -- every
deliverable write was denied at the tool loop and multi-run sweep chains
churned continuation requeues without ever landing their findings file
(live 2026-12-16, ELI-66/67/68: the merged deliverable content existed in
the spike note; the tool_policy_denied row bounced the write each run).
The player-filed issue naming the exact path IS the sanction.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from core.tool_policy import task_tool_policy  # noqa: E402


class LibraryWriteSanction(unittest.TestCase):
    def test_contract_named_path_is_sanctioned(self):
        task = {'taskType': 'spike',
                'instructions': 'write the deliverable to '
                                'library/findings/arxiv-title-triage-2026-09.md'}
        policy = task_tool_policy(task)
        self.assertTrue(policy('write_library_file'))

    def test_acceptance_criteria_path_is_sanctioned(self):
        task = {'taskType': 'spike',
                'acceptanceCriteria': ['the file library/findings/x.md exists']}
        self.assertTrue(task_tool_policy(task)('write_library_file'))

    def test_no_named_path_stays_denied(self):
        task = {'taskType': 'spike',
                'instructions': 'sweep the corpus and write your report'}
        self.assertFalse(task_tool_policy(task)('write_library_file'))

    def test_non_spike_stays_denied_without_grant(self):
        task = {'taskType': 'report',
                'instructions': 'write to library/findings/x.md'}
        self.assertFalse(task_tool_policy(task)('write_library_file'))

    def test_explicit_grant_still_wins_everywhere(self):
        task = {'taskType': 'report', 'approvedTools': ['write_library_file'],
                'instructions': 'write to library/findings/x.md'}
        self.assertTrue(task_tool_policy(task)('write_library_file'))


if __name__ == '__main__':
    unittest.main()
