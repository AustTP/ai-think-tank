"""FFmpeg render lane: gate (trusted + installed), argument validation
(protocol sources refused, every -i input resolved inside the Library,
single-line args), output confinement under library/renders/<agent>/,
timeout and size handling, and ask-tool dispatch. All subprocess behavior
is mocked -- CI has no ffmpeg guarantee."""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))


class Gate(unittest.TestCase):
    def test_untrusted_source_refuses_with_fix(self):
        import serve as ff
        with mock.patch.object(ff, 'source_is_trusted', return_value=False):
            binary, err = ff._ffmpeg_gate()
        self.assertIsNone(binary)
        self.assertIn('POST /api/trusted-codebase', err)
        self.assertIn('ffmpeg/ffmpeg', err)

    def test_uninstalled_binary_refuses_with_fix(self):
        import serve as ff
        with mock.patch.object(ff, 'source_is_trusted', return_value=True), \
             mock.patch.object(ff.shutil, 'which', return_value=None):
            binary, err = ff._ffmpeg_gate()
        self.assertIsNone(binary)
        self.assertIn('apt-get install ffmpeg', err)

    def test_trusted_and_installed_passes_binary_through(self):
        import serve as ff
        with mock.patch.object(ff, 'source_is_trusted', return_value=True), \
             mock.patch.object(ff.shutil, 'which',
                               return_value='/usr/bin/ffmpeg'):
            binary, err = ff._ffmpeg_gate()
        self.assertEqual(binary, '/usr/bin/ffmpeg')
        self.assertIsNone(err)


class Argv(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        lib = os.path.join(self._tmp.name, 'library')
        os.makedirs(os.path.join(lib, 'audio', 'june'))
        self.lib = lib
        self.infile = os.path.join(lib, 'audio', 'june', 'line.mp3')
        with open(self.infile, 'wb') as fh:
            fh.write(b'x')

    def tearDown(self):
        self._tmp.cleanup()

    def _argv(self, raw):
        import serve as ff
        with mock.patch.object(ff, 'LIBRARY_DIR', self.lib):
            return ff._validated_ffmpeg_argv(raw)

    def test_happy_path_rewrites_input_and_keeps_args(self):
        raw = ('-i library/audio/june/line.mp3 '
               '-filter_complex "[0:a]apad=pad_dur=0.4[out]" '
               '-map "[out]" -ar 44100')
        argv, err = self._argv(raw)
        self.assertIsNone(err)
        self.assertEqual(argv[:5], ['-hide_banner', '-nostdin',
                                    '-loglevel', 'error', '-y'])
        self.assertEqual(argv[5], '-i')
        self.assertEqual(argv[6], os.path.realpath(self.infile))
        self.assertIn('-filter_complex', argv)
        self.assertIn('-ar', argv)
        self.assertNotIn('-y', argv[5:])

    def test_absolute_library_input_passes_through(self):
        argv, err = self._argv(f'-i {self.infile} -c copy')
        self.assertIsNone(err)
        self.assertEqual(argv[6], os.path.realpath(self.infile))

    def test_input_outside_library_refused(self):
        argv, err = self._argv('-i /etc/passwd')
        self.assertIsNone(argv)
        self.assertIn('not a file under library/', err)

    def test_remote_scheme_refused(self):
        for bad in ('https://evil.example/x.mp3', 'rtmp://x/y'):
            argv, err = self._argv(f'-i {bad}')
            self.assertIsNone(argv)
            self.assertIn('remote or synthetic', err)

    def test_concat_protocol_refused(self):
        # The concat: PROTOCOL smuggles file paths past the single -i check;
        # the -f concat demuxer with a Library list file is the way.
        argv, err = self._argv('-i "concat:/a.mp3|/b.mp3"')
        self.assertIsNone(argv)
        self.assertIn('remote or synthetic', err)

    def test_device_capture_path_refused(self):
        argv, err = self._argv('-f v4l2 -i /dev/video0')
        self.assertIsNone(argv)
        self.assertIn('not a file under library/', err)

    def test_unbalanced_quotes_refused(self):
        argv, err = self._argv('-filter_complex "[0:a]')
        self.assertIsNone(argv)
        self.assertIn('unbalanced quotes', err)


class OutputExt(unittest.TestCase):
    def test_known_exts_pass_others_fall_back_to_mp4(self):
        import serve as ff
        self.assertEqual(ff._ffmpeg_output_ext('cut.mp3'), 'mp3')
        self.assertEqual(ff._ffmpeg_output_ext('cut.FLAC'), 'flac')
        self.assertEqual(ff._ffmpeg_output_ext('cut.exe'), 'mp4')
        self.assertEqual(ff._ffmpeg_output_ext(''), 'mp4')


class Run(unittest.TestCase):
    def _run(self, args=None, returncode=0, stderr='', size=4242):
        import serve as ff
        args = args or {}
        proc = mock.Mock(returncode=returncode, stdout='', stderr=stderr)
        captured = {}

        def fake_run(cmd, **kwargs):
            if cmd[0].endswith('ffprobe'):
                return mock.Mock(returncode=0, stdout='40.62\n', stderr='')
            captured['cmd'] = cmd
            captured['timeout'] = kwargs.get('timeout')
            captured['cwd'] = kwargs.get('cwd')
            return proc

        real_exists = os.path.exists
        exts = tuple('.' + e for e in ff._FFMPEG_OUTPUT_EXTS)

        def fake_exists(path):
            return path.endswith(exts) or real_exists(path)

        with mock.patch.object(ff, '_ffmpeg_gate',
                               return_value=('/usr/bin/ffmpeg', None)), \
             mock.patch.object(ff.subprocess, 'run', side_effect=fake_run), \
             mock.patch.object(ff.os.path, 'exists', fake_exists), \
             mock.patch.object(ff.os.path, 'getsize', return_value=size), \
             mock.patch.object(ff, 'LIBRARY_DIR', '/tmp/fake-library'):
            ok, out = ff._ffmpeg_render('ada', args)
        return ok, out, captured

    def test_happy_path_encodes_into_agent_renders_dir(self):
        ok, out, cap = self._run({'args': '-i /tmp/fake-library/library/audio/a.mp3 -c copy',
                                  'output': 's1-dialogue.mp3'})
        self.assertTrue(ok, out)
        self.assertTrue(cap['cmd'][0].endswith('ffmpeg'))
        self.assertEqual(cap['cmd'][1:5],
                         ['-hide_banner', '-nostdin', '-loglevel', 'error'])
        self.assertIn('renders' + os.sep + 'ada' + os.sep, cap['cmd'][-1])
        self.assertTrue(cap['cmd'][-1].endswith('s1-dialogue.mp3'))
        self.assertIn('renders/ada/', out['file'].replace(os.sep, '/'))
        self.assertGreaterEqual(cap['timeout'], 10.0)
        self.assertAlmostEqual(out['durationS'], 40.62)

    def test_missing_args_refused(self):
        ok, out, _ = self._run({})
        self.assertFalse(ok)
        self.assertIn('args is required', out['error'])

    def test_args_size_capped(self):
        ok, out, _ = self._run({'args': 'x' * 9000})
        self.assertFalse(ok)
        self.assertIn('args too long', out['error'])

    def test_multiline_args_refused(self):
        ok, out, _ = self._run({'args': '-i a.mp3\n-y'})
        self.assertFalse(ok)
        self.assertIn('single line', out['error'])

    def test_bad_input_refused_before_subprocess(self):
        ok, out, cap = self._run({'args': '-i /etc/passwd'})
        self.assertFalse(ok)
        self.assertIn('not a file under library/', out['error'])
        self.assertNotIn('cmd', cap)

    def test_failed_encode_returns_stderr_tail(self):
        ok, out, _ = self._run({'args': '-i /tmp/fake-library/library/audio/a.mp3'},
                               returncode=1,
                               stderr='No such filter: nope')
        self.assertFalse(ok)
        self.assertIn('encode failed', out['error'])
        self.assertIn('No such filter', out['tail'])

    def test_timeout_kills_and_names_the_cap(self):
        import subprocess as sp
        import serve as ff
        with mock.patch.object(ff, '_ffmpeg_gate',
                               return_value=('/usr/bin/ffmpeg', None)), \
             mock.patch.object(ff, 'LIBRARY_DIR', '/tmp/fake-library'), \
             mock.patch.object(ff.subprocess, 'run',
                               side_effect=sp.TimeoutExpired('ffmpeg', 5)):
            ok, out = ff._ffmpeg_render(
                'ada', {'args': '-i /tmp/fake-library/library/audio/a.mp3 -c copy'})
        self.assertFalse(ok)
        self.assertIn('exceeded', out['error'])
        self.assertIn('900', out['error'])

    def test_oversize_output_deleted_and_rejected(self):
        import serve as ff
        with mock.patch.object(ff.os, 'remove') as rm:
            ok, out, _ = self._run({'args': '-i /tmp/fake-library/library/audio/a.mp3'},
                                   size=ff._FFMPEG_MAX_OUTPUT_BYTES + 1)
        self.assertFalse(ok)
        self.assertIn('outside the', out['error'])
        rm.assert_called_once()


class ToolWrapper(unittest.TestCase):
    """The ask-loop/spike-lane wrapper must ALWAYS return text: the 2026-12-06
    live run (task-38785) encoded fine but the success return sat inside
    `if not ok:`, so the model saw 'Tool ran without output or errors' while
    the artifact landed on disk."""

    def test_success_returns_the_report_line(self):
        import serve as ff
        payload = {'file': 'renders/ada/x.mp3', 'bytes': 975560,
                   'elapsedS': 12.5, 'durationS': 40.62,
                   'note': 'read it back with local_file scope /tanklib'}
        with mock.patch.object(ff, '_ffmpeg_render',
                               return_value=(True, payload)):
            text = ff._ffmpeg_render_tool('ada', {'args': '-i x'})
        self.assertIn('Encoded library/renders/ada/x.mp3', text)
        self.assertIn('975560 bytes', text)
        self.assertIn('duration 40.62s', text)

    def test_failure_returns_the_error_json(self):
        import serve as ff
        with mock.patch.object(ff, '_ffmpeg_render',
                               return_value=(False, {'error': 'encode failed',
                                                     'rc': 1, 'tail': 'boom'})):
            text = ff._ffmpeg_render_tool('ada', {'args': '-i x'})
        self.assertIn('ffmpeg_render failed', text)
        self.assertIn('encode failed', text)
        self.assertIn('boom', text)


class Dispatch(unittest.TestCase):
    def test_tool_advertised_and_dispatched(self):
        import serve as ff
        self.assertIn('_FFMPEG_TOOL', dir(ff))
        self.assertEqual(ff._FFMPEG_TOOL['function']['name'], 'ffmpeg_render')
        source = open(os.path.join(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))),
            'server', 'serve_parts', '250_ask_core.py'),
            encoding='utf-8').read()
        self.assertIn("_FFMPEG_TOOL]", source)
        self.assertIn("name == 'ffmpeg_render'", source)


if __name__ == '__main__':
    unittest.main()
