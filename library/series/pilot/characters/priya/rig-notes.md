# Priya Raman rig notes (Pass-2 finalize)

Status: complete
Execution date: 2026-12-07
Model: SM_Priya_Head, verified 362 vertices (RIG_OK verts=362)
Character dir: library/series/pilot/characters/priya/

## Verified deliverables

Byte counts from local_file reads of /tanklib/series/pilot/characters/priya/:

| File | Bytes |
|---|---|
| priya-rig.blend | 148833 |
| priya-rig.glb | 449480 |
| shapes.json | 72 |
| rig-front.png | 914853 |
| rig-threequarter.png | 929521 |
| rig-side.png | 906028 |

Also present from CALL 2: priya-rig.blend1 (148868 bytes), the Blender backup written by the save. priya-blockout.blend (149990) and priya-keypose.blend (146335) are unchanged inputs.

## Shape-key mapping

Basis = index 0. Keys A..X = indices 1..9. Format matches Dara's shapes.json.

shapes.json (verified read-back):
{"A": 1, "B": 2, "C": 3, "D": 4, "E": 5, "F": 6, "G": 7, "H": 8, "X": 9}

Key order check on SM_Priya_Head: Basis, A, B, C, D, E, F, G, H, X (asserted in the build script).

## Coordinate bands (local space of SM_Priya_Head)

- lip: y < -0.082, |x| <= 0.05, -0.05 <= z <= 0.015
- corner: y < -0.082, |x| > 0.05, -0.035 <= z <= 0.005
- jaw: y < -0.075, z < -0.02

Band sizes from RIG_OK: lip=9, corner=4, jaw=20.

## Per-shape modified vertices and mean delta (RIG_OK line)

RIG_OK verts=362 lip=9 corner=4 jaw=20 glbmorphs=9 A:0.078(9) B:0.047(9) C:0.026(9) D:0.035(20) E:0.007(4) F:0.037(9) G:0.010(4) H:0.042(23) X:0.001(9)

Format: shape:mean_delta(modified_vertex_count). Mean delta is in Blender units.

## GLB

- Morph targets: 9 (A..X, Basis excluded). Read from the exported glTF JSON: maxt == 9 (glbmorphs=9).
- Parse check: header magic 0x46546C67 (glTF), version 2, first chunk type 0x4E4F534A (JSON). Asserted in the build script.
- Draco compression off (export_draco_mesh_compression_enable=False).

## Accepted QA warnings (verbatim, 14)

Per the card. Grouped as the card lists them, with object counts as written.

1. unapplied scale on SM_Floor, SM_Priya_Head, SM_Priya_Hair, SM_Priya_ShoeL/R, SM_Priya_HandL/R, SM_Priya_Badge (7 objects)
2. hidden back-to-back faces SM_Priya_ArmUpperL<->ArmForeL (40)
3. hidden back-to-back faces SM_Priya_ArmUpperR<->ArmForeR (37)
4. hidden back-to-back faces SM_Priya_Torso<->Neck (26)
5. hidden back-to-back faces SM_Priya_Floor<->LegL (24)
6. hidden back-to-back faces SM_Priya_Floor<->LegR (23)
7. asset lowest point z=-0.04 (not resting on ground plane z=0)

Count note: the card's item 1 names 8 objects (SM_Floor, SM_Priya_Head, SM_Priya_Hair, SM_Priya_ShoeL, SM_Priya_ShoeR, SM_Priya_HandL, SM_Priya_HandR, SM_Priya_Badge). Counted per object, items 1 to 7 give 8 + 5 + 1 = 14, which matches the card's total of 14. The "(7 objects)" label in item 1 is the card's own count and does not match its list.

Blanket reasons for acceptance:
- Unapplied object scale is the blockout-prim sizing convention.
- Hidden back-to-back faces are prims abutting by design.
- The ground plane note reflects the set floor placement.

## Fixes applied in the build (CALL 1)

- SM_Priya_ShoeL and SM_Priya_ShoeR: location z moved -0.004 (4 mm down). Coplanar z-fight fix.
- SM_Priya_Badge: location y moved +0.025, attaching the badge to the torso front.
- Hair fix for milo does not apply to Priya.

## Before/after

Before-set (Pass-1 TURN, do not modify):
- library/renders/stella/20261206-140023-TURN-front.png (924343 bytes)
- library/renders/stella/20261206-140420-TURN-threequarter.png (943419 bytes)
- library/renders/stella/20261206-140702-TURN-side.png (926824 bytes)

After-set (Pass-2 rig turnarounds):
- library/series/pilot/characters/priya/rig-front.png (914853 bytes)
- library/series/pilot/characters/priya/rig-threequarter.png (929521 bytes)
- library/series/pilot/characters/priya/rig-side.png (906028 bytes)

## Run log

- CALL 1 (rig build): RIG_OK and DRIVER_DONE printed. Wrapper render: library/renders/lydia/20261207-020615-rigbuild.png (66981 bytes).
- CALL 2 (turnarounds): TURNAROUND_OK printed. The script asserted each PNG > 500000 bytes. Wrapper render: library/renders/lydia/20261207-020632-rigturns.png (57837 bytes, wrapper frame only; the three after-set PNGs are the deliverables).