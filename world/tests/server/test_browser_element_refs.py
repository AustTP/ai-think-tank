"""Element-table bookkeeping for element-addressed browser ops.

The driver attaches a numbered interactive-element table to every state
read (freefall pattern); the endpoint turns op=click/fill/submit element:N
into selector+elementExpect by looking the entry up in the table stored
from the agent's previous result. These tests cover the store/resolve
discipline without any browser, DB, or network.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve

_MODULE_TMP_DIR = None
_MODULE_PATCHER = None


def setUpModule():
    global _MODULE_TMP_DIR, _MODULE_PATCHER
    _MODULE_TMP_DIR = tempfile.mkdtemp(prefix='tt-element-refs-')
    _MODULE_PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_MODULE_TMP_DIR, 'test.db'),
        THINK_TANK_DIR=_MODULE_TMP_DIR,
        AGENTS_DIR=os.path.join(_MODULE_TMP_DIR, 'agents'),
        LIBRARY_DIR=os.path.join(_MODULE_TMP_DIR, 'library'),
        PASSPORT_PATH=os.path.join(_MODULE_TMP_DIR, 'library', '.passport.json'),
        COLAB_STANDBY_ENABLED=False,
    )
    _MODULE_PATCHER.start()
    serve.init_db()


def tearDownModule():
    _MODULE_PATCHER.stop()
    shutil.rmtree(_MODULE_TMP_DIR, ignore_errors=True)


class ElementRefs(unittest.TestCase):
    def setUp(self):
        serve._ELEMENT_TABLES.clear()

    def tearDown(self):
        serve._ELEMENT_TABLES.clear()

    def test_store_keeps_last_table(self):
        result = {'ok': True, 'elements': [
            {'n': 1, 'role': 'button', 'name': 'Search',
             'path': '/html/body[1]/button[1]'},
            {'n': 2, 'role': 'textbox', 'name': 'Query', 'value': 'x',
             'path': '/html/body[1]/input[1]'},
        ]}
        serve._store_element_table('nora:box-a', result)
        slot = serve._ELEMENT_TABLES['nora:box-a']
        self.assertEqual(set(slot['table']), {1, 2})
        self.assertEqual(slot['table'][1]['path'], '/html/body[1]/button[1]')
        # A second result replaces the first: numbering is always the
        # newest table the agent saw.
        serve._store_element_table('nora:box-a', {'ok': True, 'elements': [
            {'n': 1, 'role': 'link', 'name': 'Home',
             'path': '/html/body[1]/a[1]'}]})
        self.assertEqual(
            set(serve._ELEMENT_TABLES['nora:box-a']['table']), {1})

    def test_store_without_table_clears_stale_refs(self):
        serve._store_element_table('nora:box-a', {'ok': True, 'elements': [
            {'n': 1, 'role': 'button', 'name': 'Go', 'path': '/html/body[1]/button[1]'}]})
        # A challenge page / error result carries no table: the old #N must
        # fail closed, never click through a wrong page.
        serve._store_element_table('nora:box-a', {'ok': False, 'error': 'challenge'})
        self.assertNotIn('nora:box-a', serve._ELEMENT_TABLES)

    def test_store_junk_rows_are_dropped(self):
        serve._store_element_table('nora:box-a', {'ok': True, 'elements': [
            {'n': 0}, {'n': 2, 'path': ''}, 'not-a-dict',
            {'n': 3, 'role': 'button', 'name': 'Ok', 'path': '/html/body[1]/b[1]'}]})
        self.assertEqual(
            set(serve._ELEMENT_TABLES['nora:box-a']['table']), {3})

    def test_resolve_injects_selector_and_expect(self):
        serve._store_element_table('nora:box-a', {'ok': True, 'elements': [
            {'n': 7, 'role': 'button', 'name': 'Search',
             'path': '/html/body[1]/button[1]'}]})
        action = {'op': 'click', 'element': 7}
        self.assertIsNone(serve._resolve_element_ref('nora:box-a', action))
        self.assertEqual(action['selector'], 'xpath=/html/body[1]/button[1]')
        self.assertEqual(action['elementExpect'],
                         {'role': 'button', 'name': 'Search'})
        self.assertNotIn('element', action)

    def test_resolve_without_table_fails_closed(self):
        action = {'op': 'click', 'element': 1}
        err = serve._resolve_element_ref('nora', action)
        self.assertIn('no element table on file', err)
        self.assertIn('op=read', err)
        self.assertNotIn('selector', action)

    def test_resolve_unknown_number_names_the_fix(self):
        serve._store_element_table('nora:box-a', {'ok': True, 'elements': [
            {'n': 1, 'role': 'button', 'name': 'Go', 'path': '/html/body[1]/button[1]'}]})
        err = serve._resolve_element_ref('nora:box-a', {'op': 'click', 'element': 9})
        self.assertIn('element 9 is not in the stored table', err)
        self.assertIn('re-read the page', err)

    def test_resolve_validates_the_number(self):
        for bad in (0, -1, '3', True, 2.0):
            err = serve._resolve_element_ref('nora:box-a', {'op': 'click', 'element': bad})
            self.assertIn('element must be a positive integer', err)

    def test_non_element_ops_pass_through(self):
        action = {'op': 'click', 'selector': '#go'}
        self.assertIsNone(serve._resolve_element_ref('nora:box-a', action))
        self.assertNotIn('elementExpect', action)

    def test_tables_are_per_agent(self):
        serve._store_element_table('nora:box-a', {'ok': True, 'elements': [
            {'n': 1, 'role': 'button', 'name': 'A', 'path': '/html/body[1]/a[1]'}]})
        serve._store_element_table('ruth:box-a', {'ok': True, 'elements': [
            {'n': 1, 'role': 'button', 'name': 'B', 'path': '/html/body[1]/b[1]'}]})
        serve._store_element_table('ruth:box-z', {'ok': True, 'elements': [
            {'n': 1, 'role': 'button', 'name': 'Z', 'path': '/html/body[1]/z[1]'}]})
        # Same agent, two sandboxes: neither lane sees the other's table.
        a = {'op': 'click', 'element': 1}
        serve._resolve_element_ref('ruth:box-a', a)
        self.assertEqual(a['elementExpect']['name'], 'B')
        z = {'op': 'click', 'element': 1}
        serve._resolve_element_ref('ruth:box-z', z)
        self.assertEqual(z['elementExpect']['name'], 'Z')

    def test_store_remembers_the_page_url(self):
        """The 2026-12-17 live miss: element-addressed acts launched a fresh
        browser at about:blank because nothing remembered WHERE the table
        was read. The slot must carry the page URL so the endpoint can
        re-navigate an element op that names no url."""
        serve._store_element_table('nora:box-a', {
            'ok': True, 'url': 'https://example.com/',
            'elements': [
                {'n': 1, 'role': 'link', 'name': 'Learn more',
                 'path': '/html/body[1]/a[1]'}]})
        self.assertEqual(serve._stored_element_url('nora:box-a'),
                         'https://example.com/')
        # A goto result that re-stores the table updates the URL too.
        serve._store_element_table('nora:box-a', {
            'ok': True, 'url': 'https://example.com/other',
            'elements': [
                {'n': 1, 'role': 'link', 'name': 'Other',
                 'path': '/html/body[1]/a[1]'}]})
        self.assertEqual(serve._stored_element_url('nora:box-a'),
                         'https://example.com/other')
        # No url in the result -> empty string, never None/garbage.
        serve._store_element_table('ruth:box-a', {
            'ok': True, 'elements': [
                {'n': 1, 'role': 'button', 'name': 'Go',
                 'path': '/html/body[1]/button[1]'}]})
        self.assertEqual(serve._stored_element_url('ruth:box-a'), '')
        # Unknown key -> empty string (endpoint treats it as no injection).
        self.assertEqual(serve._stored_element_url('nobody:box-x'), '')


class FinishBrowserResult(unittest.TestCase):
    """_finish_browser_result is the ONLY production store path: it must
    unpack _read_browser_act_result's (parsed, err) tuple and store the
    PARSED dict. ffac49d1 stored the tuple instead -- the .get on a tuple
    raised, the swallow hid it, and no table ever landed (every live
    element resolution failed with 'no element table on file')."""

    def setUp(self):
        serve._ELEMENT_TABLES.clear()
        self._tmp = tempfile.mkdtemp(prefix='tt-finish-refs-')

    def tearDown(self):
        serve._ELEMENT_TABLES.clear()
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _result_file(self, payload):
        path = os.path.join(self._tmp, 'result.json')
        with open(path, 'w') as f:
            json.dump(payload, f)
        return path

    def test_finish_stores_the_parsed_table(self):
        table = {'ok': True, 'elements': [
            {'n': 1, 'role': 'button', 'name': 'Go',
             'path': '/html/body[1]/button[1]'}]}
        parsed, err = serve._finish_browser_result(
            'nora:box-a', None, self._result_file(table),
            os.path.join(self._tmp, 'no-shot.png'))
        self.assertIsNone(err)
        self.assertIn('nora:box-a', serve._ELEMENT_TABLES)
        self.assertEqual(
            serve._ELEMENT_TABLES['nora:box-a']['table'][1]['name'], 'Go')

    def test_finish_clears_when_the_result_has_no_table(self):
        serve._store_element_table('nora:box-a', {'ok': True, 'elements': [
            {'n': 1, 'role': 'button', 'name': 'Go', 'path': '/html/body[1]/a[1]'}]})
        parsed, err = serve._finish_browser_result(
            'nora:box-a', None, self._result_file({'ok': False}),
            os.path.join(self._tmp, 'no-shot.png'))
        self.assertIsNone(err)
        self.assertNotIn('nora:box-a', serve._ELEMENT_TABLES)

    def test_finish_clears_on_unparseable_output(self):
        serve._store_element_table('nora:box-a', {'ok': True, 'elements': [
            {'n': 1, 'role': 'button', 'name': 'Go', 'path': '/html/body[1]/a[1]'}]})
        raw = unittest.mock.Mock()
        raw.stdout = 'not json at all'
        raw.stderr = ''
        parsed, err = serve._finish_browser_result(
            'nora:box-a', raw, os.path.join(self._tmp, 'missing.json'),
            os.path.join(self._tmp, 'no-shot.png'))
        self.assertIsNone(parsed)
        self.assertIn('no parseable result', err)
        self.assertNotIn('nora:box-a', serve._ELEMENT_TABLES)


if __name__ == '__main__':
    unittest.main()
