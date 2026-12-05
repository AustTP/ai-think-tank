# viseme-shot-s1n01-v3 - s1-n01 lip-sync animatic of record

- Line: Dara, "Here we are, the open floor, just after nine. The
  migration is almost complete. Only the hardiest specimens remain."
  (7.13s, audio/june/line-s1-n01.mp3).
- File: 86 frames @ 12fps, 1280x960, H264 CRF HIGH, 7.17s. Rendered
  end-to-end through the `blender_render` animation wrapper (the exact
  tank flow an agent run would use).
- Rig of record: `library/series/pilot/characters/dara/dara-rig.blend`
  with `matrix_world` saved as identity (upright head). Deltas:
  A/B/E/G 0.1, C 0.102, D 0.146, F 0.110, H 0.215, X idle. Mouth band
  = 10 verts (local z 1.35-1.6, y <= -0.05, |x| <= 0.12).
- Scene code: open the rig, keyframe one keyframe per frame over the
  cue table (`library/visemes-batch.json` key `line-s1-n01`, 20 cues;
  t = (frame-1)/12), camera target (0, -0.09, 1.45), camera
  (0, -1.30, 1.47), 85mm, sun energy 3 at (50, 0, 30) deg, samples 16,
  denoising off (no OIDN on the Ubuntu build).
- Motion verified: f30 (B) vs f80 (X) mean abs diff 10.06 with 258k
  changed pixels; adjacent same-cue frames f30/f31 identical.
- v1/v2 of this shot were empty-framed renders: the blend shipped a
  90-degree axis swap on the object matrix while camera recipes used
  the rig's local frame, so the camera filmed empty sky. Fixed by
  saving the rig upright; see `series-lip-sync-lane.md`.
- Audio pairing still pending at assembly: rescale 12->24fps
  (`ffmpeg -i v.mp4 -i a.mp3 -r 24`) with the line audio at offset 0.
