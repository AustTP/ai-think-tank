"""usda_to_obj (world/tools/usda_to_obj.py): the Sand3D .usda -> OBJ bridge
the Blender render lane needs (Ubuntu Blender 4.0.2 has no USD support).

Hermetic: LIBRARY_DIR is rebound to a throwaway temp dir, so the real
library/ is never touched. Covers the conversion itself and, more
importantly, the path confinement -- the tool takes an agent-supplied
argument, so every escape route is pinned by a test.
"""
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import tools.usda_to_obj as u2o  # noqa: E402


# A minimal but valid USD file: one triangle mesh with a bound material.
_USDA = """#usda 1.0
(
    defaultPrim = "tri"
    metersPerUnit = 1
    upAxis = "Z"
)

def Xform "tri"
{
    def Mesh "tri" (
        prepend apiSchemas = ["MaterialBindingAPI"]
    )
    {
        float3[] extent = [(-0.5, -0.5, 0), (0.5, 0.5, 0.25)]
        int[] faceVertexCounts = [3]
        int[] faceVertexIndices = [0, 1, 2]
        point3f[] points = [(-0.5, -0.5, 0), (0.5, -0.5, 0), (0, 0.5, 0.25)]
        rel material:binding = </tri/Looks/Red>
    }
    def Scope "Looks"
    {
        def Material "Red"
        {
            token outputs:surface.connect = </tri/Looks/Red/PreviewSurface.outputs:surface>
            def Shader "PreviewSurface"
            {
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (1, 0, 0)
                token outputs:surface
            }
        }
    }
}
"""


class _Case(unittest.TestCase):
    def setUp(self):
        try:
            from pxr import Usd  # noqa: F401
        except ImportError:
            self.skipTest('usd-core not installed')
        self.tmp = tempfile.mkdtemp(prefix='usda-to-obj-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._patch = unittest.mock.patch.object(u2o, 'LIBRARY_DIR', self.tmp)
        self._patch.start()
        self.addCleanup(self._patch.stop)
        os.makedirs(os.path.join(self.tmp, 'assets'))
        with open(os.path.join(self.tmp, 'assets', 'tri.usda'), 'w') as fh:
            fh.write(_USDA)

    def _run(self, argv):
        import io
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = u2o.main(argv)
        return code, buf.getvalue()

    def test_converts_and_reports_real_dimensions(self):
        code, out = self._run(['assets/tri.usda'])
        self.assertEqual(code, 0)
        obj = os.path.join(self.tmp, 'assets', 'tri.obj')
        mtl = os.path.join(self.tmp, 'assets', 'tri.mtl')
        self.assertTrue(os.path.isfile(obj))
        self.assertTrue(os.path.isfile(mtl))
        self.assertIn('USD2OBJ meshes=1', out)
        # the triangle spans 1.0 x 1.0 x 0.25 metres
        self.assertIn('DIMS_M 1.000 1.000 0.250', out)
        with open(obj) as fh:
            body = fh.read()
        self.assertEqual(body.count('v '), 3)
        self.assertIn('f 1 2 3', body)
        with open(mtl) as fh:
            mtl_body = fh.read()
        self.assertIn('Kd 1.0000 0.0000 0.0000', mtl_body)

    def test_refuses_path_that_escapes_the_library(self):
        outside = os.path.join(os.path.dirname(self.tmp), 'outside.usda')
        with open(outside, 'w') as fh:
            fh.write(_USDA)
        self.addCleanup(os.remove, outside)
        for arg in ('../outside.usda', '../../etc/passwd', outside):
            code, out = self._run([arg])
            self.assertEqual(code, 2, arg)
            self.assertIn('refused', out)

    def test_refuses_symlink_pointing_outside(self):
        target = os.path.join(os.path.dirname(self.tmp), 'outside-link.usda')
        with open(target, 'w') as fh:
            fh.write(_USDA)
        self.addCleanup(os.remove, target)
        link = os.path.join(self.tmp, 'assets', 'link.usda')
        os.symlink(target, link)
        code, out = self._run(['assets/link.usda'])
        self.assertEqual(code, 2)
        self.assertIn('refused', out)
        self.assertFalse(os.path.exists(link[:-5] + '.obj'))

    def test_missing_file_and_bad_arity_are_clean(self):
        self.assertEqual(self._run(['assets/nope.usda'])[0], 2)
        self.assertEqual(self._run([])[0], 2)
        self.assertEqual(self._run(['a', 'b'])[0], 2)

    def test_non_usd_file_refuses_without_traceback(self):
        with open(os.path.join(self.tmp, 'assets', 'notes.md'), 'w') as fh:
            fh.write('# not usd')
        code, out = self._run(['assets/notes.md'])
        self.assertEqual(code, 1)
        self.assertIn('not a readable usda', out)
        self.assertNotIn('Traceback', out)


if __name__ == '__main__':
    unittest.main()
