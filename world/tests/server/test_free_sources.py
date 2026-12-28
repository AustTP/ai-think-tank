# Tests for the free-source search lanes: the local SearXNG lane (361),
# the 362 adapter parsing, merged fan-out, standalone-shim, and the 240
# lane ordering (SearXNG -> 362 fan-out -> Tavily) -- NO network in tests;
# all source calls faked.
import json
import os
import sys
import unittest
import unittest.mock as mock

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

import serve  # noqa: E402


def _hit(source='hn'):
    return {'title': f'{source} hit', 'url': 'https://example.com/x',
            'snippet': 's', 'source': source}


class FreeSourceAdapters(unittest.TestCase):
    def test_wiki_opensearch_parse(self):
        payload = ('["q",["A","B"],["",""],'
                   '["https://en.wikipedia.org/wiki/A",'
                   '"https://en.wikipedia.org/wiki/B"]]')
        with mock.patch.object(serve, '_fetch', return_value=(200, payload)):
            hits = serve._wiki('q')
        self.assertEqual(len(hits), 2)
        self.assertEqual(hits[0]['source'], 'wiki')
        self.assertTrue(hits[0]['url'].startswith('https://en.wikipedia.org/'))

    def test_hn_parse(self):
        payload = ('{"hits":[{"title":"t","objectID":"1","url":"https://x.com/a"},'
                   '{"title":"u","objectID":"2"}]}')
        with mock.patch.object(serve, '_fetch', return_value=(200, payload)):
            hits = serve._hn('q')
        self.assertEqual(len(hits, ), 2)
        self.assertIn('news.ycombinator.com/item?id=2', hits[1]['url'])
    def test_arxiv_parse(self):
        payload = ('<entry><title>A Title</title>'
                   '<id>http://arxiv.org/abs/1</id>'
                   '<summary>Sum</summary></entry>')
        with mock.patch.object(serve, '_fetch', return_value=(200, payload)):
            hits = serve._arxiv('q')
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]['source'], 'arxiv')

    def test_adapter_failures_return_empty(self):
        for fn in (serve._hn, serve._wiki, serve._github, serve._arxiv):
            with mock.patch.object(serve, '_fetch',
                                   return_value=(0, 'boom')):
                self.assertEqual(fn('q'), [])


class MergedSearch(unittest.TestCase):
    def test_merge_caps_at_twelve(self):
        hits = [_hit('hn')] * 20
        with mock.patch.object(serve, '_hn', lambda q: hits), \
             mock.patch.object(serve, '_wiki', lambda q: []), \
             mock.patch.object(serve, '_github', lambda q: []), \
             mock.patch.object(serve, '_arxiv', lambda q: []), \
             mock.patch.object(serve, 'log_action'):
            out = serve._merged_search('a1', 'q')
        self.assertEqual(out.count('- '), 12)

    def test_merge_returns_none_when_all_fail(self):
        def boom(q):
            raise Exception('down')
        with mock.patch.object(serve, '_hn', boom), \
             mock.patch.object(serve, '_wiki', boom), \
             mock.patch.object(serve, '_github', boom), \
             mock.patch.object(serve, '_arxiv', boom), \
             mock.patch.object(serve, 'log_action'):
            self.assertIsNone(serve._merged_search('a1', 'q'))

    def test_standalone_shim_tolerates_no_serve(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            'fs_standalone',
            os.path.join(os.path.dirname(os.path.abspath(serve.__file__)),
                'server', 'serve_parts', '362_free_sources.py'))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        with mock.patch.object(m, '_hn', lambda q: []), \
             mock.patch.object(m, '_wiki', lambda q: []), \
             mock.patch.object(m, '_github', lambda q: []), \
             mock.patch.object(m, '_arxiv', lambda q: []):
            self.assertIsNone(m._merged_search(None, 'q'))


class SearxngLane(unittest.TestCase):
    """The local SearXNG lane (361): JSON parse, disable/fall-through
    behavior, and the Tavily-shaped output block."""

    def test_parse_and_shape(self):
        payload = json.dumps({'results': [
            {'title': 'A', 'url': 'https://a.example/x', 'content': 'ca'},
            {'title': 'B', 'url': '', 'content': 'dropped'},
            {'title': 'C', 'url': 'https://c.example/', 'content': 'cc'},
        ]})
        with mock.patch.object(serve, '_fetch',
                               return_value=(200, payload)), \
             mock.patch.object(serve, 'log_action'):
            out = serve._searxng_search('a1', 'q', max_results=5)
        self.assertIn('- A (https://a.example/x): ca', out)
        self.assertNotIn('dropped', out)
        self.assertIn('https://c.example/', out)

    def test_empty_results_return_none(self):
        with mock.patch.object(serve, '_fetch',
                               return_value=(200, json.dumps({'results': []}))), \
             mock.patch.object(serve, 'log_action') as logged, \
             mock.patch.object(serve, '_searxng_url',
                               return_value='http://127.0.0.1:8888'):
            self.assertIsNone(serve._searxng_search('a1', 'q'))
        logged.assert_called_once()

    def test_dead_instance_silent_fallthrough(self):
        with mock.patch.object(serve, '_fetch', return_value=(0, 'boom')), \
             mock.patch.object(serve, '_searxng_url',
                               return_value='http://127.0.0.1:8888'):
            self.assertIsNone(serve._searxng_search('a1', 'q'))

    def test_disabled_by_empty_url(self):
        with mock.patch.object(serve, '_searxng_url', return_value=''):
            self.assertIsNone(serve._searxng_search('a1', 'q'))

    def test_blank_query_skipped(self):
        self.assertIsNone(serve._searxng_search('a1', '   '))

    def test_junk_results_return_none(self):
        """A bot-walled upstream serves results for the WRONG query (bing
        HTML returned Thrillist/AOL noise for 'matsim', the 9/9 failure in
        the task-47289 review); junk looks like real answers and poisons
        the card, so the lane falls through when no result names a query
        token (operator, 2026-12-28)."""
        junk = json.dumps({'results': [
            {'title': 'Thrillist - Adventure is always around the corner',
             'url': 'https://www.thrillist.com/', 'content': 'Best restaurants'},
            {'title': 'How to Print a Contact Group List in AOL',
             'url': 'https://www.justanswer.com/email/g', 'content': 'aol mail'},
            {'title': 'THINK Definition & Meaning - Merriam-Webster',
             'url': 'https://www.merriam-webster.com/dictionary/think',
             'content': 'definition of think'},
        ]})
        with mock.patch.object(serve, '_fetch', return_value=(200, junk)), \
             mock.patch.object(serve, 'log_action') as logged, \
             mock.patch.object(serve, '_searxng_url',
                               return_value='http://127.0.0.1:8888'):
            self.assertIsNone(serve._searxng_search('a1', 'matsim'))
        rows = [c[0][2] for c in logged.call_args_list]
        self.assertTrue(any(r.get('junk') for r in rows if isinstance(r, dict)),
                        'the junk fall-through is logged')

    def test_relevant_results_still_served(self):
        payload = json.dumps({'results': [
            {'title': 'MATSim: Multi-Agent Transport Simulation',
             'url': 'https://www.matsim.org/', 'content': 'matsim framework'},
            {'title': 'MATSim - Wikipedia',
             'url': 'https://en.wikipedia.org/wiki/MATSim',
             'content': 'agent-based transport simulation matsim'},
            {'title': 'Install MATSim', 'url': 'https://www.matsim.org/install/',
             'content': 'how to install'},
        ]})
        with mock.patch.object(serve, '_fetch', return_value=(200, payload)), \
             mock.patch.object(serve, 'log_action'):
            out = serve._searxng_search('a1', 'matsim', max_results=5)
        self.assertIn('https://www.matsim.org/', out)


class SearxngLaneWiring(unittest.TestCase):
    """search_web tries the SearXNG lane FIRST; the 362 fan-out and Tavily
    only run when it returns nothing."""

    def _ex(self):
        return serve._make_web_tools_executor('oliver', 'test')

    def test_searxng_lane_wins_precedence(self):
        with mock.patch.object(
                serve, '_searxng_search',
                return_value='- S hit (https://example.com/s): ss'), \
             mock.patch.object(serve, '_merged_search') as fanout, \
             mock.patch.object(serve, '_api_execute') as api:
            out = self._ex()('search_web', {'query': 'q'})
        self.assertIn('S hit', out)
        fanout.assert_not_called()
        api.assert_not_called()

    def test_searxng_lane_silent_when_down(self):
        # A dead SearXNG returns None and the fan-out answers instead.
        with mock.patch.object(serve, '_searxng_search',
                               return_value=None), \
             mock.patch.object(serve, '_merged_search',
                               return_value='- HN hit (https://example.com/h): s'):
            out = self._ex()('search_web', {'query': 'q'})
        self.assertIn('HN hit', out)


class FreeFirstWiring(unittest.TestCase):
    """search_web in the shared web-tools executor must prefer the free
    lane and only fall through to Tavily when it returns nothing."""

    def _ex(self):
        return serve._make_web_tools_executor('oliver', 'test')

    def test_free_first_precedence(self):
        with mock.patch.object(serve, '_searxng_search', return_value=None), \
             mock.patch.object(serve, '_merged_search',
                               return_value='- HN hit (https://example.com/h): s'), \
             mock.patch.object(serve, '_api_execute') as api:
            out = self._ex()('search_web', {'query': 'q'})
        self.assertIn('HN hit', out)
        api.assert_not_called()

    def test_tavily_fallback_when_free_empty(self):
        with mock.patch.object(serve, 'TAVILY_ENABLED', True), \
             mock.patch.object(serve, '_searxng_search', return_value=None), \
             mock.patch.object(serve, '_merged_search', return_value=None), \
             mock.patch.object(serve, '_api_execute',
                               return_value={'ok': True,
                                             'modelInstruction': 'mi',
                                             'textForModel': 'txt'}):
            out = self._ex()('search_web', {'query': 'q'})
        self.assertEqual(out, 'mi\n\ntxt')

    def test_tavily_fallback_disabled_reports_disabled(self):
        # TAVILY_ENABLED=false: lanes 0/1 empty -> the disabled note, and no
        # Tavily call is attempted at all.
        with mock.patch.object(serve, 'TAVILY_ENABLED', False), \
             mock.patch.object(serve, '_searxng_search', return_value=None), \
             mock.patch.object(serve, '_merged_search', return_value=None), \
             mock.patch.object(serve, '_api_execute') as api:
            out = self._ex()('search_web', {'query': 'q'})
        self.assertIn('Tavily fallback is disabled', out)
        api.assert_not_called()
