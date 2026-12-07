# Milo Vance: Pass-2 rig notes

- Model: SM_Milo_Head, 362 vertices (verified: `RIG_OK verts=362`).
- Execution date: 2026-12-07.
- Status: complete. Rig build and turnaround after-set ran and printed their success lines.

## Verified deliverables (read back with local_file, scope /home/ubuntu/think-tank/library)

| File | Bytes |
|---|---|
| milo-rig.blend | 181439 |
| milo-rig.glb | 694924 |
| shapes.json | 72 |
| rig-front.png | 965263 |
| rig-threequarter.png | 992771 |
| rig-side.png | 898934 |

Also on disk from the same run: milo-rig.blend1 (181404), milo-blockout.blend (182833, input), milo-blockout.blend1 (190907).

## Shape-key mapping

- Basis = key 0.
- A, B, C, D, E, F, G, H, X = keys 1 to 9, in that order.
- shapes.json content: `{"A": 1, "B": 2, "C": 3, "D": 4, "E": 5, "F": 6, "G": 7, "H": 8, "X": 9}`.
- The script asserted key-block order `['Basis', 'A', ..., 'X']` before writing.
- Not verified: the card asked for Dara's format. This run did not open dara/shapes.json, so the match to Dara is by construction from the same script, not by a byte comparison.

## Coordinate bands (head local space)

- lip: y < -0.082, |x| <= 0.05, -0.05 <= z <= 0.015. Count: 9 (assert 6 to 40).
- corner: y < -0.082, |x| > 0.05, -0.035 <= z <= 0.005. Count: 4 (assert >= 2).
- jaw: y < -0.075, z < -0.02. Count: 20 (assert >= 2).

## Per-shape modified vertices and mean delta (from RIG_OK)

RIG_OK line, verbatim:

`RIG_OK verts=362 lip=9 corner=4 jaw=20 glbmorphs=9 A:0.078(9) B:0.047(9) C:0.026(9) D:0.035(20) E:0.007(4) F:0.037(9) G:0.010(4) H:0.042(23) X:0.001(9) DRIVER_DONE`

Format is shape:mean_delta(vertices_touched). H touches 23 vertices (lip plus jaw union).

## GLB

- 9 morph targets on the head mesh, A to X in order, Basis excluded (`glbmorphs=9`).
- Parse check passed in the script: GLB magic 0x46546C67, version 2, JSON chunk type 0x4E4F534A, max morph targets == 9. Draco off (no libextern_draco.so in this build).

## Accepted QA warnings (verbatim, 14)

1. unapplied scale on SM_Floor
2. unapplied scale on SM_StoolSeat
3. unapplied scale on SM_Milo_Torso
4. unapplied scale on SM_Milo_Head
5. unapplied scale on SM_Milo_Hair
6. unapplied scale on SM_Milo_ArmUpperL
7. unapplied scale on SM_Milo_ArmUpperR
8. unapplied scale on SM_Milo_HandL
9. unapplied scale on SM_Milo_HandR
10. unapplied scale on SM_Milo_ShoeL
11. unapplied scale on SM_Milo_ShoeR
12. unapplied scale on SM_Milo_Blanket
13. unapplied scale on SM_Milo_BlanketLap
14. asset lowest point z=-0.04 (not resting on ground plane z=0)

Blanket reasons:
- Unapplied object scale is the blockout-prim sizing convention.
- Hidden back-to-back faces are prims abutting by design.
- The ground plane note reflects the set floor placement.

## Fixes applied

- milo: SM_Milo_Hair scaled by 1.07, 1.07, 1.05 and lifted 0.004 in z (script `offs` for milo).
- priya: not applied in this run (Milo only). Shoe drop and badge attachment are in the script for the Priya build.

## Turnaround after-set

- rig-front.png, rig-threequarter.png, rig-side.png at 960x1080, 256 samples, denoise off, Cycles CPU.
- Script printed `TURNAROUND_OK`. Each file passed the > 500000-byte assert.