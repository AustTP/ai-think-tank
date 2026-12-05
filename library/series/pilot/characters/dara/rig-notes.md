# Dara rig 2: A-X shape keys, GLB export, QA still

Date: 2026-12-05. Task: PILOT Dara rig 2. Source mesh: series/pilot/characters/dara/dara-okafor.obj (160 verts / 120 faces, verified by assert in the Blender script).

## Shape-key contract
Shape names follow the lip-sync lane contract (skills/series-lip-sync-lane.md, Rhubarb A-X mouth shapes): A closed lips, B slightly open (teeth together), C open (teeth together), D open (teeth apart / jaw drop), E slightly open rounded, F open rounded, G wide ("father"), H wide open, X idle/relaxed. Basis (index 0) + 9 keys, names exactly Basis, A, B, C, D, E, F, G, H, X.

## Control-vertex rules (positions only, no eyeballing)
All rules are computed from mesh coordinate extremes. Mouth line z = zmin + 0.32*(zmax - zmin) (low third of head height). Mouth center x = mean x of mouth-region verts (verts with |z - mouth_z| < 2R and y > ymin + 0.6*(ymin..ymax span), i.e. front-facing band). R = 0.10*(zmax - zmin). Weight falloff w = max(0, 1 - dist_from_mouth_center / (3R)), radial in the XZ plane.

- A (closed): all verts with w > 0 collapse toward the mouth line: z -> mouth_z + (z - mouth_z)*(1 - w).
- B: verts below mouth line (z < mouth_z), w > 0: z -= w * R * 0.25.
- C: same set, z -= w * R * 0.45.
- D (jaw drop): same set, z -= w * R * 0.60.
- E: below-mouth verts z -= w * R * 0.20; x pulled toward mouth center: x -> cx + (x - cx)*(1 - w*0.18) (corners round inward).
- F: below-mouth verts z -= w * R * 0.50; corners x -> cx + (x - cx)*(1 - w*0.35).
- G: below-mouth z -= w * R * 0.70; above-mouth z += w * R * 0.15.
- H: below-mouth z -= w * R * 0.85; above-mouth z += w * R * 0.20.
- X (idle): only verts with w > 0.05; z -> z + (mouth_z - z) * w * 0.05 (near-basis relaxation).

Exact per-key control-vertex counts are in the Blender run log; each key only moves verts with falloff weight above zero, so counts depend on the 3R radius around the mouth center (A through H use w > 0; X uses w > 0.05). All 160 verts are present in Basis and every key; unmoved verts equal Basis.

## GLB export
Blender's bundled glTF 2.0 exporter is unusable in the headless install (its module chain imports numpy, which is not present in Blender's bundled Python; bpy.ops.export_scene.gltf failed with ModuleNotFoundError: No module named 'numpy'). The GLB was therefore written by a pure-Python glTF 2.0 GLB writer inside the Blender script: one mesh "Dara", one primitive, POSITION accessor (160 x VEC3 float32), indices accessor (uint16, 120 faces triangulated), 9 morph-target POSITION accessors (A..X, float32 deltas relative to Basis), node weights all 0.0. The GLB was self-verified on write: magic "glTF", version 2, declared total length equals file length, JSON chunk parses, 9 targets present.

## Artifacts
- GLB: series/pilot/characters/dara/dara-rig.glb
- shapes.json: series/pilot/characters/dara/shapes.json ({"Basis":0,"A":1,"B":2,"C":3,"D":4,"E":5,"F":6,"G":7,"H":8,"X":9}) - name to shape-key index in the .blend key_blocks order. Note: in the GLB the morph target array order is A..X (0..8) without Basis, matching the glTF convention.
- QA still: library/renders/nora/20261205-192523-dara-rig-qa.png (800x600, Cycles, 64 samples), camera 85mm on the front axis framing the head, one sun light. Rendered in Basis pose (all shape-key values 0).
- Working file: series/pilot/characters/dara/dara-rig.blend (saved with the 10 keys).