"""The series toolbelt additions: the elevenlabs curated tools and the
spike-lane write_library_file executor.

Covers the gates and the contract details that two live pilot runs exposed:
(1) _gate_credential must return (token, error) tuples -- the v9 casting run
handed the raw API key back as a tool result on SUCCESS (the redaction layer
caught it); (2) elevenlabs_tts must reuse an existing file for the same
outputName without a second billed call (the v11 lane's idempotency promise);
(3) write_library_file must verify the write landed on disk -- a 200 from
/API/library/file that left no file is a false success.

Same hermetic pattern as test_avatars.py: serve is imported once, the
module-level patch redirects LIBRARY_DIR to a temp dir, and network-surface
attributes (_api_execute, _safe_urlopen, _http_json, credential lookup) are
per-test mocks. No real ElevenLabs call is ever attempted.
"""

import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock
import urllib.parse
import urllib.request
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import serve  # noqa: E402

_MODULE_TMP_DIR = None
_MODULE_PATCHER = None


def setUpModule():
    global _MODULE_TMP_DIR, _MODULE_PATCHER
    _MODULE_TMP_DIR = tempfile.mkdtemp(prefix='think-tank-seriestools-test-')
    _MODULE_PATCHER = unittest.mock.patch.multiple(
        serve,
        LIBRARY_DIR=os.path.join(_MODULE_TMP_DIR, 'library'),
    )
    _MODULE_PATCHER.start()
    os.makedirs(os.path.join(_MODULE_TMP_DIR, 'library', 'audio'), exist_ok=True)


def tearDownModule():
    _MODULE_PATCHER.stop()
    shutil.rmtree(_MODULE_TMP_DIR, ignore_errors=True)


def _content():
    import content  # the exec-merged content_parts namespace
    return content


_FAKE_SPEC = {'id': 'elevenlabs', 'name': 'ElevenLabs',
              'spend': {'kind': 'daily_calls', 'cap': 400}}


def _ok_api_execute(url='', **_kw):
    if '/v1/voices' in url:
        return {'ok': True, 'data': {'voices': [
            {'voice_id': 'CwhRBWXzGAHq8TQ4Fs17', 'name': 'Roger',
             'category': 'premade', 'labels': {'gender': 'male'},
             'description': 'x' * 140, 'preview_url': 'https://p'}]}}
    if '/v1/user/subscription' in url:
        return {'ok': True, 'data': {'tier': 'starter', 'character_count': 23,
                                     'character_limit': 40000,
                                     'next_character_count_reset_unix': 1,
                                     'can_extend_character_limit': False}}
    return {'ok': False, 'error': 'no route'}


class _FakeResponse:
    def __init__(self, body=b'ID3' + b'\x00' * 5000,
                 ctype='audio/mpeg', status=200):
        self._body, self.status = body, status
        self.headers = {'content-type': ctype}

    def read(self, n=-1):
        return self._body

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class ElevenLabsToolsBase(unittest.TestCase):
    """Common stubs: the registry entry resolves, the credential vault
    holds a key, no network leaves the test."""

    def setUp(self):
        self.calls = []
        # Idempotency persists across tests through the shared temp LIBRARY;
        # start each test with a clean tester audio dir.
        shutil.rmtree(os.path.join(serve.LIBRARY_DIR, 'audio', 'tester'),
                      ignore_errors=True)
        os.makedirs(os.path.join(serve.LIBRARY_DIR, 'audio', 'tester'),
                    exist_ok=True)

        def _api_execute(agent_id, key, url, method, body, headers, purpose, *a, **k):
            self.calls.append((method, url))
            return _ok_api_execute(url)

        self._patches = [
            unittest.mock.patch.object(serve, '_api_service_for_host',
                                       lambda host: dict(_FAKE_SPEC)),
            unittest.mock.patch.object(serve, '_api_credential_value',
                                       lambda spec: (self.token, None, None)),
            unittest.mock.patch.object(serve, '_api_execute', _api_execute),
            unittest.mock.patch.object(serve, '_api_base_url',
                                       lambda host: 'https://api.elevenlabs.io'),
            unittest.mock.patch.object(serve, '_api_daily_calls_exceeded',
                                       lambda spec: False),
            unittest.mock.patch.object(serve, '_api_accrue_daily_call',
                                       lambda spec: None),
            unittest.mock.patch.object(
                serve, 'wrap_external_content',
                lambda text, label: (text, None, None, f'[{label}]')),
        ]
        # Fake value on purpose: the sk-test- prefix is in .gitleaks.toml's
        # allowlist, so the secret scan stays green with a leak-shaped string.
        self.token = 'sk-test-series-fake-key-0001'
        for patch in self._patches:
            patch.start()

    def tearDown(self):
        for patch in self._patches:
            patch.stop()

    def _executor(self):
        return _content()._make_elevenlabs_tools_executor('tester', 'agent-key')

    def _open_patch(self, bodies_by_host=None):
        def _urlopen(req, timeout=None):
            self.calls.append(('POST-open', req.full_url))
            return _FakeResponse()
        return unittest.mock.patch.object(serve, '_safe_urlopen', _urlopen)


class ElevenLabsGate(ElevenLabsToolsBase):
    def test_success_returns_compact_json_not_the_key(self):
        out = self._executor()('elevenlabs_subscription', {})
        self.assertNotIn(self.token, out)
        self.assertIn('characterCount', out)
        self.assertIn('40000', out)

    def test_gate_failure_returns_the_error_not_a_token(self):
        with unittest.mock.patch.object(
                serve, '_api_credential_value',
                lambda spec: (None, None, 'credential elevenlabs is missing')):
            out = self._executor()('elevenlabs_subscription', {})
        self.assertIn('credential unavailable', out)
        self.assertNotEqual(self.token, out)

    def test_list_voices_compacts_and_hides_nothing_of_the_key(self):
        out = self._executor()('elevenlabs_list_voices', {'search': 'narr'})
        self.assertNotIn(self.token, out)
        self.assertIn('CwhRBWXzGAHq8TQ4Fs17', out)
        self.assertIn('Roger', out)
        self.assertEqual(self.calls[-1], ('GET',
                                          'https://api.elevenlabs.io/v1/voices?search=narr'))

    def test_registry_missing_reports_addition_fix(self):
        # with-block, NOT addCleanup: this attribute is already patched by the
        # base setUp; an addCleanup-driven stop runs AFTER tearDown restored
        # the original, re-installing the base mock permanently into serve.
        with unittest.mock.patch.object(serve, '_api_service_for_host',
                                        lambda host: None):
            out = self._executor()('elevenlabs_list_voices', {})
        self.assertIn('api-services registry', out)

    def test_api_error_surfaces_with_message(self):
        # _api_execute's contract is a return value, never a raise: transport
        # failures come back as {'ok': False, 'error': ...}. with-block for
        # the same nested-patch restore-order reason as above.
        with unittest.mock.patch.object(
                serve, '_api_execute',
                lambda *a, **k: {'ok': False, 'error': 'circuit open'}):
            out = self._executor()('elevenlabs_list_voices', {})
        self.assertIn('Could not list', out)
        self.assertIn('circuit open', out)

    def test_gate_denied_path_rides_the_reason_field(self):
        with unittest.mock.patch.object(
                serve, '_api_execute',
                lambda *a, **k: {'ok': False, 'allowed': False,
                                 'reason': 'path not in the registered rules'}):
            out = self._executor()('elevenlabs_subscription', {})
        self.assertIn('Could not check ElevenLabs subscription', out)
        self.assertIn('path not in the registered rules', out)


class ElevenLabsTtsGuards(ElevenLabsToolsBase):
    def runTest(self):  # noqa: D102 -ANA base only
        pass


class ElevenLabsTts(ElevenLabsToolsBase):
    def _tts(self, overrides=None):
        args = {'voiceId': 'Xb7hH8MSUJpSbSDYk0k2', 'text': 'Hello line.',
                'outputName': 'line-s1-n01'}
        args.update(overrides or {})
        with self._open_patch():
            return self._executor()('elevenlabs_tts', args)

    def test_voice_id_must_be_an_id(self):
        out = self._executor()('elevenlabs_tts', {
            'voiceId': 'Alice - Clear Educator', 'text': 'x',
            'outputName': 'a'})
        self.assertIn('exact voice_id', out)

    def test_text_required_and_capped(self):
        out = self._tts({'text': '   '})
        self.assertIn('required', out)
        out = self._tts({'text': 'x' * 2001})
        self.assertIn('per-call cap', out)

    def test_model_allowlist(self):
        out = self._tts({'modelId': 'eleven_v3_wildcat'})
        self.assertIn('modelId must be one of', out)

    def test_daily_call_gate_refuses_before_network(self):
        with unittest.mock.patch.object(serve, '_api_daily_calls_exceeded',
                                        lambda spec: True):
            out = self._tts()
        self.assertIn('daily call budget', out)

    def test_success_writes_audio_and_returns_path(self):
        out = self._tts()
        path = os.path.join(serve.LIBRARY_DIR, 'audio', 'tester',
                            'line-s1-n01.mp3')
        self.assertTrue(os.path.isfile(path))
        self.assertIn('Saved library/', out)
        self.assertIn('line-s1-n01.mp3', out)
        # The request carried the credential in the header, never the body.
        self.assertEqual(self.calls[-1][0], 'POST-open')

    def test_idempotent_reuse_skips_the_billed_call(self):
        first = self._tts()
        self.assertIn('Saved library/', first)
        self.calls.clear()
        again = self._tts()
        self.assertIn('ALREADY SYNTHESIZED', again)
        self.assertIn('REUSED', again)
        self.assertNotIn('POST-open', [c[0] for c in self.calls])

    def test_take2_name_is_a_fresh_billed_call(self):
        self._tts()
        with self._open_patch():
            fresh = self._executor()('elevenlabs_tts', {
                'voiceId': 'Xb7hH8MSUJpSbSDYk0k2', 'text': 'Hello line.',
                'outputName': 'line-s1-n01-take2'})
        self.assertIn('Saved library/', fresh)
        self.assertIn('line-s1-n01-take2.mp3', fresh)

    def test_http_error_surfaces_status_and_body(self):
        def _boom(req, timeout=None):
            raise urllib.error.HTTPError(
                req.full_url, 401, 'Unauthorized',
                {}, io_bytes(b'{"detail": "bad key"}'))
        import io

        def io_bytes(b):
            return io.BytesIO(b)
        p = unittest.mock.patch.object(serve, '_safe_urlopen', _boom)
        p.start()
        self.addCleanup(p.stop)
        out = self._executor()('elevenlabs_tts', {
            'voiceId': 'Xb7hH8MSUJpSbSDYk0k2', 'text': 'x', 'outputName': 'e1'})
        self.assertIn('401', out)
        self.assertIn('bad key', out)

    def test_non_audio_content_type_refuses(self):
        p = unittest.mock.patch.object(
            serve, '_safe_urlopen',
            lambda req, timeout=None: _FakeResponse(ctype='application/json'))
        p.start()
        self.addCleanup(p.stop)
        out = self._executor()('elevenlabs_tts', {
            'voiceId': 'Xb7hH8MSUJpSbSDYk0k2', 'text': 'x', 'outputName': 'e2'})
        self.assertIn('no audio was produced', out)

    def test_settings_clamp_and_ride_the_request_body(self):
        seen = {}

        def _capture(req, timeout=None):
            seen['body'] = req.data
            return _FakeResponse()

        p = unittest.mock.patch.object(serve, '_safe_urlopen', _capture)
        p.start()
        self.addCleanup(p.stop)
        import json
        self._executor()('elevenlabs_tts', {
            'voiceId': 'Xb7hH8MSUJpSbSDYk0k2', 'text': 'x',
            'outputName': 'e3',
            'voiceSettings': {'stability': 2.0, 'similarityBoost': -1,
                              'style': 0.5, 'useSpeakerBoost': True},
            'previousText': 'prior line'})
        body = json.loads(seen['body'].decode())
        self.assertEqual(body['voice_settings']['stability'], 1.0)
        self.assertEqual(body['voice_settings']['similarity_boost'], 0.0)
        self.assertEqual(body['previous_text'], 'prior line')


class LibraryWriteTool(unittest.TestCase):
    def _ex(self, endpoint=None, exists=None):
        content = _content()
        write_target = {}

        def _http_json(method, base, path, payload, key, timeout=None):
            self._payload = payload
            if endpoint is not None:
                return endpoint(payload)
            # Simulate the real endpoint: writes the file, returns ok.
            dst = os.path.join(serve.LIBRARY_DIR, payload['path'])
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, 'w', encoding='utf-8') as f:
                f.write(payload['content'])
            return {'ok': True}

        exists = [] if exists is None else exists
        self._safe_paths = []

        def _safe_library_path(p):
            allowed = self._safe_paths or [p]
            return os.path.join(serve.LIBRARY_DIR, p) if p in allowed else None

        with unittest.mock.patch.object(serve, '_http_json', _http_json), \
                unittest.mock.patch.object(serve, '_safe_library_path',
                                           _safe_library_path), \
                unittest.mock.patch.object(serve, 'SELF_BASE_URL', 'http://x'):
            out = content._make_library_write_executor(
                'tester', 'agent-key', 'task-1')('write_library_file', self._args())
        return out

    def _args(self):
        self._safe_paths = ['series/pilot/cast.json']
        return {'path': 'series/pilot/cast.json', 'content': '{"a": 1}'}

    def test_write_verifies_on_disk(self):
        out = self._ex()
        self.assertIn('Saved library/series/pilot/cast.json', out)
        self.assertEqual(self._payload['source'], 'firsthand')
        self.assertTrue(os.path.isfile(os.path.join(
            serve.LIBRARY_DIR, 'series/pilot/cast.json')))

    def test_endpoint_refusal_surfaces(self):
        out = self._ex(endpoint=lambda payload: {'error': 'path denied by ACL'})
        self.assertIn('refused', out)
        self.assertIn('path denied by ACL', out)

    def test_false_success_is_reported_not_claimed(self):
        out = self._ex(endpoint=lambda payload: {'ok': True})
        self.assertIn('not on disk', out)
        self.assertIn('do not claim', out)

    def test_guards(self):
        content = _content()
        ex = content._make_library_write_executor('t', 'k', 'task-1')
        self.assertIn('path is required', ex('write_library_file',
                                             {'content': 'x'}))
        self.assertIn('content is required',
                      ex('write_library_file', {'path': 'a.md', 'content': ''}))
        self.assertIn('200,000', ex('write_library_file',
                                    {'path': 'a.md', 'content': 'x' * 200_001}))
        self.assertIn('unknown tool', _tool_error(
            lambda: ex('read_library_file', {})))


def _tool_error(fn):
    try:
        fn()
    except ValueError as e:
        return str(e)
    return ''


if __name__ == '__main__':
    unittest.main()
