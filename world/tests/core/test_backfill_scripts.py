"""dankornas_fulltext_backfill helper tests: corpus parsing, resume
filtering, the fetch normalization, and the throttled main loop over a
mocked HTTP surface (module loaded from scripts/ by path)."""
import importlib.util
import io
import json
import os
import sys
import unittest
import unittest.mock
import urllib.request

_spec = importlib.util.spec_from_file_location(
    'dank_backfill', os.path.join(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))), '..',
        'scripts', 'dankornas_fulltext_backfill.py'))
dbf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dbf)


class LoadJson(unittest.TestCase):
    def test_missing_and_corrupt_return_default(self):
        self.assertIsNone(dbf.load_json('/nonexistent/x.json', None))
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, 'bad.json')
            with open(p, 'w') as fh:
                fh.write('{nope')
            self.assertEqual(dbf.load_json(p, {}), {})


class ParentIds(unittest.TestCase):
    def test_collects_unique_parent_ids(self):
        corpus = [
            {'pairs': [{'parent_id': 'p1'}, {'parent_id': 'p2'}]},
            {'pairs': [{'parent_id': 'p1'}, {}]},
            {'pairs': None},
            {},
        ]
        self.assertEqual(dbf.parent_ids(corpus), ['p1', 'p2'])
        self.assertEqual(dbf.parent_ids([]), [])


class FetchOne(unittest.TestCase):
    def _resp(self, payload):
        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b''
        with unittest.mock.patch.object(
                urllib.request, 'urlopen',
                side_effect=lambda req, **k: Resp()), \
                unittest.mock.patch.object(json, 'load',
                                           return_value=payload):
            return dbf.fetch_one('p9')

    def test_full_record(self):
        rec = self._resp({'tweet': {'text': 'full text',
                                    'author': {'screen_name': 'jane'},
                                    'likes': 5,
                                    'created_at': 'yesterday'}})
        self.assertEqual(rec['text'], 'full text')
        self.assertEqual(rec['author'], 'jane')
        self.assertEqual(rec['likes'], 5)
        self.assertIn('fetched_at', rec)

    def test_empty_text_is_none(self):
        self.assertIsNone(self._resp({'tweet': {}}))


class MainLoop(unittest.TestCase):
    def _corpus(self):
        return [{'pairs': [{'parent_id': 'p1'}]},
                {'pairs': [{'parent_id': 'p2'}]}]

    def test_resumes_and_saves(self):
        src = self._corpus()
        out = {}
        with unittest.mock.patch.object(dbf, 'SRC', 'src.json'), \
                unittest.mock.patch.object(dbf, 'OUT', 'out.json'), \
                unittest.mock.patch.object(
                    dbf, 'load_json',
                    # the STORE loader returns the live dict so fills land
                    # where the assertions look
                    side_effect=lambda p, d: src if p == 'src.json'
                    else out if p == 'out.json' else d), \
                unittest.mock.patch.object(
                    dbf, 'fetch_one',
                    side_effect=lambda pid: {'text': f'text-{pid}',
                                             'fetched_at': 1}), \
                unittest.mock.patch.object(
                    dbf, 'time', object_sleep()), \
                unittest.mock.patch('sys.stdout',
                                    new=io.StringIO()) as out_io, \
                unittest.mock.patch.object(sys, 'argv',
                                           ['dank.py', '--rps', '1000']):
            rc = dbf.main()
        self.assertEqual(rc, 0)
        self.assertEqual(sorted(out), ['p1', 'p2'])
        self.assertIn('done: ok=2', out_io.getvalue())

    def test_existing_fulltext_is_skipped(self):
        src = self._corpus()
        out = {'p1': {'text': 'already'}}
        fetched = []

        def fake_fetch(pid):
            fetched.append(pid)
            return {'text': f'text-{pid}', 'fetched_at': 1}

        def fake_load(path, default):
            if path == 'src.json':
                return src
            if path == 'out.json':
                return dict(out)
            return default
        with unittest.mock.patch.object(dbf, 'SRC', 'src.json'), \
                unittest.mock.patch.object(dbf, 'OUT', 'out.json'), \
                unittest.mock.patch.object(dbf, 'load_json',
                                           side_effect=fake_load), \
                unittest.mock.patch.object(dbf, 'fetch_one',
                                           side_effect=fake_fetch), \
                unittest.mock.patch.object(dbf, 'time', object_sleep()), \
                unittest.mock.patch('sys.stdout', new=io.StringIO()), \
                unittest.mock.patch.object(sys, 'argv',
                                           ['dank.py', '--rps', '1000']):
            dbf.main()
        self.assertEqual(fetched, ['p2'])

    def test_fetch_misses_recorded(self):
        src = self._corpus()
        out = {}

        def fake_load(path, default):
            if path == 'src.json':
                return src
            if path == 'out.json':
                return dict(out)
            return default
        with unittest.mock.patch.object(dbf, 'SRC', 'src.json'), \
                unittest.mock.patch.object(dbf, 'OUT', 'out.json'), \
                unittest.mock.patch.object(dbf, 'load_json',
                                           side_effect=fake_load), \
                unittest.mock.patch.object(
                    dbf, 'fetch_one', side_effect=OSError('rate limited')), \
                unittest.mock.patch.object(dbf, 'time', object_sleep()), \
                unittest.mock.patch('sys.stdout',
                                    new=io.StringIO()) as out_io, \
                unittest.mock.patch.object(sys, 'argv',
                                           ['dank.py', '--rps', '1000']):
            rc = dbf.main()
        self.assertEqual(rc, 0)
        self.assertEqual(out, {})
        self.assertIn('miss=2', out_io.getvalue())

    def test_empty_corpus_fails(self):
        with unittest.mock.patch.object(dbf, 'SRC', 'src.json'), \
                unittest.mock.patch.object(dbf, 'load_json',
                                           return_value=[]), \
                unittest.mock.patch('sys.stderr', new=io.StringIO()), \
                unittest.mock.patch.object(sys, 'argv',
                                           ['dank.py', '--rps', '1000']):
            self.assertEqual(dbf.main(), 1)


def object_sleep():
    m = unittest.mock.MagicMock()
    return m
