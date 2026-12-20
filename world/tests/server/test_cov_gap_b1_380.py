"""Coverage-gap tests for serve_parts/380_captcha_solve.py: the
copy-from-library channel helpers (parse / fenced-block split / library
resolution / host-side copy). No live network, no model calls; LIBRARY_DIR is
redirected into a throwaway temp dir so nothing touches the live library.
"""
import hashlib
import os
import shutil
import sys
import tempfile
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import serve  # noqa: E402

_MODULE_TMP_DIR = None
_MODULE_PATCHER = None


def setUpModule():
    global _MODULE_TMP_DIR, _MODULE_PATCHER
    _MODULE_TMP_DIR = tempfile.mkdtemp(prefix='tt-cov-b1-380-')
    _MODULE_PATCHER = unittest.mock.patch.object(
        serve, 'LIBRARY_DIR', os.path.join(_MODULE_TMP_DIR, 'library'))
    _MODULE_PATCHER.start()


def tearDownModule():
    _MODULE_PATCHER.stop()
    shutil.rmtree(_MODULE_TMP_DIR, ignore_errors=True)


def _seed(name, content):
    path = os.path.join(serve.LIBRARY_DIR, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write(content)
    return path


# ---- _parse_copy_from_library ----

def test_parse_copy_plain_three_token():
    spec = serve._parse_copy_from_library('copy-from-library analysis/doc.md out/answer.md')
    assert spec == {'source': 'analysis/doc.md', 'target': 'out/answer.md',
                    'digest': None}


def test_parse_copy_with_sha256():
    spec = serve._parse_copy_from_library(
        'copy-from-library docs/x.txt tools/y.py '
        'sha256=' + 'a' * 64)
    assert spec['source'] == 'docs/x.txt'
    assert spec['target'] == 'tools/y.py'
    assert spec['digest'] == 'a' * 64


def test_parse_copy_uppercase_digest_lowered():
    spec = serve._parse_copy_from_library(
        'copy-from-library a.txt b.txt sha256=' + 'AB' * 32)
    assert spec['digest'] == 'ab' * 32


def test_parse_copy_unsafe_chars_fall_through():
    assert serve._parse_copy_from_library(
        'copy-from-library a.txt b.txt; rm -rf /') is None
    assert serve._parse_copy_from_library(
        'copy-from-library a.txt b.txt | cat') is None


def test_parse_copy_non_grammar_fall_through():
    assert serve._parse_copy_from_library('ls -la') is None
    assert serve._parse_copy_from_library(
        'copy-from-library a.txt b.txt extra-token') is None
    assert serve._parse_copy_from_library('') is None
    assert serve._parse_copy_from_library(None) is None


# ---- _library_fenced_blocks ----

def test_fenced_blocks_no_fence():
    assert serve._library_fenced_blocks('just text\nno fence\n') == []
    assert serve._library_fenced_blocks('') == []
    assert serve._library_fenced_blocks(None) == []


def test_fenced_blocks_bare_close():
    doc = 'intro\n```python\nprint(1)\n```\ntail\n'
    blocks = serve._library_fenced_blocks(doc)
    assert blocks == ['print(1)\n']


def test_fenced_blocks_shared_line_close():
    doc = '```\nvalue = {"a": 1}\n```\n'
    blocks = serve._library_fenced_blocks(doc)
    assert blocks == ['value = {"a": 1}\n']


def test_fenced_blocks_multiple():
    doc = '```\nfirst\n```\nmid text\n```\nsecond\n```\n'
    blocks = serve._library_fenced_blocks(doc)
    assert blocks == ['first\n', 'second\n']


def test_fenced_blocks_unterminated_fence_dropped():
    assert serve._library_fenced_blocks('```\nnever closed\n') == []


# ---- _resolve_library_source ----

def test_resolve_library_good_path():
    _seed('notes/plain.md', 'hello\n')
    abs_path, block_n, err = serve._resolve_library_source('notes/plain.md')
    assert err is None
    assert abs_path.endswith('notes/plain.md')
    assert block_n is None


def test_resolve_library_block_selector():
    _seed('sel.md', '```\na\n```\n')
    abs_path, block_n, err = serve._resolve_library_source('sel.md#2')
    assert err is None
    assert block_n == 2


def test_resolve_library_bad_selector():
    _, _, err = serve._resolve_library_source('notes.md#two')
    assert 'bad block selector' in err


def test_resolve_library_rejects_escaping_paths():
    assert 'relative inside' in serve._resolve_library_source(
        '../outside.md')[2]
    assert 'relative inside' in serve._resolve_library_source(
        '/etc/passwd')[2]
    assert 'relative inside' in serve._resolve_library_source('')[2]


def test_resolve_library_rejects_outside_containment():
    os.makedirs(os.path.join(_MODULE_TMP_DIR, 'outside'), exist_ok=True)
    _seed('link.md', 'x\n')
    link = os.path.join(serve.LIBRARY_DIR, 'link.md')
    os.remove(link)
    os.symlink(os.path.join(_MODULE_TMP_DIR, 'outside'),
               link)
    _, _, err = serve._resolve_library_source('link.md')
    assert 'outside the library' in err
    os.remove(link)


def test_resolve_library_rejects_hidden_file():
    _seed('.secret.md', 'x\n')
    _, _, err = serve._resolve_library_source('.secret.md')
    assert 'hidden file' in err


def test_resolve_library_missing_file():
    _, _, err = serve._resolve_library_source('notes/never.md')
    assert 'library file not found' in err


# ---- _perform_copy_from_library ----

def _sha(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def test_perform_copy_writes_exact_bytes(tmp_path):
    payload = 'def answer():\n    return 42\n'
    doc = f'```\n{payload}```\n'
    _seed('doc/one.md', doc)
    spec = {'source': 'doc/one.md#1', 'target': 'out/answer.py',
            'digest': _sha(payload)}
    sandbox = str(tmp_path / 'sandbox')
    result = serve._perform_copy_from_library(spec, sandbox)
    assert result['exitCode'] == 0
    assert result['timedOut'] is False
    written = os.path.join(sandbox, 'out', 'answer.py')
    with open(written, encoding='utf-8') as fh:
        assert fh.read() == payload
    assert 'wrote' in result['stdout']
    assert '#1' in result['stdout']
    assert result['stderr'] == ''


def test_perform_copy_digest_mismatch_writes_nothing(tmp_path):
    payload = 'real bytes\n'
    _seed('doc/two.md', f'```\n{payload}```\n')
    spec = {'source': 'doc/two.md#1', 'target': 'out/x.py',
            'digest': '0' * 64}
    sandbox = str(tmp_path / 'sandbox')
    result = serve._perform_copy_from_library(spec, sandbox)
    assert result['exitCode'] == 1
    assert 'sha256 mismatch' in result['stderr']
    assert 'nothing was written' in result['stderr']
    assert not os.path.exists(os.path.join(sandbox, 'out', 'x.py'))


def test_perform_copy_whole_file_without_selector(tmp_path):
    payload = 'whole file\n'
    _seed('doc/three.md', payload)
    spec = {'source': 'doc/three.md', 'target': 'copy.md', 'digest': None}
    sandbox = str(tmp_path / 'sandbox')
    result = serve._perform_copy_from_library(spec, sandbox)
    assert result['exitCode'] == 0
    with open(os.path.join(sandbox, 'copy.md')) as fh:
        assert fh.read() == payload


def test_perform_copy_block_out_of_range(tmp_path):
    _seed('doc/four.md', '```\nonly one\n```\n')
    spec = {'source': 'doc/four.md#3', 'target': 'y.py', 'digest': None}
    result = serve._perform_copy_from_library(spec, str(tmp_path / 's'))
    assert result['exitCode'] == 1
    assert 'block #3 not found' in result['stderr']


def test_perform_copy_source_errors(tmp_path):
    sandbox = str(tmp_path / 's')
    spec = {'source': 'missing.md', 'target': 'y.py', 'digest': None}
    result = serve._perform_copy_from_library(spec, sandbox)
    assert result['exitCode'] == 1
    assert 'library file not found' in result['stderr']
    spec = {'source': 'notes.md#nope', 'target': 'y.py', 'digest': None}
    result = serve._perform_copy_from_library(spec, sandbox)
    assert result['exitCode'] == 1
    assert 'bad block selector' in result['stderr']
    spec = {'source': '../escape.md', 'target': 'y.py', 'digest': None}
    result = serve._perform_copy_from_library(spec, sandbox)
    assert result['exitCode'] == 1
    assert 'relative inside' in result['stderr']


def test_perform_copy_bad_targets(tmp_path):
    payload = 'x\n'
    _seed('doc/five.md', payload)
    sandbox = str(tmp_path / 'sandbox')
    for bad in ('/tmp/abs.py', '../up.py', './.hidden.py', 'dir/.secret.py'):
        spec = {'source': 'doc/five.md', 'target': bad, 'digest': None}
        result = serve._perform_copy_from_library(spec, sandbox)
        assert result['exitCode'] == 1, bad
        assert 'relative path inside the workspace' in result['stderr']


def test_perform_copy_target_escape_symlink(tmp_path):
    payload = 'x\n'
    _seed('doc/six.md', payload)
    sandbox = str(tmp_path / 'sandbox')
    os.makedirs(sandbox, exist_ok=True)
    outside = str(tmp_path / 'outside')
    os.makedirs(outside)
    os.symlink(outside, os.path.join(sandbox, 'door'))
    spec = {'source': 'doc/six.md', 'target': 'door/pwn.py', 'digest': None}
    result = serve._perform_copy_from_library(spec, sandbox)
    assert result['exitCode'] == 1
    assert 'outside the workspace' in result['stderr']


def test_perform_copy_never_raises(tmp_path):
    # Malformed spec shape degrades to a failure result, not an exception.
    result = serve._perform_copy_from_library(
        {'target': 'x.py'}, str(tmp_path))
    assert result['exitCode'] == 1
    assert 'copy-from-library failed' in result['stderr']
