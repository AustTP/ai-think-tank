"""usda_to_obj: flatten a Sand3D .usda (metres, Z up) into a Wavefront OBJ
with an MTL carrying each mesh's bound material colour.

Why this exists: the Ubuntu Blender 4.0.2 on this host is built without USD
support, so the render lane (475_blender_render) cannot open the dataset's
.usda files directly. Blender does import OBJ. This bridge runs in the tank
venv (usd-core) and hands Blender something it can read.

Registered in cli_tools.json as `usda_to_obj`. Paths are CONFINED here, not
trusted from the caller: the input must live under LIBRARY_DIR and the output
is always written beside it, so an agent-supplied argument can never read or
write outside the Library.
"""
from __future__ import annotations

import os
import sys

LIBRARY_DIR = os.environ.get(
    'THINK_TANK_LIBRARY_DIR',
    os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))), 'library'))


def _confine(library_dir, path):
    """Resolve `path` and refuse anything that escapes the Library."""
    full = os.path.realpath(os.path.join(library_dir, path))
    root = os.path.realpath(library_dir)
    if full != root and not full.startswith(root + os.sep):
        raise ValueError('path escapes the Library: %s' % path)
    return full


def _material_color(mat_prim, UsdShade):
    mat = UsdShade.Material(mat_prim)
    for child in mat.GetPrim().GetChildren():
        if not child.IsA(UsdShade.Shader):
            continue
        shader = UsdShade.Shader(child)
        for name in ('diffuseColor', 'base_color', 'color'):
            inp = shader.GetInput(name)
            if inp is None:
                continue
            val = inp.Get()
            if val is None:
                continue
            comps = [float(val[i]) for i in range(3)]
            return '#%02x%02x%02x' % tuple(
                int(round(max(0.0, min(1.0, c)) * 255)) for c in comps)
    return '#9a9a9a'


def usda_to_obj(usda_path, obj_path):
    from pxr import Gf, Usd, UsdGeom, UsdShade

    stage = Usd.Stage.Open(usda_path)
    mtl_path = (obj_path[:-4] if obj_path.lower().endswith('.obj')
                else obj_path) + '.mtl'
    materials = {}
    vert_lines, face_lines, group_lines = [], [], []
    vertex_offset = 0
    mesh_count = 0
    dims = None
    for prim in stage.Traverse():
        if not prim.IsA(UsdGeom.Mesh):
            continue
        mesh = UsdGeom.Mesh(prim)
        points = mesh.GetPointsAttr().Get() or []
        counts = mesh.GetFaceVertexCountsAttr().Get() or []
        indices = mesh.GetFaceVertexIndicesAttr().Get() or []
        if not points or not counts or not indices:
            continue
        xf = UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(
            Usd.TimeCode.Default())
        m = Gf.Matrix4d(xf)
        mat_name, mat_color = 'default', '#9a9a9a'
        mat = UsdShade.MaterialBindingAPI(prim).GetDirectBinding().GetMaterial()
        if mat and mat.GetPrim().IsValid():
            mat_name = mat.GetPrim().GetName()
            mat_color = _material_color(mat.GetPrim(), UsdShade)
        materials[mat_name] = mat_color
        mesh_count += 1
        group_lines.append('g %s' % prim.GetName())
        group_lines.append('usemtl %s' % mat_name)
        lo = [float('inf')] * 3
        hi = [float('-inf')] * 3
        for p in points:
            w = m.Transform(Gf.Vec3d(float(p[0]), float(p[1]), float(p[2])))
            vert_lines.append('v %.6f %.6f %.6f' % (w[0], w[1], w[2]))
            for i in range(3):
                lo[i] = min(lo[i], w[i])
                hi[i] = max(hi[i], w[i])
        if dims is None:
            dims = [lo[i] for i in range(3)] + [hi[i] for i in range(3)]
        else:
            for i in range(3):
                dims[i] = min(dims[i], lo[i])
                dims[3 + i] = max(dims[3 + i], hi[i])
        k = 0
        for c in counts:
            idx = indices[k:k + c]
            k += c
            if len(idx) < 3:
                continue
            face_lines.append(
                'f ' + ' '.join(str(vertex_offset + i + 1) for i in idx))
        vertex_offset += len(points)
    if mesh_count == 0:
        return 0, None
    with open(mtl_path, 'w', encoding='utf-8') as fh:
        for name, color in materials.items():
            r = int(color[1:3], 16) / 255.0
            g = int(color[3:5], 16) / 255.0
            b = int(color[5:7], 16) / 255.0
            fh.write('newmtl %s\nKd %.4f %.4f %.4f\n\n' % (name, r, g, b))
    with open(obj_path, 'w', encoding='utf-8') as fh:
        fh.write('mtllib %s\n' % os.path.basename(mtl_path))
        fh.write('\n'.join(vert_lines) + '\n')
        fh.write('\n'.join(group_lines) + '\n')
        fh.write('\n'.join(face_lines) + '\n')
    size = [dims[3 + i] - dims[i] for i in range(3)]
    return mesh_count, size


def main(argv):
    if len(argv) != 1:
        print('usage: usda_to_obj.py <library-relative in.usda>')
        return 2
    try:
        src = _confine(LIBRARY_DIR, argv[0])
    except ValueError as exc:
        print('refused: %s' % exc)
        return 2
    if not os.path.isfile(src):
        print('no such file: %s' % argv[0])
        return 2
    stem = src[:-5] if src.lower().endswith('.usda') else src
    try:
        n, size = usda_to_obj(src, stem + '.obj')
    except Exception as exc:  # unreadable / not a USD file: refuse cleanly
        print('not a readable usda: %s (%s)' % (argv[0], type(exc).__name__))
        return 1
    if not n:
        print('no meshes in %s' % argv[0])
        return 1
    print('USD2OBJ meshes=%d out=%s' % (n, os.path.basename(stem) + '.obj'))
    if size:
        print('DIMS_M %.3f %.3f %.3f' % tuple(size))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
