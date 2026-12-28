# SearXNG lane (operator, 2026-11-26): a local/self-hosted SearXNG instance
# is the FIRST search the tank tries -- free, keyless, unlimited, and off
# the page-request ledger, ahead of the 362 arXiv/HN/Wikipedia/GitHub
# fan-out and the paid Tavily lane. The instance runs where the tank runs
# (docker searxng/searxng with JSON output enabled); SEARXNG_URL points at
# it and a dead instance skips the lane silently, so every downstream
# fallback keeps working unchanged (an unset or blank value falls back to
# the default local port rather than disabling). Query-only, fixed
# host from env, no user-supplied URLs -- SSRF discipline is trivial here.
import json
import urllib.parse
import urllib.request

_UA = 'Mozilla/5.0 (X11; Linux x86_64) think-tank/1.0 (research agent; austtp25@gmail.com)'
_TIMEOUT_S = 8
_MAX_RESULTS = 8

try:
    import serve
except ImportError:
    serve = None


def _searxng_url():
    """The configured SearXNG base URL (SEARXNG_URL), defaulting to the
    standard local docker port when unset or blank."""
    env = serve._load_env() if serve else {}
    return (env.get('SEARXNG_URL')
            or 'http://127.0.0.1:8888').strip().rstrip('/')


def _fetch(url, timeout=_TIMEOUT_S):
    """One plain GET with the tank UA. Returns (status:int, body:str);
    (0, error-text) on any failure. Never raises. Injectable for tests,
    same as the 362 module's _fetch."""
    try:
        with urllib.request.urlopen(
                urllib.request.Request(url, headers={'User-Agent': _UA}),
                timeout=timeout) as resp:
            return resp.status, resp.read(200000).decode('utf-8',
                                                         errors='replace')
    except urllib.error.HTTPError as e:
        return 0, f'http {e.code}'
    except Exception as e:
        return 0, str(e)[:200]


_QUERY_STOPWORDS = frozenset({
    'the', 'and', 'for', 'with', 'that', 'this', 'from', 'what', 'how',
    'why', 'are', 'was', 'not', 'but', 'has', 'had', 'was', 'its', 'his',
    'her', 'our', 'your', 'their', 'about', 'into', 'over', 'than', 'then',
    'does', 'did', 'can', 'could', 'should', 'would', 'will', 'shall',
    'using', 'use', 'used', 'new', 'all', 'any', 'one', 'two', 'top',
})


def _searxng_search(agent_id, query, max_results=_MAX_RESULTS):
    """Query the local SearXNG (format=json) and return the Tavily-shaped
    text block: lines of `- title (url): snippet`. None when the lane is
    disabled/unreachable/empty so the caller falls through unchanged.
    Never accrues anything -- a self-hosted instance costs nothing."""
    if not (query or '').strip() or serve is None:
        return None
    url = _searxng_url()
    if not url:
        return None
    status, body = _fetch(url + '/search?' + urllib.parse.urlencode(
        {'q': query, 'format': 'json', 'language': 'en', 'safesearch': 1}))
    if not status:
        return None  # dead instance -> silent fall-through
    try:
        data = json.loads(body)
    except Exception:
        return None
    out = []
    # Junk gate (operator, 2026-12-28): a bot-walled upstream engine serves
    # results for the WRONG query -- bing's HTML endpoint returned
    # Thrillist/AOL/dictionary noise for rare tokens (the 9/9 failure the
    # task-47289 review hit), and that junk is WORSE than an empty lane:
    # an empty result falls through to the fan-out and Tavily, but junk
    # looks like real answers and poisons the card. A real engine's results
    # contain the query's own terms; require at least two of them to name a
    # query token (len>=3, stopwords dropped) or treat the whole lane as
    # junk and fall through unchanged.
    tokens = {t for t in str(query).lower().split()
              if len(t) >= 3 and t not in _QUERY_STOPWORDS}
    if tokens and any(data.get('results')):
        matched = sum(
            1 for r in (data.get('results') or [])
            if tokens & set(str(r.get('title') or '').lower().split())
            or tokens & set(str(r.get('content') or '').lower().split()))
        if matched < 2:
            try:
                serve.log_action(agent_id, 'searxng_search',
                                 {'query': query, 'hit': 0,
                                  'junk': 1,
                                  'count': len(data.get('results') or [])},
                                 authorized=True)
            except Exception:
                pass
            return None
    for r in (data.get('results') or []):
        link = r.get('url') or ''
        if not link or link.startswith('data:'):
            continue
        out.append({'title': (r.get('title') or '(untitled)')[:160],
                    'url': link,
                    'snippet': (r.get('content') or '')[:280],
                    'source': 'searxng'})
        if len(out) >= max_results:
            break
    if not out:
        try:
            serve.log_action(agent_id, 'searxng_search',
                             {'query': query, 'hit': 0}, authorized=True)
        except Exception:
            pass
        return None
    text = '\n'.join(f"- {r['title']} ({r['url']}): {r['snippet']}"
                     for r in out)
    # The URLs land in the action row too: the completion provenance gate
    # reads fetch-evidence URLs from the action log, so a report citing
    # only SearXNG results must not be refused for "no fetch evidence"
    # (live 2026-11-30: task-36967/36994 died on exactly that).
    try:
        serve.log_action(agent_id, 'searxng_search',
                         {'query': query, 'hit': 1, 'count': len(out),
                          'urls': [r['url'] for r in out]},
                         authorized=True)
    except Exception:
        pass
    return text