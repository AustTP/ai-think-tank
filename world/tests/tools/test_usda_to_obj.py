"""usda_to_obj (world/tools/usda_to_obj.py): the Sand3D .usda -> OBJ bridge
the Blender render lane needs (Ubuntu Blender 4.0.2 has no USD support).

Hermetic: LIBRARY_DIR is rebound to a throwaway temp dir, so the real
library/ is never touched. Covers the conversion itself and, more
importantly, the path confinement -- the tool takes an agent-supplied
argument, so every escape route is pinned by a test.

A second class injects a fake pxr module tree. usd-core is optional and is
not installed in CI, so without the fake every conversion line is skipped
and the coverage gate fails; the fake exercises the same logic with plain
Python objects. The real-pxr class above stays as the integration check.
"""
import os
import shutil
import sys
import tempfile
import types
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


class _MeshWrapper:
    def __init__(self, prim):
        self.prim = prim

    def __getattr__(self, name):
        return getattr(self.prim, name)


_MESH = _MeshWrapper


class _Attr:
    def __init__(self, value):
        self.value = value

    def Get(self):
        return self.value


class _Input:
    def __init__(self, value):
        self.value = value

    def Get(self):
        return self.value


class _Prim:
    def __init__(self, name, kind=None, children=(), points=(), counts=(),
                 indices=(), material=None, inputs=None, offset=(0, 0, 0)):
        self.name = name
        self.kind = kind
        self.children = list(children)
        self.points = list(points)
        self.counts = list(counts)
        self.indices = list(indices)
        self.material = material
        self.inputs = inputs or {}
        self.offset = offset

    def IsA(self, cls):
        return cls is self.kind

    def GetChildren(self):
        return self.children

    def GetName(self):
        return self.name

    def IsValid(self):
        return True

    def GetPointsAttr(self):
        return _Attr(self.points)

    def GetFaceVertexCountsAttr(self):
        return _Attr(self.counts)

    def GetFaceVertexIndicesAttr(self):
        return _Attr(self.indices)


class _Vec3(list):
    def __init__(self, *values):
        super().__init__(values)


class _Matrix:
    def __init__(self, offset):
        self.offset = offset.offset if isinstance(offset, _Matrix) else offset

    def Transform(self, point):
        return _Vec3(*[point[i] + self.offset[i] for i in range(3)])


class _ShaderWrapper:
    def __init__(self, prim):
        self.prim = prim

    def GetInput(self, name):
        return self.prim.inputs.get(name)


_SHADER = _ShaderWrapper


class _Stage:
    def __init__(self, prims):
        self.prims = prims

    def Traverse(self):
        return iter(self.prims)


def _fake_pxr(prims):
    gf = types.ModuleType('pxr.Gf')
    gf.Matrix4d = _Matrix
    gf.Vec3d = _Vec3
    usd = types.ModuleType('pxr.Usd')
    def _open(path):
        if not str(path).lower().endswith('.usda'):
            raise ValueError('unsupported file format')
        return _Stage(prims)

    usd.Stage = type('Stage', (), {'Open': staticmethod(_open)})
    usd.TimeCode = type('TimeCode', (), {'Default': staticmethod(lambda: object())})
    geom = types.ModuleType('pxr.UsdGeom')
    geom.Mesh = _MESH
    geom.Xformable = lambda prim: types.SimpleNamespace(
        ComputeLocalToWorldTransform=lambda tc: _Matrix(prim.offset))
    shade = types.ModuleType('pxr.UsdShade')
    shade.Shader = _SHADER
    shade.Material = lambda prim: types.SimpleNamespace(GetPrim=lambda: prim)
    shade.MaterialBindingAPI = lambda prim: types.SimpleNamespace(
        GetDirectBinding=lambda: types.SimpleNamespace(
            GetMaterial=lambda: (types.SimpleNamespace(GetPrim=lambda: prim.material)
                                 if prim.material is not None else None)))
    pxr = types.ModuleType('pxr')
    pxr.Gf, pxr.Usd, pxr.UsdGeom, pxr.UsdShade = gf, usd, geom, shade
    return {'pxr': pxr,
            'pxr.Gf': gf, 'pxr.Usd': usd,
            'pxr.UsdGeom': geom, 'pxr.UsdShade': shade}


class FakePxrConversion(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='usda-to-obj-fake-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._dir_patch = unittest.mock.patch.object(u2o, 'LIBRARY_DIR', self.tmp)
        self._dir_patch.start()
        self.addCleanup(self._dir_patch.stop)
        os.makedirs(os.path.join(self.tmp, 'assets'))
        self.pxr_patch = None

    def install(self, prims):
        self.pxr_patch = unittest.mock.patch.dict(sys.modules, _fake_pxr(prims))
        self.pxr_patch.start()
        self.addCleanup(self.pxr_patch.stop)

    def write_usda(self, name='scene.usda'):
        path = os.path.join(self.tmp, 'assets', name)
        with open(path, 'w') as fh:
            fh.write(_USDA)
        return path

    def _run(self, argv):
        import io
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = u2o.main(argv)
        return code, buf.getvalue()

    def test_two_meshes_with_and_without_bound_material(self):
        red = _Prim('Red', children=[
            _Prim('not-a-shader'),
            _Prim('surface', _SHADER, inputs={
                'diffuseColor': None,
                'base_color': None,
                'color': _Input((0.2, 0.4, 0.6)),
            }),
        ])
        first = _Prim('desk', _MESH,
                      points=[(0, 0, 0), (1, 0, 0), (0, 1, 0)],
                      counts=[3, 2], indices=[0, 1, 2, 0, 1],
                      material=red)
        second = _Prim('empty-mesh', _MESH, points=[], counts=[3],
                       indices=[0, 1, 2])
        third = _Prim('chair', _MESH,
                      points=[(0, 0, 0), (2, 0, 0), (0, 3, 4)],
                      counts=[3], indices=[0, 1, 2], offset=(10, 0, 0))
        self.install([_Prim('scope'), first, second, third])
        obj_path = os.path.join(self.tmp, 'assets', 'scene.obj')
        n, size = u2o.usda_to_obj(self.write_usda(), obj_path)
        self.assertEqual(n, 2)
        self.assertEqual(size, [12.0, 3.0, 4.0])
        with open(obj_path) as fh:
            obj = fh.read()
        self.assertIn('g desk', obj)
        self.assertIn('usemtl Red', obj)
        self.assertIn('g chair', obj)
        self.assertIn('usemtl default', obj)
        self.assertEqual(obj.count('f '), 2)
        with open(os.path.join(self.tmp, 'assets', 'scene.mtl')) as fh:
            mtl = fh.read()
        self.assertIn('newmtl Red', mtl)
        self.assertIn('Kd 0.2000 0.4000 0.6000', mtl)
        self.assertIn('newmtl default', mtl)
        self.assertIn('Kd 0.6039 0.6039 0.6039', mtl)

    def test_no_meshes_returns_zero_and_writes_nothing(self):
        self.install([_Prim('scope')])
        obj_path = os.path.join(self.tmp, 'assets', 'scene.obj')
        self.assertEqual(u2o.usda_to_obj(self.write_usda(), obj_path), (0, None))
        self.assertFalse(os.path.exists(obj_path))

    def test_main_success_and_no_meshes(self):
        red = _Prim('Red', children=[
            _Prim('surface', _SHADER,
                  inputs={'diffuseColor': _Input((1, 0, 0))}),
        ])
        prim = _Prim('desk', _MESH,
                     points=[(0, 0, 0), (1, 0, 0), (0, 1, 0.25)],
                     counts=[3], indices=[0, 1, 2], material=red)
        self.install([prim])
        self.write_usda()
        code, out = self._run(['assets/scene.usda'])
        self.assertEqual(code, 0)
        self.assertIn('USD2OBJ meshes=1 out=scene.obj', out)
        self.assertIn('DIMS_M 1.000 1.000 0.250', out)

    def test_main_refusals_are_covered_without_optional_dependency(self):
        self.install([])
        self.assertEqual(self._run([])[0], 2)
        self.assertEqual(self._run(['a', 'b'])[0], 2)
        code, out = self._run(['../outside.usda'])
        self.assertEqual(code, 2)
        self.assertIn('refused', out)
        self.assertEqual(self._run(['assets/nope.usda'])[0], 2)
        self.write_usda()
        code, out = self._run(['assets/scene.usda'])
        self.assertEqual(code, 1)
        self.assertIn('no meshes', out)

    def test_main_refuses_non_usd_file(self):
        self.install([])
        with open(os.path.join(self.tmp, 'assets', 'notes.md'), 'w') as fh:
            fh.write('# not usd')
        code, out = self._run(['assets/notes.md'])
        self.assertEqual(code, 1)
        self.assertIn('not a readable usda', out)


if __name__ == '__main__':
    unittest.main()
