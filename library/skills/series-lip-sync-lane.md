> Operator directive 2026-12-04: paired with series-audio-pipeline.md.
> This lane turns voiceover + a rigged character into lip-synced footage.

---
name: series-lip-sync-lane
description: Viseme-driven lip sync for the TV series - character shape-key contract (Rhubarb A-X mouth shapes), phoneme-to-viseme timeline generation via espeak-ng on this ARM VM (Rhubarb's binary is x86-only), per-shot render procedure, and the HeyGen close-up comparison lane. Use when rigging characters for speech or rendering a speaking shot.
license: MIT
metadata:
  author: operator
  version: "1.0.0"
---

# Series Lip-Sync Lane

## Character rig contract (do this when modeling any speaking character)
- Blender character, one shape key per mouth shape, named exactly:
  `A` (closed mouth), `B` (slightly open, teeth together), `C` (open,
  teeth together), `D` (open, teeth apart), `E` (slightly open, rounded),
  `F` (open, rounded), and optional extended `G`, `H` (wide open, as in
  "father"), `X` (relaxed/idle). These are the Hanna-Barbera/Disney
  standard six-plus-three from Rhubarb Lip Sync 1.14 - do not invent
  other names, downstream tooling matches on them literally.
- Jaw + lips carry the shapes; keep tongue minimal (belongs in D).
- Export `character.glb` (glTF, Y-up default) next to a
  `shapes.json` mapping each shape-key name to its index. QA with the
  `blender-asset-qa` gate before calling the work done.

## Viseme timeline
- Reference binary: `/home/ubuntu/tools/Rhubarb-Lip-Sync-1.14.0-Linux/`
  ships an **x86-64** binary; this VM is **aarch64**, so it cannot run
  here. Use the espeak-ng lane below until an ARM build exists.
- Rhubarb accuracy lessons (from the upstream README): when Rhubarb
  becomes runnable, ALWAYS pass `--dialog <file>` containing the
  verbatim line - script-biased recognition is the single biggest
  accuracy lever. Default `extendedShapes GHX`; restrict it per
  character if the art style cannot express G (closed) / X (idle)
  distinctly. `--machineReadable` gives JSON progress for batch runs.
- `espeak-ng -x "<line text>"` prints IPA phonemes. Map phonemes to the
  A-X shapes with the script at `world/scripts/phonemes_to_visemes.py`
  (create it if missing): a table IPA-to-shape plus word-boundary rests,
  emitting the same JSON shape Rhubarb would:

```json
{"metadata": {"duration": 4.12},
 "mouthCues": [{"start": 0.00, "end": 0.14, "value": "A"},
               {"start": 0.14, "end": 0.31, "value": "D"}]}
```

- One visemes file per line id:
  `visemes/<character>/<line_id>.json`, stored in the set repo beside
  the audio. Durations come from the audio's `ffprobe` length; phoneme
  times are scaled to it.

## Per-shot render
1. Load the set scene, import `character.glb` (headless workaround: if the
   glTF importer dies for missing numpy in Blender's bundled Python --
   true of the Ubuntu 4.0.2 build on this VM -- keep a prop'd `.blend`
   beside the GLB and `bpy.ops.wm.open_mainfile` that instead. Inside a
   `blender_render` script you MUST re-ref `scene = bpy.context.scene`
   after any open_mainfile: the opening replaced the wrapper's scene
   handle and the stale one raises
   `StructRNA of type Scene has been removed`).
   - AXIS CHECK (2026-12-05 lesson, cost a full debug session): the GLB
     and the prop'd `.blend` may disagree on the object matrix. The Dara
     blend shipped with a 90-degree axis swap baked into
     `matrix_world` (local z -> world -y, local y -> world z), so every
     camera recipe written in the rig's local frame (face plane y=-0.12,
     mouth band z 1.35-1.6) aimed the camera ~1.5 units above the head
     and rendered an EMPTY WORLD (3-unique-value images). Confirm
     `obj.matrix_world` first; the rig of record is saved upright
     (matrix_world = identity) so local coords are world coords.
2. Drive shape keys from the visemes file keyed to the shot's voice
   track offset (line audio placed at its `shot` start time).
3. Agents never call `bpy.ops.render.render` themselves. The
   `blender_render` wrapper renders after their scene code.
   - Still (default): one PNG via `write_still`.
   - Animation (2026-12-05): pass `animation=true` plus `frameStart`,
     `frameEnd`, `fps` and the wrapper renders the frame range to one
     FFMPEG H264 MP4 itself (max 480 frames per call, fps cap 30;
     split longer shots across calls). Time budget math matters: Cycles
     CPU renders roughly per-frame `~10-16s` at 800x600 @ 32 samples ->
     a 172-frame 24fps shot CANNOT fit the 900s timeout. Practical
     recipe (live): 12 fps over the same duration (86 frames),
     640x480, 16 samples, `timeoutS=900`; multiples cleanly into
     24 fps on the ffmpeg stitch. Of-record recipe (live, fits 900s
     tightly): 1280x960, 16 samples, ~9.7s/frame, 86 frames ~ 14 min.
     The wrapper must force CRF HIGH, not MEDIUM: MEDIUM's bitrate
     crushed the 10-vert mouth motion to identical frames.
     Dara close-up camera of record (rig upright): target
     (0, -0.09, 1.45), camera (0, -1.30, 1.47), lens 85mm, one sun
     energy 3 at (50, 0, 30) degrees, samples 16, denoising off
     (no OIDN on the Ubuntu build). Key one keyframe per frame over
     the cue table (t = (frame-1)/fps).
     Any bbox-driven camera variant (center from mesh bounds) must
     still sit on -Y: the face points -Y, and a +Y camera films the
     back of the head (dark frame, mean ~56/std ~7, rim-light-only
     motion -- seen in the v3 agent-lane card renders of 2026-12-05;
     the card was reissued 2026-12-06 with center.y - span*1.6).
4. QA shots: <=256 samples; beauty shots may want denoise, which needs
   an OIDN build that the Ubuntu Blender lacks -- keep beauty renders
   on a machine with the full Blender build.
5. Wide/medium shots and every ensemble shot come from this lane.
6. Visemes of record for the pilot: `library/visemes-batch.json`
   (top-level key per line is `line-s<scene>-n<order:02d>`, NOT
   `s<scene>-n01` -- a lookup on the short form returns nothing) plus
   `library/visemes/index.json`. Dara rig of record:
   `library/series/pilot/characters/dara/` (`dara-rig.blend` is the
   renderable one; GLB morph order there is A..X 0..8 WITHOUT Basis,
   while `shapes.json` counts Basis 0 through X 9).

## HeyGen lane (close-up comparison test only)
- Key: `HEYGEN_API_KEY` in `.env` (valid). **v1/v2 endpoints sunset
  2026-10-31 - use v3 only.**
- The direct call for our use case (own video + own audio):
  `POST /v3/lipsyncs` `{video: {type: asset_id, asset_id: ...},
  audio: {type: asset_id, asset_id: ...}, mode: "speed"}`, then poll
  `GET /v3/lipsyncs/{id}` until completed; download the presigned
  `video_url`. Render the comparison shot with `mode: "precision"`.
- Upload both files via `POST /v3/assets` first - the set repo is
  PRIVATE, so public raw URLs fail with `download_failed`.
- Iterate in speed mode, never retry-spam a 429 (respect `Retry-After`).
  File the result under `heygen-test/` in the set repo. Full details:
  `series-lessons-learned.md`.

## What "done" looks like for the pilot
- One scene: dialogue.json + cast.json + per-line WAVs + per-line
  visemes + one viseme-lane shot rendered + one HeyGen close-up test
  video + a comparison note in `reports/`.
- Status 2026-12-05: casting done (cast.json), 65/65 lines of dialogue
  audio done (dialogue-audio.json, 305.8s speech, ElevenLabs 2.7k/40k
  credits), visemes done (visemes-batch.json), Dara A-X rig done
  (saved upright: matrix_world identity; deltas A/B/E/G 0.1, C 0.102,
  D 0.146, F 0.110, H 0.215, X idle), s1-n01 viseme shot of record
  published: `library/series/pilot/animatic/viseme-shot-s1n01-v3.mp4`
  (86f @12fps, 1280x960, CRF HIGH, real mouth motion verified f30 vs
  f80 mad 10.06). v1/v2 of the same shot are known-bad empty-framed
  renders from the axis-swap bug and were removed. Remaining: audio
  pairing at assembly (12->24fps rescale + line audio), then the
  HeyGen close-up comparison per this lane's v3 recipe.
