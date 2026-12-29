"""Multi-word library search fallback (first auditor pass, F3).

Hermetic: LIBRARY_DIR is redirected to a temp tree, so no live Library is
touched. The phrase scan matches the WHOLE query as one substring; the
fallback fires only when that finds nothing and the query has multiple
words, matching per term instead. Verifies: phrase matches still win, the
fallback finds files whose content has the words but not the phrase, and
single-word queries behave exactly as before.
"""
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve


class LibraryMultiwordSearch(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix='think tank-mwsearch-')
        self._patcher = unittest.mock.patch.multiple(
            serve, LIBRARY_DIR=self._tmp)
        self._patcher.start()
        # A file with all the words but NOT the phrase, and one with the
        # exact phrase.
        with open(os.path.join(self._tmp, 'taxonomy.md'), 'w') as f:
            f.write('The failure taxonomy defines six failure classes '
                    'with invariants for the auditor cadence.\n')
        with open(os.path.join(self._tmp, 'phrase.md'), 'w') as f:
            f.write('failure taxonomy six failure classes invariant\n')

    def tearDown(self):
        self._patcher.stop()
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_phrase_match_still_wins(self):
        out = serve._library_search_matches('failure taxonomy six failure classes invariant')
        paths = [m['path'] for m in out]
        self.assertIn('phrase.md', paths)

    def test_multiword_query_falls_back_to_term_match(self):
        # The phrase does not exist in taxonomy.md, but every word does.
        out = serve._library_search_matches('failure taxonomy invariants auditor')
        paths = [m['path'] for m in out]
        self.assertIn('taxonomy.md', paths)
        self.assertIn('phrase.md', paths)  # the phrase file matches terms too

    def test_single_word_query_unchanged(self):
        out = serve._library_search_matches('invariants')
        paths = [m['path'] for m in out]
        self.assertEqual(paths, ['taxonomy.md'])

    def test_no_match_stays_empty_for_garbage(self):
        out = serve._library_search_matches('zzzqqq wwwxxx')
        self.assertEqual(out, [])


if __name__ == '__main__':
    unittest.main()
