"""Resale checklist (core/resale_check.py, readiness G3): contract tests.

1. Long unattributed quotes are refused; attributed ones pass.
2. bad/suspect-band cited URLs are refused; trusted pass.
3. unknown-band URLs are refused unless allow_unknown.
4. Fail-closed: the caller treats exceptions as refusals (contract note).
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from core import resale_check  # noqa: E402

_VERDICTS = {
    'https://reuters.com/a': {'band': 'trusted', 'score': 90},
    'https://not-trustworthy.example/x': {'band': 'bad', 'score': 0},
    'https://shady.example/y': {'band': 'suspect', 'score': 25},
    'https://brand-new.example/z': {'band': 'unknown', 'score': 50},
}


def _verdict(url):
    return _VERDICTS.get(url, {'band': 'unknown', 'score': 50})


class QuoteCheckTests(unittest.TestCase):
    def test_long_unattributed_quote_is_a_violation(self):
        text = ('Research says: "' + ('the mechanism is long. ' * 20) + '"')
        violations = resale_check.resale_check(text)
        self.assertEqual([v['code'] for v in violations],
                         ['unattributed-long-quote'])

    def test_quote_with_nearby_source_marker_passes(self):
        text = ('According to Reuters: "' + ('the mechanism is long. ' * 20)
                + '"')
        self.assertEqual(resale_check.resale_check(text), [])

    def test_short_paraphrase_passes(self):
        self.assertEqual(resale_check.resale_check('Short note on X.'),
                         [])


class UrlBandTests(unittest.TestCase):
    def test_bad_and_suspect_sources_are_refused(self):
        text = ('See https://not-trustworthy.example/x and '
                'https://shady.example/y.')
        violations = resale_check.resale_check(text, verdict=_verdict)
        codes = {v['code'] for v in violations}
        self.assertEqual(codes, {'untrusted-source'})

    def test_unknown_source_refused_by_default(self):
        text = 'See https://brand-new.example/z.'
        violations = resale_check.resale_check(text, verdict=_verdict)
        self.assertEqual([v['code'] for v in violations],
                         ['unknown-source'])

    def test_unknown_source_allowed_on_request(self):
        text = 'See https://brand-new.example/z.'
        violations = resale_check.resale_check(text, verdict=_verdict,
                                               allow_unknown=True)
        self.assertEqual(violations, [])

    def test_trusted_source_passes(self):
        text = 'Filed from https://reuters.com/a.'
        self.assertEqual(resale_check.resale_check(text, verdict=_verdict), [])

    def test_unverdicted_url_is_unknown_and_refused(self):
        text = 'See https://not-a-source.example/w.'
        violations = resale_check.resale_check(text, verdict=_verdict)
        self.assertEqual([v['code'] for v in violations],
                         ['unknown-source'])

    def test_failing_verdict_caller_reads_as_unknown(self):
        def _boom(url):
            raise RuntimeError('quota burst')
        text = 'See https://reuters.com/a.'
        violations = resale_check.resale_check(text, verdict=_boom)
        self.assertEqual([v['code'] for v in violations],
                         ['unknown-source'])


class ContractTests(unittest.TestCase):
    def test_empty_text_is_clean(self):
        self.assertEqual(resale_check.resale_check(''), [])
        self.assertEqual(resale_check.resale_check(None), [])


if __name__ == '__main__':
    unittest.main()
