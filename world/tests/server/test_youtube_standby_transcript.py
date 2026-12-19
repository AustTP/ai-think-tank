import os
import sys
import importlib.util
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(
    os.path.dirname(__file__), '..', '..')))

import serve  # noqa: E402

_HAS_YTA = importlib.util.find_spec('youtube_transcript_api') is not None


def _armed(on=True):
    """Patch the triple opt-in gate (_youtube_standby_enabled)."""
    return mock.patch.object(serve, '_youtube_standby_enabled',
                             return_value=on)


class StandbyGate(unittest.TestCase):
    def test_gate_off_is_the_honest_refusal(self):
        with _armed(False):
            text, err = serve._youtube_standby_transcript(
                'https://youtu.be/abc')
        self.assertIsNone(text)
        self.assertEqual(err, 'standby lane not enabled')

    def test_bad_url_never_reaches_the_cli(self):
        with _armed(True), mock.patch.object(
                serve, '_colab_cli') as cli:
            text, err = serve._youtube_standby_transcript('https://evil.com')
        self.assertIsNone(text)
        self.assertIn('video id', err)
        cli.assert_not_called()


class StandbyExec(unittest.TestCase):
    def _run(self, out='__WHISPER__{"ok": true, "text": "hello talk body ok with plenty of words to clear the minimum length check"}',
             rc=0, side_effect=None, ready=True):
        with _armed(True), \
             mock.patch.object(serve, '_youtube_video_id',
                               return_value='abc'), \
             mock.patch.object(serve, '_load_env',
                               return_value={'YOUTUBE_STANDBY_ENABLED': '1'}), \
             mock.patch.object(serve, '_youtube_standby_ready',
                               return_value=ready), \
             mock.patch.object(serve, '_youtube_standby_warm',
                               return_value=(True, 'warm')), \
             mock.patch.object(serve, '_colab_cli',
                               side_effect=side_effect,
                               return_value=(rc, out)) as cli:
            result = serve._youtube_standby_transcript(
                'https://youtu.be/abc', 'en')
        return result, cli

    def test_dead_session_rewarms_before_exec(self):
        # Colab free-tier sessions die on idle; the lane re-provisions via
        # the warm pass instead of erroring on every call.
        with _armed(True), \
             mock.patch.object(serve, '_youtube_video_id',
                               return_value='abc'), \
             mock.patch.object(serve, '_load_env',
                               return_value={'YOUTUBE_STANDBY_ENABLED': '1'}), \
             mock.patch.object(serve, '_youtube_standby_ready',
                               return_value=False), \
             mock.patch.object(serve, '_youtube_standby_warm',
                               return_value=(True, 'warmed ok')) as warm, \
             mock.patch.object(serve, '_colab_cli',
                               return_value=(0, '__WHISPER__{"ok": true, '
                                             '"text": "hello talk body ok with '
                                             'plenty of words to clear the '
                                             'minimum length check"}')):
            text, err = serve._youtube_standby_transcript(
                'https://youtu.be/abc', 'en')
        self.assertIsNone(err)
        warm.assert_called_once()

    def test_rewarm_failure_is_an_honest_error(self):
        with _armed(True), \
             mock.patch.object(serve, '_youtube_video_id',
                               return_value='abc'), \
             mock.patch.object(serve, '_load_env',
                               return_value={'YOUTUBE_STANDBY_ENABLED': '1'}), \
             mock.patch.object(serve, '_youtube_standby_ready',
                               return_value=False), \
             mock.patch.object(serve, '_youtube_standby_warm',
                               return_value=(False, 'provision failed: quota')), \
             mock.patch.object(serve, '_colab_cli') as cli:
            text, err = serve._youtube_standby_transcript(
                'https://youtu.be/abc', 'en')
        self.assertIsNone(text)
        self.assertIn('re-warm failed', err)
        self.assertIn('provision failed', err)
        cli.assert_not_called()

    def test_success_parses_the_marker_from_full_output(self):
        # The payload line can be up to 200k chars; a tail slice would cut
        # the marker, so the parse runs over the FULL stdout.
        big = 'x' * 100000
        (text, err), cli = self._run(
            out='noise\n' + '__WHISPER__{"ok": true, "text": "%s"}' % big)
        self.assertIsNone(err)
        self.assertEqual(len(text), 100000)
        args, kwargs = cli.call_args
        self.assertEqual(args[0], 'exec')
        self.assertIn('-s', args)
        self.assertEqual(kwargs.get('timeout'), 1800)
        code = kwargs.get('input') or ''
        # The runtime script: yt-dlp download + faster-whisper, no Apify.
        self.assertIn('yt-dlp', code)
        self.assertIn('faster_whisper', code)
        self.assertNotIn('apify', code.lower())
        # yt-dlp 2026.12+ needs a named JS runtime for YouTube (EJS); the
        # script names node when the runtime has one.
        self.assertIn("'--js-runtimes', 'node'", code)

    def test_cli_failure_surfaces_tail(self):
        (text, err), _cli = self._run(rc=1, out='colab says no')
        self.assertIsNone(text)
        self.assertIn('rc=1', err)
        self.assertIn('colab says no', err)

    def test_no_marker_is_an_honest_error(self):
        (text, err), _cli = self._run(out='nothing useful')
        self.assertIsNone(text)
        self.assertIn('no result marker', err)

    def test_payload_failure_is_surfaced(self):
        (text, err), _cli = self._run(
            out='__WHISPER__{"ok": false, "error": "OOM on runtime"}')
        self.assertIsNone(text)
        self.assertIn('OOM on runtime', err)

    def test_cli_exception_is_soft(self):
        (text, err), _cli = self._run(side_effect=RuntimeError('cli died'))
        self.assertIsNone(text)
        self.assertIn('cli died', err)

    def test_proxy_rides_the_runtime_script(self):
        (text, err), cli = self._run()
        self.assertIsNone(err)
        code = cli.call_args.kwargs.get('input') or ''
        # Proxy unset here: the script's proxy var is None (the guarded
        # branch is present but not taken).
        self.assertIn('proxy = None', code)
        self.assertNotIn("proxy = 'http", code)

    def test_proxy_set_rides_the_runtime_script(self):
        with _armed(True), \
             mock.patch.object(serve, '_youtube_video_id',
                               return_value='abc'), \
             mock.patch.object(serve, '_load_env',
                               return_value={
                                   'YOUTUBE_RESIDENTIAL_PROXY_URL':
                                       'http://resi.example:8080'}), \
             mock.patch.object(serve, '_colab_cli',
                               return_value=(0,
                                             '__WHISPER__{"ok": true, '
                                             '"text": "hello talk body ok with plenty of words to clear the minimum length check"}')
                                             ) as cli:
            text, err = serve._youtube_standby_transcript(
                'https://youtu.be/abc', 'en')
        self.assertIsNone(err)
        code = cli.call_args.kwargs.get('input') or ''
        self.assertIn("proxy = 'http://resi.example:8080'", code)


class StandbyWarm(unittest.TestCase):
    """The warm pass: stack install + the EJS-era yt-dlp requirements."""

    _STATE_OK = ('{"yt_dlp": true, "youtube_transcript_api": true, '
                 '"faster_whisper": true, "transformers": true, "torch": true, '
                 '"PIL": true, "ffmpeg": true, "deno": false, "node": true}')

    def _run(self, out, rc=0):
        with mock.patch.object(serve, '_colab_standby_ensure_session',
                               return_value=(True, 'session ok')), \
                mock.patch.object(serve, '_colab_cli',
                                  return_value=(rc, out)) as cli:
            return serve._youtube_standby_warm(), cli

    def test_alive_with_a_js_runtime_passes(self):
        (ok, _tail), _cli = self._run(self._STATE_OK)
        self.assertTrue(ok)

    def test_recipe_upgrades_yt_dlp_to_the_default_group(self):
        # A bare yt-dlp cannot download from YouTube any more; the recipe
        # installs yt-dlp[default] (the yt-dlp-ejs companion) when the
        # companion is missing or yt-dlp itself is.
        (ok, _tail), cli = self._run(self._STATE_OK)
        self.assertTrue(ok)
        code = cli.call_args.kwargs.get('input') or ''
        self.assertIn("yt-dlp[default]", code)
        self.assertIn("yt-dlp-ejs", code)

    def test_no_js_runtime_fails_closed(self):
        # Without deno or node the exec pass can never download; the warm
        # must refuse so the caller surfaces an honest error.
        state = ('{"yt_dlp": true, "youtube_transcript_api": true, '
                 '"faster_whisper": true, "transformers": true, "torch": true, '
                 '"PIL": true, "ffmpeg": true, "deno": false, "node": false}')
        (ok, tail), _cli = self._run(state)
        self.assertFalse(ok)
        self.assertIn('no JS runtime', tail)

    def test_cli_failure_refuses(self):
        (ok, tail), _cli = self._run(self._STATE_OK, rc=1)
        self.assertFalse(ok)

    def test_unreadable_state_refuses(self):
        (ok, tail), _cli = self._run('garbage with no json')
        self.assertFalse(ok)
        self.assertIn('warm state unreadable', tail)


class LocalProxyInjection(unittest.TestCase):
    """Option 2: YOUTUBE_RESIDENTIAL_PROXY_URL rides the local routes."""

    def test_yt_dlp_gets_proxy_flag_when_set(self):
        captured = {}

        def fake_run(cmd, **kwargs):
            captured['cmd'] = cmd
            return mock.Mock(returncode=1, stderr='stop', stdout='')

        with mock.patch.object(serve, '_youtube_residential_proxy',
                               return_value='http://resi.example:8080'), \
             mock.patch.object(serve.subprocess, 'run',
                               side_effect=fake_run):
            serve._youtube_transcript('https://youtu.be/abc', timeout=5)
        self.assertEqual(captured['cmd'][1:3], ['--proxy',
                                                'http://resi.example:8080'])

    def test_no_proxy_no_flag(self):
        captured = {}

        def fake_run(cmd, **kwargs):
            captured['cmd'] = cmd
            return mock.Mock(returncode=1, stderr='stop', stdout='')

        with mock.patch.object(serve, '_youtube_residential_proxy',
                               return_value=None), \
             mock.patch.object(serve.subprocess, 'run',
                               side_effect=fake_run):
            serve._youtube_transcript('https://youtu.be/abc', timeout=5)
        self.assertNotIn('--proxy', captured['cmd'])

    @unittest.skipUnless(_HAS_YTA, 'youtube-transcript-api not installed')
    def test_captions_client_gets_proxy_config_when_set(self):
        inst = mock.Mock()
        inst.fetch.return_value = []
        with mock.patch.object(serve, '_youtube_residential_proxy',
                               return_value='http://resi.example:8080'), \
             mock.patch.object(serve, '_youtube_video_id',
                               return_value='abc'), \
             mock.patch('youtube_transcript_api.YouTubeTranscriptApi',
                        return_value=inst) as api_ctor, \
             mock.patch('youtube_transcript_api.proxies.GenericProxyConfig',
                        return_value='cfg') as cfg_ctor:
            serve._youtube_transcript_captions('https://youtu.be/abc')
        cfg_ctor.assert_called_once()
        api_ctor.assert_called_once_with(proxy_config='cfg')
        inst.fetch.assert_called_once()

    @unittest.skipUnless(_HAS_YTA, 'youtube-transcript-api not installed')
    def test_captions_no_proxy_unproxied_client(self):
        inst = mock.Mock()
        inst.fetch.return_value = []
        with mock.patch.object(serve, '_youtube_residential_proxy',
                               return_value=None), \
             mock.patch.object(serve, '_youtube_video_id',
                               return_value='abc'), \
             mock.patch('youtube_transcript_api.YouTubeTranscriptApi',
                        return_value=inst) as api_ctor:
            serve._youtube_transcript_captions('https://youtu.be/abc')
        api_ctor.assert_called_once_with()

    def test_env_reader_defaults_to_none(self):
        with mock.patch.object(serve, '_load_env', return_value={}):
            self.assertIsNone(serve._youtube_residential_proxy())


if __name__ == '__main__':
    unittest.main()
