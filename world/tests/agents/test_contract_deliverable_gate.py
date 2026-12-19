"""DEV-259 family gate (operator, 2026-12-15): a report/spike card whose
contract names a deliverable file must not close on its auto-linked archive
spike note alone. Live failures ELI-53/ELI-54: maya triaged zero of ~8,000
arXiv titles in 86 seconds and cairo reviewed 41 of ~3,600 subreddit posts
in 261 seconds, both honestly writing "incomplete" into spike notes the
completion gate accepted as the deliverable. The gate now refuses the close
until the named library/findings|analysis file exists, so the repair loop
re-cards the run and the sweep continues across runs.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))


def _content(fn):
    import content
    return fn(content)


class TestNamedContractDeliverable(unittest.TestCase):
    def test_finds_the_findings_path_in_the_contract(self):
        out = _content(lambda c: c._named_contract_deliverable(
            'Work offline. Deliverable: '
            'library/findings/arxiv-title-triage-2026-09.md ending with a '
            'tally line.'))
        self.assertEqual(out, 'library/findings/arxiv-title-triage-2026-09.md')

    def test_finds_the_analysis_tree_and_csv(self):
        out = _content(lambda c: c._named_contract_deliverable(
            'Write library/analysis/margins.csv with the tally.'))
        self.assertEqual(out, 'library/analysis/margins.csv')

    def test_first_match_wins(self):
        out = _content(lambda c: c._named_contract_deliverable(
            'Draft in library/findings/notes.md, final at '
            'library/findings/final.md.'))
        self.assertEqual(out, 'library/findings/notes.md')

    def test_no_path_no_match(self):
        self.assertIsNone(_content(lambda c: c._named_contract_deliverable(
            'Read library/ingested/sources/arxiv/papers.jsonl and report.')))

    def test_ingested_source_paths_are_never_mistaken_for_deliverables(self):
        out = _content(lambda c: c._named_contract_deliverable(
            'Review library/ingested/sources/reddit/Muse.jsonl posts.'))
        self.assertIsNone(out)

    def test_none_instructions(self):
        self.assertIsNone(_content(lambda c: c._named_contract_deliverable(None)))


class TestContractDeliverableExists(unittest.TestCase):
    def test_none_names_no_file_so_always_exists(self):
        self.assertTrue(_content(
            lambda c: c._contract_deliverable_exists(None, None)))

    def test_existing_file(self):
        calls = []

        def tool(name, args):
            calls.append((name, args))
            return '# Tally: triaged 8000, kept 42'
        self.assertTrue(_content(
            lambda c: c._contract_deliverable_exists(tool,
                                                     'library/findings/x.md')))
        self.assertEqual(calls, [('read_library_file',
                                  {'path': 'findings/x.md'})])

    def test_missing_file(self):
        self.assertFalse(_content(lambda c: c._contract_deliverable_exists(
            lambda name, args: 'Not found: findings/x.md',
            'library/findings/x.md')))

    def test_tool_failure_fails_closed(self):
        def tool(name, args):
            raise RuntimeError('library unavailable')
        self.assertFalse(_content(
            lambda c: c._contract_deliverable_exists(tool,
                                                     'library/findings/x.md')))


if __name__ == '__main__':
    unittest.main()
