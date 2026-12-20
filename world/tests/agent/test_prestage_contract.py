"""Deliverable-contract pre-staging tests (operator fidelity work).

Covers `_parse_deliverable_contract` (the [deliverable-contract] grammar,
including the `source:` Library-doc line) and `_prestage_contract_files`
(byte-exact pre-stage into a staged workspace before the model runs, with
resume and repair semantics). No model calls; LIBRARY_DIR is redirected into
a throwaway temp dir.
"""
import hashlib
import os
import shutil
import sys
import tempfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve  # noqa: E402
import content  # noqa: E402


def _sha(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _contract_text(paths, digests, source=None):
    lines = ['[deliverable-contract]', 'requested-files:']
    lines += [f'    {p}' for p in paths]
    lines.append('digests:')
    lines += [f'    {p} sha256={d}' for p, d in digests.items()]
    if source:
        lines.append(f'source: {source}')
    lines.append('[/deliverable-contract]')
    return '\n'.join(lines) + '\n'


# ---- _parse_deliverable_contract ----

def test_parse_contract_absent_block_is_no_contract():
    assert content._parse_deliverable_contract(
        'Just some ordinary instructions.\n') is None
    assert content._parse_deliverable_contract('') is None
    assert content._parse_deliverable_contract(None) is None
    assert content._parse_deliverable_contract(
        '[deliverable-contract]\nnever closed\n') is None


def test_parse_contract_full_grammar():
    d = _sha('x')
    contract = content._parse_deliverable_contract(
        'Background prose.\n' + _contract_text(
            ['world/tools/a.py', 'world/tests/tools/test_a.py'],
            {'world/tools/a.py': d}, source='analysis/payload.md'))
    assert contract == {
        'requestedFiles': ['world/tools/a.py',
                           'world/tests/tools/test_a.py'],
        'digests': {'world/tools/a.py': d},
        'source': 'analysis/payload.md'}


def test_parse_contract_bad_digest_skipped():
    contract = content._parse_deliverable_contract(_contract_text(
        [], {'world/tools/a.py': 'z' * 64, 'world/tools/b.py': 'a' * 64}))
    assert 'requestedFiles' not in contract
    assert list(contract['digests']) == ['world/tools/b.py']


def test_parse_contract_absolute_source_dropped():
    contract = content._parse_deliverable_contract(
        _contract_text([], {'world/a.py': _sha('x')}, source='/etc/passwd'))
    assert 'source' not in contract
    assert contract['digests'] == {'world/a.py': _sha('x')}


def test_parse_contract_comment_lines_ignored():
    text = ('[deliverable-contract]\n'
            '# a comment\n'
            'requested-files:\n'
            '    world/a.py\n'
            'digests:\n'
            '[/deliverable-contract]\n')
    contract = content._parse_deliverable_contract(text)
    assert contract == {'requestedFiles': ['world/a.py']}


# ---- _prestage_contract_files ----

class PrestageFixture:
    def setup_method(self):
        self.tmp = tempfile.mkdtemp(prefix='tt-prestage-')
        self.lib = os.path.join(self.tmp, 'library')
        os.makedirs(os.path.join(self.lib, 'analysis'), exist_ok=True)
        self._lib_patch = mock.patch.object(
            serve, 'LIBRARY_DIR', self.lib)
        self._lib_patch.start()

    def teardown_method(self):
        self._lib_patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def seed_doc(self, blocks):
        with open(os.path.join(self.lib, 'analysis', 'payload.md'),
                  'w', encoding='utf-8') as fh:
            for block in blocks:
                fh.write('```\n' + block + '```\n')
        return os.path.join('analysis', 'payload.md')

    def stage(self):
        stage = os.path.join(self.tmp, 'stage')
        os.makedirs(stage, exist_ok=True)
        return stage

    def task(self, paths, source='analysis/payload.md'):
        digests = {p: self._digests[p] for p in paths}
        return {'id': 't9', 'title': 'Deliver it',
                'instructions': 'Do the thing.\n' + _contract_text(
                    paths, digests, source=source)}


class TestPrestageFreshWrite(PrestageFixture):
    def test_prestages_contracted_files(self):
        payload = 'def answer():\n    return 42\n'
        self._digests = {'world/tools/a.py': _sha(payload)}
        source = self.seed_doc([payload, 'other\n'])
        task = self.task(['world/tools/a.py'], source=source)
        stage = self.stage()
        result = content._prestage_contract_files(task, stage)
        assert result == {'source': source,
                          'files': ['world/tools/a.py'],
                          'fresh': ['world/tools/a.py'],
                          'resumed': []}
        with open(os.path.join(stage, 'world', 'tools', 'a.py')) as fh:
            assert fh.read() == payload


class TestPrestageResume(PrestageFixture):
    def test_matching_existing_file_is_resumed_not_rewritten(self):
        payload = 'existing bytes\n'
        self._digests = {'world/tools/a.py': _sha(payload)}
        source = self.seed_doc([payload])
        task = self.task(['world/tools/a.py'], source=source)
        stage = self.stage()
        target = os.path.join(stage, 'world', 'tools', 'a.py')
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, 'w') as fh:
            fh.write(payload)
        old_mtime = os.stat(target).st_mtime_ns
        result = content._prestage_contract_files(task, stage)
        assert result['resumed'] == ['world/tools/a.py']
        assert result['fresh'] == []
        assert os.stat(target).st_mtime_ns == old_mtime


class TestPrestageDegrade(PrestageFixture):
    def setup_method(self):
        super().setup_method()
        self._digests = {}

    def test_no_contract_returns_none(self):
        payload = 'x\n'
        source = self.seed_doc([payload])
        task = {'id': 't1', 'title': 'no block here',
                'instructions': 'plain\n'}
        assert content._prestage_contract_files(task, self.stage()) is None
        empty = {'id': 't1', 'title': 'Deliver it',
                 'instructions': _contract_text([], {}, source=source)}
        assert content._prestage_contract_files(empty, self.stage()) is None

    def test_digest_not_in_document_returns_none(self):
        payload = 'real\n'
        self.seed_doc([payload])
        self._digests = {'world/a.py': _sha('ghost\n')}
        task = self.task(['world/a.py'])
        assert content._prestage_contract_files(task, self.stage()) is None

    def test_missing_or_escaping_source_returns_none(self):
        self.seed_doc(['x\n'])
        self._digests = {'world/a.py': _sha('x\n')}
        task = self.task(['world/a.py'], source='analysis/absent.md')
        assert content._prestage_contract_files(task, self.stage()) is None
        task = self.task(['world/a.py'], source='../escape.md')
        assert content._prestage_contract_files(task, self.stage()) is None

    def test_escaping_target_path_skipped(self):
        payload = 'x\n'
        self._digests = {'../outside.py': _sha(payload)}
        source = self.seed_doc([payload])
        task = self.task(['../outside.py'], source=source)
        stage = self.stage()
        assert content._prestage_contract_files(task, stage) is None
        assert os.listdir(stage) == []


class TestPrestageTitleContract(PrestageFixture):
    def test_title_block_used_when_instructions_stripped(self):
        # The workroom executor merges title+instructions into the backlog
        # and passes instructions=None; pressoffice contract cards carry the
        # contract in the TITLE.
        payload = 'title payload\n'
        self._digests = {'world/a.py': _sha(payload)}
        source = self.seed_doc([payload])
        task = {'id': 't5', 'instructions': None,
                'title': 'Deliver it\n' + _contract_text(
                    ['world/a.py'],
                    {'world/a.py': self._digests['world/a.py']},
                    source=source)}
        stage = self.stage()
        result = content._prestage_contract_files(task, stage)
        assert result['fresh'] == ['world/a.py']
        with open(os.path.join(stage, 'world', 'a.py')) as fh:
            assert fh.read() == payload


class TestPrestageLogs(PrestageFixture):
    def test_log_action_called_with_result(self):
        payload = 'logged\n'
        self._digests = {'world/a.py': _sha(payload)}
        source = self.seed_doc([payload])
        task = self.task(['world/a.py'], source=source)
        stage = self.stage()
        with mock.patch.object(serve, 'log_action') as logged:
            result = content._prestage_contract_files(task, stage)
        assert result['fresh'] == ['world/a.py']
        call = logged.call_args
        assert call.args[0] == 'system'
        assert call.args[1] == 'contract_prestage'
        assert call.args[2]['taskId'] == 't9'
        assert call.args[2]['fresh'] == ['world/a.py']
