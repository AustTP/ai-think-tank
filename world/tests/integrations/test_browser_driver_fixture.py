"""End-to-end test for the numbered element table + stale-target refusal.

Pattern from freefall (walidboulanouar/freefall): the driver serves a
numbered table of the page's interactive elements, ops address `#N`, and the
driver re-verifies the element's role+name RIGHT BEFORE acting, refusing a
stale target with a fresh table in the same round trip.

This runs the REAL driver against a REAL headless Chromium (no sandbox, no
proxy, no network beyond a loopback fixture server the test itself serves),
and skips everywhere playwright/chromium is unavailable (hermetic CI).
"""
import http.server
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))), 'sandbox'))

try:
    import playwright  # noqa: F401
    _HAS_PLAYWRIGHT = True
except Exception:
    _HAS_PLAYWRIGHT = False

import browser_driver  # noqa: E402

FIXTURE_HTML = """<!DOCTYPE html>
<html><body>
  <form onsubmit="return false">
    <input id="q" placeholder="Search here" aria-label="Query">
    <button id="go" type="button">Search</button>
  </form>
  <div id="out"></div>
  <button id="rn" type="button">Renumber</button>
  <script>
    document.getElementById('go').onclick = function () {
      document.getElementById('out').textContent =
        'Results for ' + document.getElementById('q').value;
    };
    document.getElementById('rn').onclick = function () {
      // Replace the search button with a DIFFERENT control: a re-read gives
      // the new numbering, but the old #N entry now names something else.
      var go = document.getElementById('go');
      var fresh = document.createElement('button');
      fresh.id = 'go2';
      fresh.textContent = 'Go now';
      go.parentNode.replaceChild(fresh, go);
      this.disabled = true;
    };
  </script>
</body></html>
"""


class _Fixture(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        # ?vanish=1: the page removes its Search button 200ms after load, so
        # a table taken at one moment is stale by act time WITHIN one run
        # (one-shot browser runs reload the page per op, so cross-run DOM
        # changes do not persist; the persistent-session mode covers that).
        body = FIXTURE_HTML.encode()
        if self.path.startswith('/?vanish=1'):
            body = (FIXTURE_HTML.replace(
                '</script>',
                "  setTimeout(function () {"
                " var go = document.getElementById('go');"
                " if (go) { go.remove(); } }, 200);\n  </script>")).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@unittest.skipUnless(_HAS_PLAYWRIGHT, 'playwright not available')
class FixtureDrive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.HTTPServer(('127.0.0.1', 0), _Fixture)
        cls.port = cls.httpd.server_address[1]
        cls.url = f'http://127.0.0.1:{cls.port}/'
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.tmp = Path(tempfile.mkdtemp(prefix='tt-browser-fixture-'))
        cls._env = {}

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        # Headless, no proxy: the fixture is loopback and the test env has
        # no allowlist proxy in the path.
        for key in list(os.environ):
            if key.endswith('_proxy') or key == 'BROWSER_PROXY_URL':
                self._env[key] = os.environ.pop(key)
        os.environ['BROWSER_HEADLESS'] = '1'
        self.profile = self.tmp / f'profile-{id(self)}'
        self.addCleanup(os.environ.update, self._env)
        self.addCleanup(os.environ.pop, 'BROWSER_HEADLESS', None)

    def _run(self, action):
        action.setdefault('profileDir', str(self.profile))
        return browser_driver.run(action)

    def _find(self, table, role=None, name=None, value=None):
        for el in table:
            if role is not None and el.get('role') != role:
                continue
            if name is not None and el.get('name') != name:
                continue
            if value is not None and el.get('value') != value:
                continue
            return el
        return None

    def test_read_carries_numbered_table_and_clocks(self):
        result = self._run({'op': 'goto', 'url': self.url, 'maxText': 2000})
        self.assertTrue(result['ok'], result.get('error'))
        table = result['elements']
        self.assertTrue(table)
        numbers = [el['n'] for el in table]
        self.assertEqual(numbers, sorted(numbers))
        self.assertEqual(len(numbers), len(set(numbers)))
        search = self._find(table, role='button', name='Search')
        self.assertIsNotNone(search, table)
        self.assertTrue(search['path'].startswith('/html/'))
        self.assertTrue(str(search['rect'][2]) and search['rect'][2] > 0)
        clocks = result.get('clocks') or {}
        self.assertIn('totalMs', clocks)
        self.assertIn('stateMs', clocks)

    def test_element_click_and_fill_run_the_flow(self):
        result = self._run({'op': 'goto', 'url': self.url, 'maxText': 2000})
        table = result['elements']
        box = self._find(table, role='textbox')
        self.assertIsNotNone(box, table)
        filled = self._run({'op': 'fill', 'url': self.url,
                            'selector': 'xpath=' + box['path'],
                            'value': 'hello',
                            'elementExpect': {'role': box['role'], 'name': box['name']}})
        self.assertTrue(filled['ok'], filled.get('error'))
        # innerText does not echo input values; the fields snapshot does.
        q = next(f for f in (filled.get('fields') or [])
                 if f.get('id') == 'q' or f.get('placeholder') == 'Search here')
        self.assertEqual(q.get('valueLength'), 5)
        btn = self._find(table, role='button', name='Search')
        clicked = self._run({'op': 'click', 'url': self.url,
                             'selector': 'xpath=' + btn['path'],
                             'elementExpect': {'role': btn['role'], 'name': btn['name']}})
        self.assertTrue(clicked['ok'], clicked.get('error'))
        self.assertIn('Results for', clicked.get('text', ''))

    def test_stale_target_refuses_with_fresh_table(self):
        # The page changes UNDER the agent inside one run: the Search button
        # is removed 200ms after load, but the driver acts after its settle
        # wait. The old table entry no longer resolves: refused, with a
        # fresh table so the retry is one step.
        read = self._run({'op': 'goto', 'url': self.url, 'maxText': 2000})
        btn = self._find(read['elements'], role='button', name='Search')
        self.assertIsNotNone(btn, read['elements'])
        stale = self._run({'op': 'click', 'url': self.url + '?vanish=1',
                           'selector': 'xpath=' + btn['path'],
                           'elementExpect': {'role': btn['role'], 'name': btn['name']}})
        self.assertFalse(stale['ok'])
        self.assertTrue(stale.get('staleTarget'))
        self.assertIn('stale target', stale.get('error', ''))
        fresh_table = stale.get('elements') or []
        self.assertFalse(self._find(fresh_table, role='button', name='Search'),
                         'the removed button must be gone from the fresh table')
        # The fresh numbering still works: the Renumber button is clickable
        # through the same discipline.
        rn = self._find(fresh_table, role='button', name='Renumber')
        self.assertIsNotNone(rn, fresh_table)
        again = self._run({'op': 'click', 'url': self.url,
                           'selector': 'xpath=' + rn['path'],
                           'elementExpect': {'role': rn['role'], 'name': rn['name']}})
        self.assertTrue(again['ok'], again.get('error'))

    def test_gone_element_is_refused(self):
        result = self._run({'op': 'goto', 'url': self.url, 'maxText': 2000})
        table = result['elements']
        btn = self._find(table, role='button', name='Search')
        # Point at the button with an expect whose ROLE cannot match: the
        # element resolves but the identity check refuses it.
        stale = self._run({'op': 'click', 'url': self.url,
                           'selector': 'xpath=' + btn['path'],
                           'elementExpect': {'role': 'link', 'name': 'Search'}})
        self.assertFalse(stale['ok'])
        self.assertTrue(stale.get('staleTarget'))
        self.assertIn('changed role', stale.get('error', ''))


if __name__ == '__main__':
    unittest.main()
