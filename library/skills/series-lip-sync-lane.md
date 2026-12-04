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
1. Load the set scene, import `character.glb`.
2. Drive shape keys from the visemes file keyed to the shot's voice
   track offset (line audio placed at its `shot` start time).
3. Render through the normal `blender_render` lane for QA shots, and the
   beauty lane (denoise ON, lit, planned camera) for any shot a human
   will see. Cycles CPU: keep QA shots at <=256 samples; beauty shots
   may use up to 1024 samples with the OIDN denoiser.
4. Wide/medium shots and every ensemble shot come from this lane.

## HeyGen lane (close-up comparison test only)
- Key: `HEYGEN_API_KEY` in `.env` (valid; ~1,249 stock avatars listed).
- Use it for ONE close-up pilot shot: upload the shot's video + the
  character's voiceover, receive a lip-synced video, and file it in the
  set repo under `heygen-test/` for comparison against the viseme lane.
- Read HeyGen's current API docs before the first call (endpoints move);
  the contract is video+audio in, video out. If the account's plan
  rejects API video generation, report that and stop - do not retry-spam.

## What "done" looks like for the pilot
- One scene: dialogue.json + cast.json + per-line WAVs + per-line
  visemes + one viseme-lane shot rendered + one HeyGen close-up test
  video + a comparison note in `reports/`.
