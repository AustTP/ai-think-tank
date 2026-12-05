# s1-n01 viseme shot v2: notes

## Status

DONE. First successful animation-mode render through the new
`blender_render` `animation=true` lane (2026-12-05): 86 frames @ 12 fps,
h264 640x480, 76,017 bytes, 160.3s headless Cycles CPU, 16 samples.

Video of record: `library/series/pilot/animatic/viseme-shot-s1n01-v2.mp4`
(operator render via the same `_blender_render` call the agent tool uses;
agent attempts 38756/38758/38763 died on script bugs wrapper-independent).

Audio pair of record: `library/audio/june/line-s1-n01.mp3` (7.13s) --
mux at assembly: `ffmpeg -i video.mp4 -i audio.mp3 -r 24 -c:v copy -shortest out.mp4`.

## Recipe (proven, reusable for every Dara line)

- `bpy.ops.wm.open_mainfile` on `characters/dara/dara-rig.blend` (NOT the
  GLB; headless glTF importer needs numpy the bundled Python lacks).
- Re-ref `scene = bpy.context.scene` after the open (stale-handle rule).
- Per-frame viseme drive: for f in 1..86, t=(f-1)/12; zero all 9 mouth
  keys, set the cue covering t to 1.0, `keyframe_insert('value',
  frame=f)`; 12 fps from the 20 cues of `visemes-batch.json['line-s1-n01']`
  (cue end 3.603 X holds to 7.13).
- Camera: 85mm on +Y at 80% of bbox height, distance span*1.6, tracked
  quaternion aim; one sun (energy 3) key light; cycles samples 16.
- Wrapper args: animation=true, frameStart=1, frameEnd=86, fps=12,
  timeoutS=900. Budget math: ~1.9s/frame at 640x480x16 -- a 24fps
  172-frame version of the same shot would need >900s, so 12fps is the
  lane default until beauty renders move to a denoise-capable host.

## Caveats

- Framing unverified by eye (no image inspection tool in the loop);
  camera math identical to the still that produced a visible head
  (renders/stella 20261205-201623 still + this YAVG ~68 lit content).
- nora's task-38763 attempts failed on two script bugs (deleted meshes
  first; bpy_prop_array TypeError); the recipe above avoids both
  (meshes never deleted; `from math import radians`, mathutils has no
  radians).
