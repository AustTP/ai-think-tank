"""Blender render lane: gate (trusted + installed), wrapper guardrails
(forced AFTER the agent's scene code), output confinement under
library/renders/<agent>/, timeout handling, and ask-tool dispatch. All
subprocess behavior is mocked -- CI has no blender binary."""

import os
import shutil
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))


def _parts_path(name):
    return os.path.join(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))),
        'server', 'serve_parts', name)


class Gate(unittest.TestCase):
    def test_untrusted_source_refuses_with_fix(self):
        import serve as bl
        with mock.patch.object(bl, 'source_is_trusted', return_value=False):
            binary, err = bl._blender_gate()
        self.assertIsNone(binary)
        self.assertIn('POST /api/trusted-codebase', err)
        self.assertIn('blender/blender', err)

    def test_uninstalled_binary_refuses_with_fix(self):
        import serve as bl
        with mock.patch.object(bl, 'source_is_trusted', return_value=True), \
             mock.patch.object(bl.shutil, 'which', return_value=None):
            binary, err = bl._blender_gate()
        self.assertIsNone(binary)
        self.assertIn('apt-get install blender', err)

    def test_trusted_and_installed_passes_binary_through(self):
        import serve as bl
        with mock.patch.object(bl, 'source_is_trusted', return_value=True), \
             mock.patch.object(bl.shutil, 'which', return_value='/usr/bin/blender'):
            binary, err = bl._blender_gate()
        self.assertEqual(binary, '/usr/bin/blender')
        self.assertIsNone(err)


class OutputName(unittest.TestCase):
    def test_strips_traversal_and_paths(self):
        import serve as bl
        # basename first: the traversal collapses to the last component
        self.assertEqual(bl._safe_render_name('../../etc/passwd'), 'passwd')
        self.assertEqual(bl._safe_render_name('my scene!!'), 'my-scene')

    def test_empty_falls_back_and_caps_length(self):
        import serve as bl
        self.assertEqual(bl._safe_render_name(''), 'render')
        self.assertEqual(len(bl._safe_render_name('x' * 500)), 64)


class Wrapper(unittest.TestCase):
    def test_guardrails_forced_after_user_code(self):
        import serve as bl
        got = bl._build_wrapper('bpy.ops.mesh.primitive_monkey_add()',
                                '/out/render.png', 64, 640, 640)
        user_at = got.index('primitive_monkey_add')
        for marker in ("engine = 'CYCLES'", "device = 'CPU'",
                       'use_denoising = False', "'/out/render.png'",
                       'write_still=True'):
            self.assertIn(marker, got)
            self.assertGreater(got.index(marker), user_at,
                               f'{marker} must be forced after user code')
        self.assertIn('BLENDER_TANK_RENDER_DONE', got)

    def test_samples_and_res_clamped(self):
        import serve as bl
        got = bl._build_wrapper('pass', '/out.png', 256, 1920, 1920)
        self.assertIn('min(int(scene.cycles.samples or 1), 256)', got)
        self.assertIn('min(int(scene.render.resolution_x or 1920), 1920)',
                      got)
        self.assertIn('min(int(scene.render.resolution_y or 1920), 1920)',
                      got)


class RenderRun(unittest.TestCase):
    def _run(self, args=None, returncode=0, stdout='BLENDER_TANK_RENDER_DONE',
             stderr=''):
        import serve as bl
        args = args or {}

        proc = mock.Mock(returncode=returncode, stdout=stdout, stderr=stderr)
        captured = {}

        def fake_run(cmd, **kwargs):
            captured['cmd'] = cmd
            captured['timeout'] = kwargs.get('timeout')
            with open(cmd[3], encoding='utf-8') as fh:
                captured['wrapper'] = fh.read()
            return proc

        real_exists = os.path.exists

        def fake_exists(path):
            return path.endswith('.png') or real_exists(path)

        with mock.patch.object(bl, '_blender_gate',
                               return_value=('/usr/bin/blender', None)), \
             mock.patch.object(bl.subprocess, 'run', side_effect=fake_run), \
             mock.patch.object(bl.os.path, 'exists', fake_exists), \
             mock.patch.object(bl.os.path, 'getsize', return_value=4242), \
             mock.patch.object(bl, 'LIBRARY_DIR', '/tmp/fake-library'):
            ok, out = bl._blender_render('ada', args)
        return ok, out, captured

    def test_happy_path_renders_into_agent_renders_dir(self):
        ok, out, captured = self._run({'script': 'pass', 'output': 'suzanne'})
        self.assertTrue(ok, out)
        self.assertTrue(captured['cmd'][0].endswith('blender'))
        self.assertEqual(captured['cmd'][1:3], ['-b', '--python'])
        self.assertIn(f"library{os.sep}renders{os.sep}ada{os.sep}",
                      captured['wrapper'].replace('/', os.sep))
        self.assertIn("renders/ada/", out['file'].replace(os.sep, '/'))

    def test_success_returns_agent_prints(self):
        stdout = ('Blender 4.0.2\n'
                  'Read prefs: /x\n'
                  'BBOX_DIMS [0.84, 0.86, 1.643]\n'
                  '\n'
                  'KEYPOSE_OK\n'
                  "Saved: '/out/x.png'\n"
                  'Time: 00:01.20\n'
                  'Fra:1 Mem:9.6M\n'
                  'BLENDER_TANK_RENDER_DONE\n')
        ok, out, _ = self._run({'script': 'pass'}, stdout=stdout)
        self.assertTrue(ok, out)
        self.assertEqual(out['prints'],
                         ['BBOX_DIMS [0.84, 0.86, 1.643]', 'KEYPOSE_OK'])

    def test_agent_prints_capped_and_marker_dropped(self):
        import serve as bl
        big = '\n'.join('L%d' % i for i in range(60)) \
            + '\nBLENDER_TANK_RENDER_DONE'
        got = bl._agent_prints(big)
        self.assertEqual(len(got), 30)
        self.assertTrue(all(g.startswith('L') for g in got))

    def test_tool_text_carries_prints(self):
        import serve as bl
        with mock.patch.object(bl, '_blender_render', return_value=(True, {
                'file': 'renders/ada/x.png', 'bytes': 1, 'elapsedS': 1.0,
                'samples': 4, 'res': [320, 180], 'note': 'n',
                'prints': ['HAND_L_AFTER x[-0.26,-0.19]', 'KEYPOSE_OK']})):
            text = bl._blender_render_tool('ada', {'script': 'pass'})
        self.assertIn('Printed output:', text)
        self.assertIn('HAND_L_AFTER', text)
        self.assertIn('KEYPOSE_OK', text)

    def test_missing_script_refused(self):
        ok, out, _ = self._run({})
        self.assertFalse(ok)
        self.assertIn('script is required', out['error'])

    def test_script_size_capped(self):
        ok, out, _ = self._run({'script': 'x' * 9000})
        self.assertFalse(ok)
        self.assertIn('too long', out['error'])

    def test_numeric_args_clamped(self):
        ok, out, captured = self._run({'script': 'pass', 'samples': 99999,
                                       'resX': 99999, 'resY': 0,
                                       'timeoutS': 10 ** 9})
        self.assertTrue(ok, out)
        self.assertEqual(out['samples'], 256)
        self.assertEqual(out['res'][0], 1920)
        # resY=0 is falsy, so the default kicks in (documented semantics)
        self.assertEqual(out['res'][1], 640)
        self.assertLessEqual(captured['timeout'], 900.0)

    def test_malformed_numeric_refused(self):
        ok, out, _ = self._run({'script': 'pass', 'samples': 'lots'})
        self.assertFalse(ok)
        self.assertIn('malformed', out['error'])

    def test_timeout_kills_and_reports(self):
        import serve as bl
        with mock.patch.object(bl, '_blender_gate',
                               return_value=('/usr/bin/blender', None)), \
             mock.patch.object(bl.subprocess, 'run',
                               side_effect=bl.subprocess.
                               TimeoutExpired(cmd='blender', timeout=300)), \
             mock.patch.object(bl, 'LIBRARY_DIR', '/tmp/fake-library'):
            ok, out = bl._blender_render('ada', {'script': 'pass'})
        self.assertFalse(ok)
        self.assertIn('exceeded 300s', out['error'])

    def test_failure_carries_stderr_tail(self):
        ok, out, _ = self._run(args={'script': 'pass'}, returncode=1,
                               stdout='', stderr='boom\nbang')
        self.assertFalse(ok)
        self.assertEqual(out['rc'], 1)
        self.assertIn('boom', out['tail'])

    def test_log_action_called_with_outcome(self):
        import serve as bl
        real_exists = os.path.exists

        def fake_exists(path):
            return path.endswith('.png') or real_exists(path)

        with mock.patch.object(bl, '_blender_gate',
                               return_value=('/usr/bin/blender', None)), \
             mock.patch.object(bl.subprocess, 'run',
                               return_value=mock.Mock(returncode=0,
                                                      stdout='BLENDER_TANK'
                                                             '_RENDER_DONE',
                                                      stderr='')), \
             mock.patch.object(bl.os.path, 'exists', fake_exists), \
             mock.patch.object(bl.os.path, 'getsize', return_value=4242), \
             mock.patch.object(bl, 'LIBRARY_DIR', '/tmp/fake-library'), \
             mock.patch.object(bl, 'log_action') as la:
            ok, _ = bl._blender_render('ada', {'script': 'pass'})
        self.assertTrue(ok)
        self.assertEqual(la.call_args[0][1], 'blender_render')


class AnimationMode(unittest.TestCase):
    """The viseme-lane video mode (2026-12-05, live hit task-38758): the
    still wrapper cannot emit animation, so animation=true switches the
    TANK wrapper to one FFMPEG H264 MP4 over [frameStart..frameEnd]. Agent
    code still never calls bpy.ops.render.render."""

    def test_animation_wrapper_replaces_still_render(self):
        import serve as bl
        got = bl._build_wrapper('FEATURE_CODE', '/out/shot.png', 64, 800, 600,
                                animation=(1, 172, 24))
        self.assertIn('FEATURE_CODE', got)
        self.assertIn('bpy.ops.render.render(animation=True)', got)
        self.assertNotIn('write_still', got)
        self.assertIn("file_format = 'FFMPEG'", got)
        self.assertIn("ffmpeg.format = 'MPEG4'", got)
        self.assertIn("ffmpeg.codec = 'H264'", got)
        self.assertIn("scene.frame_start = 1", got)
        self.assertIn("scene.frame_end = 172", got)
        self.assertIn("scene.render.fps = min(max(1, int(24)), 30)", got)
        self.assertIn("'/out/shot.mp4'", got, 'extension flips to .mp4')
        # open_mainfile inside agent code invalidates the wrapper's original
        # scene handle (live render failure), so the guardrails re-ref it.
        self.assertEqual(got.count('scene = bpy.context.scene'), 2)

    def test_animation_wrapper_still_forces_cyclic_cpu_caps(self):
        import serve as bl
        got = bl._build_wrapper('pass', '/out/shot.png', 64, 800, 600,
                                animation=(1, 2, 60))
        for marker in ("engine = 'CYCLES'", "device = 'CPU'",
                       'use_denoising = False', 'render(animation=True)'):
            user_at = got.index('pass')
            self.assertGreater(got.index(marker), user_at,
                               f'{marker} must be forced after user code')
        # fps cap: a 60 fps request clamps to 30
        self.assertIn('min(max(1, int(60)), 30)', got)

    def test_still_wrapper_has_no_animation(self):
        import serve as bl
        got = bl._build_wrapper('pass', '/out/shot.png', 64, 800, 600)
        self.assertIn('write_still=True', got)
        self.assertNotIn('animation=True', got)
        self.assertNotIn('FFMPEG', got)

    def test_still_wrapper_rerefs_scene_after_user_code(self):
        import serve as bl
        got = bl._build_wrapper('bpy.ops.wm.open_mainfile(filepath="/x.blend")',
                                '/out/shot.png', 64, 800, 600)
        # open_mainfile inside agent code invalidates the wrapper's original
        # scene handle (stella live hit 2026-12-06, TURN-keypose), so the
        # still guardrails must re-ref it before forcing engine settings.
        self.assertEqual(got.count('scene = bpy.context.scene'), 2)
        user_at = got.index('bpy.ops.wm.open_mainfile')
        reref_at = got.rindex('scene = bpy.context.scene')
        engine_at = got.index("scene.render.engine = 'CYCLES'")
        self.assertGreater(reref_at, user_at)
        self.assertLess(reref_at, engine_at)

    def test_animation_frame_range_validated(self):
        import serve as bl
        gate = {'script': 'pass', 'animation': True}
        with mock.patch.object(bl, '_blender_gate',
                               return_value=('/usr/bin/blender', None)):
            ok, out = bl._blender_render('ada', dict(gate, frameStart=5,
                                                     frameEnd=4))
            self.assertFalse(ok)
            self.assertIn('must be positive', out['error'])

            ok, out = bl._blender_render(
                'ada', dict(gate, frameStart=1, frameEnd=500))
            self.assertFalse(ok)
            self.assertIn('at most 480', out['error'])

            ok, out = bl._blender_render('ada', dict(gate, frameEnd='nine'))
            self.assertFalse(ok)
            self.assertIn('malformed animation arg', out['error'])

    def test_animation_defaults_and_bounds(self):
        import serve as bl
        proc = mock.Mock(returncode=0, stdout='BLENDER_TANK_RENDER_DONE',
                         stderr='')
        captured = {}
        real_exists = os.path.exists

        def fake_run(cmd, **kwargs):
            with open(cmd[3], encoding='utf-8') as fh:
                captured['wrapper'] = fh.read()
            return proc

        def fake_exists(path):
            return path.endswith('.mp4') or real_exists(path)

        with mock.patch.object(bl, '_blender_gate',
                               return_value=('/usr/bin/blender', None)), \
             mock.patch.object(bl.subprocess, 'run',
                               side_effect=fake_run), \
             mock.patch.object(bl.os.path, 'exists', fake_exists), \
             mock.patch.object(bl.os.path, 'getsize', return_value=4242), \
             mock.patch.object(bl, 'LIBRARY_DIR', '/tmp/fake-library'):
            ok, out = bl._blender_render('ada', {'script': 'pass',
                                                 'output': 's1n01',
                                                 'animation': True})
        self.assertTrue(ok, out)
        # animation=true with no frame args defaults to a single frame at 24
        self.assertTrue(out['file'].endswith('.mp4'))
        self.assertIn("scene.frame_start = 1", captured['wrapper'])
        self.assertIn("scene.frame_end = 1", captured['wrapper'])
        self.assertIn("scene.render.fps = min(max(1, int(24)), 30)",
                      captured['wrapper'])

    def test_animation_happy_path_writes_mp4(self):
        import serve as bl
        proc = mock.Mock(returncode=0, stdout='BLENDER_TANK_RENDER_DONE',
                         stderr='')
        captured = {}
        real_exists = os.path.exists

        def fake_run(cmd, **kwargs):
            with open(cmd[3], encoding='utf-8') as fh:
                captured['wrapper'] = fh.read()
            return proc

        def fake_exists(path):
            return path.endswith('.mp4') or real_exists(path)

        with mock.patch.object(bl, '_blender_gate',
                               return_value=('/usr/bin/blender', None)), \
             mock.patch.object(bl.subprocess, 'run',
                               side_effect=fake_run), \
             mock.patch.object(bl.os.path, 'exists', fake_exists), \
             mock.patch.object(bl.os.path, 'getsize', return_value=4242), \
             mock.patch.object(bl, 'LIBRARY_DIR', '/tmp/fake-library'):
            ok, out = bl._blender_render(
                'ada', {'script': 'pass', 'output': 's1n01',
                        'animation': True,
                        'frameStart': 1, 'frameEnd': 172, 'fps': 24})
        self.assertTrue(ok, out)
        self.assertTrue(out['file'].endswith('.mp4'))
        self.assertIn("render(animation=True)", captured['wrapper'])
        self.assertIn("'/tmp/fake-library/renders/ada/", captured['wrapper'])
        self.assertIn('.mp4\'', captured['wrapper'])
        self.assertIn("file_format = 'FFMPEG'", captured['wrapper'])


class OutputHardening(unittest.TestCase):
    """2026-12-19, Baku evaluation: outputs must be new, and the resolved
    write target must be the one place the lane is allowed to write -- a
    scene script runs at full VM rights before the guardrails and can plant
    symlinks the lane would otherwise write through."""

    def test_refuses_existing_output(self):
        import serve as bl
        with mock.patch.object(bl, '_blender_gate',
                               return_value=('/usr/bin/blender', None)), \
             mock.patch.object(bl.os.path, 'lexists', return_value=True), \
             mock.patch.object(bl, 'LIBRARY_DIR', '/tmp/fake-library'):
            ok, out = bl._blender_render('ada', {'script': 'pass'})
        self.assertFalse(ok)
        self.assertIn('already exists', out['error'])
        self.assertIn('new output name', out['error'])

    def test_refuses_symlinked_agent_dir(self):
        import serve as bl
        import tempfile
        root = tempfile.mkdtemp(prefix='blender-guard-')
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        os.makedirs(os.path.join(root, 'renders'))
        elsewhere = os.path.join(root, 'elsewhere')
        os.makedirs(elsewhere)
        os.symlink(elsewhere, os.path.join(root, 'renders', 'ada'))
        with mock.patch.object(bl, '_blender_gate',
                               return_value=('/usr/bin/blender', None)), \
             mock.patch.object(bl, 'LIBRARY_DIR', root):
            ok, out = bl._blender_render('ada', {'script': 'pass'})
        self.assertFalse(ok, out)
        self.assertIn('not a real directory', out['error'])

    def test_agent_id_is_sanitized_into_the_path(self):
        import serve as bl
        seen = {}

        def fake_run(cmd, **kwargs):
            seen['wrapper'] = open(cmd[3], encoding='utf-8').read()
            return mock.Mock(returncode=0, stdout='BLENDER_TANK_RENDER_DONE',
                             stderr='')

        real_exists = os.path.exists

        def fake_exists(path):
            return path.endswith('.png') or real_exists(path)

        with mock.patch.object(bl, '_blender_gate',
                               return_value=('/usr/bin/blender', None)), \
             mock.patch.object(bl.subprocess, 'run', side_effect=fake_run), \
             mock.patch.object(bl.os.path, 'exists', fake_exists), \
             mock.patch.object(bl.os.path, 'getsize', return_value=1), \
             mock.patch.object(bl, 'LIBRARY_DIR', '/tmp/fake-library'):
            ok, out = bl._blender_render('../../etc', {'script': 'pass'})
        self.assertTrue(ok, out)
        # basename() already collapses traversal to a single segment: the
        # write target stays inside library/renders/etc/, never /etc.
        self.assertIn('renders' + os.sep + 'etc' + os.sep,
                      seen['wrapper'].replace('/', os.sep))
        self.assertTrue(
            out['file'].replace(os.sep, '/').startswith('renders/etc/'))

    def test_save_blend_lands_after_render_in_wrapper_and_payload(self):
        ok, out, captured = RenderRun._run(
            self, {'script': 'pass', 'output': 'suzanne', 'saveBlend': True})
        self.assertTrue(ok, out)
        wrapper = captured['wrapper']
        render_at = wrapper.index('bpy.ops.render.render(write_still=True)')
        save_at = wrapper.index('bpy.ops.wm.save_as_mainfile(filepath=')
        done_at = wrapper.index("print('BLENDER_TANK_RENDER_DONE')")
        self.assertLess(render_at, save_at)
        self.assertLess(save_at, done_at)
        self.assertTrue(out['blendFile'].endswith('.blend'))
        self.assertIn('renders/ada/', out['blendFile'].replace(os.sep, '/'))
        self.assertNotEqual(out['blendFile'], out['file'])


class Wiring(unittest.TestCase):
    def test_dispatch_and_tools_list(self):
        src250 = open(_parts_path('250_ask_core.py'), encoding='utf-8').read()
        self.assertIn("name == 'blender_render'", src250)
        self.assertIn('_blender_render_tool(pick, args)', src250)
        self.assertIn('_BLENDER_TOOL', src250)

    def test_endpoint_is_operator_gated(self):
        src = open(_parts_path('475_blender_render.py'),
                   encoding='utf-8').read()
        self.assertIn("'/api/blender/render'", src)
        self.assertIn('_require_player_or_admin(request)', src)
        self.assertIn("_BLENDER_TRUSTED_REPO = 'blender/blender'", src)
        self.assertIn('use_denoising = False', src,
                      'Ubuntu build has no OIDN; default must be off')


if __name__ == '__main__':
    unittest.main()
