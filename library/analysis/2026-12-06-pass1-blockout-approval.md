# Pass-1 blockout approval, gate record (2026-12-06)

Operator approval delegated ("proceed as you see fit"). This record states
what was approved, on what evidence, and what remains open.

## Approved

Priya Raman and Milo Vance Pass-1 blockouts join Dara Okafor as approved
turnaround sheets. Approved artifacts:

- `library/series/pilot/characters/priya/` — priya-blockout.blend,
  priya-raman.obj/.mtl (character-only Y-up export), priya-keypose.blend,
  front.txt / three-quarter.txt / side.txt (Y-up views), verify_blockout.py,
  index.html, design-note.md (9 files).
- `library/series/pilot/characters/milo/` — milo-blockout.blend,
  milo-vance.obj/.mtl, three Y-up views, verify_blockout.py, index.html,
  design-note.md (8 files) — plus the four turnaround/webcam-tile renders.
- Renders: `library/renders/stella/20261206-1400{2,4,7}*-TURN-*.png` (Priya),
  `library/renders/lydia/20261206-1400{2,5,9}*-TURN-*.png` +
  `-141127-TURN-webcamtile.png` (Milo) + `-143325-TURN-keypose.png`
  (Priya key pose).

## Verification evidence (operator-side, this date)

1. **Deterministic views**: each packet's shipped verify_blockout.py was
   executed against its OBJ twice; all three view files regenerated
   byte-identically.
2. **Manifest integrity**: every index.html row (9 Priya, 8 Milo) checked
   against disk — byte counts and SHA-256 digests all match.
3. **Axis correctness**: OBJ spans re-measured — Priya [0.550, 1.758, 0.424]
   (Y = 1.758 m standing height), Milo [0.840, 1.638, 0.745]; header text now
   "Y up; orthographic polygon edges (no occlusion)." The take-5 top-view
   defect (Z-up projection over a 6x6 m floor) is fully superseded.
4. **Pixel QA** (all 8 renders, 960x1080; tile 1920x1080): std 48-57
   (non-flat), figure fraction 21-59% per view. Priya key pose differs from
   the front view over 290,617 pixels (>25 grey levels) — pose + framing
   change present; pose geometry was separately verified during the take-4
   run (raised hand bbox y[-0.58,-0.48] z[1.61,1.73], i.e. in front of the
   body and above shoulder height 1.43).

## Gate questions resolved

- **Cross-palette contrast** (raised by both design notes): HOLDS, measured.
  Figure-mean RGB: Priya (173.7, 151.2, 126.2) — warm, R-B +47.5, saturation
  60.6; Milo (143.3, 155.0, 159.1) — cool, R-B -15.8, saturation 23.6.
  Warm/cool gap 63.4 points, Euclidean figure-RGB distance 45.0, both mid
  value band. The sheets are unmistakable side by side; no washout on either
  lane.
- **Milo headphones + blanket**: accepted as the skill's design intent
  (remote-worker silhouette). The design-note flag ("not script-backed") is
  retained for the writer's room.
- **Milo never-in-office vs the draft's office scene**: webcam-tile framing
  accepted for the Pass-1 blockout as the proposed reconciliation; the story
  conflict itself stays open for the writers.

## Repairs this approval rests on

- take-7 agents re-exported character-only OBJs and regenerated Y-up views
  (close notes 1796581414646-spike-task-38841.md,
  1796581884585-spike-task-38842.md).
- Code fixes landed and live after the 18:40 restart: blender scene wrapper
  re-ref (c248b35), blender_render returns agent prints (0c6fb0c), tool
  grants survive SM replan/stuck-help work requests (7c2f407).
- Skill doc aligned with the wrapper (2d9730e).

## Pass-2 (finalize: meshing, rig, viseme shape keys, GLB export)

Ready to card but NOT started: OpenRouter balance is $7.00 (month spend
$41.05 of the $100.00 cap; the account balance is the binding limit and
top-ups are reserved to the player per constitution rule 1). Pass-2 minting
should wait for a balance top-up; a multi-call per pipeline on $7 risks a
string of fail-closed model calls.

## Stray renders, unapproved

`library/renders/leo/20261206-18{4145,4322,4504,4621}-TURN-*.png` appeared
after the packets (18:24/18:33) from an unattributed run and are not part of
any verified packet; left uncommitted. Junk-renders from the packet calls
(packetgen/indexgen/objreexport PNGs) are tool-run artifacts, likewise left
uncommitted.
