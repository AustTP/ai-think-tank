"""Licensing checklist for resale-bound output (readiness gap G3, 2026-12-23).

A pilot digest quoting the news cannot ship whatever an agent happened to
write: unbounded quotes and untrustable sources are a legal exposure, not a
style nit. This module is the deterministic checklist the resale gate runs
BEFORE client-bound content lands:

  * long, unattributed quotations are refused;
  * every URL cited in the text must pass the URL trust bands
    (url_trust): none may be `bad`/`suspect`, and `unknown` sources are
    refused unless the caller allows them;
  * the verdict callable is injected, so the checklist itself is pure and
    testable without network (serve's cached, quota-managed
    `_url_trust_verdict` is the production injector).

Fail-closed by contract: the caller treats an EXCEPTION from this module as
a refusal, never as a pass. It is a heuristic floor, not legal advice --
the pilot still has a human review each digest before delivery.
"""

import re

# The quote floor: spans inside quotation marks longer than this, with no
# attribution marker around them, are violations. 320 characters (about 50
# words) is deliberately permissive for a digest that paraphrases.
QUOTE_CHARS_MIN = 320

# Attribution window: after a long quote closes, a citation marker within
# this many characters counts as attribution (a URL, a source label, a
# claim id). Also accepted immediately BEFORE the quote (the source named
# first, then the quote).
_ATTRIBUTION_WINDOW = 400

_URL_RE = re.compile(r'https?://[^\s)\]>\"\'\]]+', re.IGNORECASE)

# URLs absorbed straight from prose carry sentence punctuation; a verdict
# for "https://x.com/a." is a different host key than for the real URL.
_URL_TRAILING_PUNCT = '.,;:!?"\'\u201d\u201d)'


def _clean_url(url):
    return url.rstrip(_URL_TRAILING_PUNCT)

# Textual attribution markers that count when no URL rides the quote.
_SOURCE_MARKER_RE = re.compile(
    r'(https?://|\((?:reuters|bloomberg|ap|afp|associated press)\)|'
    r'source:|sources?:|via\s+\S+|according to|\[claim[-_ :]?[0-9a-f]{4,}\])',
    re.IGNORECASE)


def _violations_for_quote(text):
    out = []
    # Straight or curly double quotes; single quotes are too noisy to judge.
    for match in re.finditer(
            r'["\u201c]([^\u201d"]{%d,})["\u201d]' % QUOTE_CHARS_MIN,
            text or ''):
        quoted = match.group(1)
        before = text[max(0, match.start() - _ATTRIBUTION_WINDOW):match.start()]
        after = text[match.end():match.end() + _ATTRIBUTION_WINDOW]
        if _SOURCE_MARKER_RE.search(before) or _SOURCE_MARKER_RE.search(after):
            continue
        out.append({
            'code': 'unattributed-long-quote',
            'detail': f'{len(quoted)} chars quoted with no attribution marker '
                      f'within {_ATTRIBUTION_WINDOW} chars',
        })
    return out


def _band(v):
    if not isinstance(v, dict):
        return 'unknown'
    return str(v.get('band') or 'unknown')


def _violations_for_urls(text, verdict=None, allow_unknown=False):
    out = []
    seen = set()
    for raw in _URL_RE.findall(text or ''):
        url = _clean_url(raw)
        if not url or url in seen:
            continue
        seen.add(url)
        try:
            v = verdict(url) if verdict else None
        except Exception:
            v = None
        band = _band(v)
        if band in ('bad', 'suspect'):
            out.append({'code': 'untrusted-source', 'url': url[:200],
                        'band': band})
        elif band == 'unknown' and not allow_unknown:
            out.append({'code': 'unknown-source', 'url': url[:200],
                        'band': band})
    return out


def resale_check(text, verdict=None, allow_unknown=False):
    """Run the checklist over resale-bound text. Returns a list of
    violations ([] = pass). `verdict(url)` must return a dict carrying a
    'band' key ('bad'|'suspect'|'trusted'|'unknown') -- serve's
    `_url_trust_verdict` (cached, quota-managed) is the production
    injector; tests inject their own. The verdict for an UNAVAILABLE
    scoring source is treated as 'unknown', i.e. refused unless
    `allow_unknown` -- the resale floor prefers refusal over hope."""
    if not isinstance(text, str) or not text.strip():
        return []
    violations = _violations_for_quote(text)
    violations.extend(_violations_for_urls(text, verdict=verdict,
                                           allow_unknown=allow_unknown))
    return violations
