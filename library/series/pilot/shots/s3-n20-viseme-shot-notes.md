# Viseme shot notes: Milo, line-s3-n20

## Verbatim blender_render result

Rendered library/renders/lydia/20261207-075240-milo-s3-n20-lip-sync.mp4 (197773 bytes, 209.0s, samples 16, 640x480).

Printed output: Read blend: "/home/ubuntu/think-tank/library/series/pilot/characters/milo/milo-rig.blend" | Append frame 1 ... Append frame 29 (truncated in tool result; wrapper confirmed render success and 197773 bytes). Error-free tool response = every assert in the script passed (head upright, width 0.198m, head z in range, shape keys Basis/A..X order, 17 cues, cue end within DUR+0.6, f-curves for all used shapes).

MP4 render path (library-root relative, operator picks it up from the renders dir): `renders/lydia/20261207-075240-milo-s3-n20-lip-sync.mp4`
Confirmed present via local_file read (scope /tanklib): valid H.264/MPEG-4 AVC, CRF 20.0, 640x480, 65 sample entries (stsz), container metadata date 2026/12/07 07:52:41.

## Shot identity

- Character: Milo (milo)
- Line id: line-s3-n20
- Line text: "I produced a heartbeat. I was on a call. You heard my heartbeat. I mentioned it."
- Audio of record: audio/maya/line-s3-n20.mp3 (duration 5.36s) — shot is video-only; audio pairs at assembly.
- Visemes of record: library/visemes-batch.json, key 'line-s3-n20' (17 mouthCues), used read-only, not regenerated.

## Sources used (all read-only)

- Rig: library/series/pilot/characters/milo/milo-rig.blend (never saved by the script)
- Viseme schedule: library/visemes-batch.json
- Audio (reference duration only): audio/maya/line-s3-n20.mp3
- Precedent recipe: viseme-shot-s4n30-milo.mp4, viseme-shot-s4n26-priya.mp4 (same layout)

## Render parameters

- Frames: 65 @ 12 fps (5.42s; audio 5.36s)
- Resolution: 640x480, Cycles CPU, 16 samples, denoising off
- Amplification: 2.0 on the active viseme shape per frame; idle X (0.0)
- Camera of record: target (0, -0.09, head z), camera (0, -1.30, head z + 0.02), lens 85mm, TRACK_TO; one sun, energy 3, 50 deg

## Open operator-gate question

At the operator's amplification 2.0, confirm mouth-motion visibility in the rendered close-up reads clearly at 640x480/12fps (the QA floor: same-shape holds 0-0.001, articulate pairs must stand out 5-10x against encode-noise floor). If the mouth motion reads too subtle or overdriven in the operator's review, the recipe's amplification is the lever; the viseme schedule itself is of record and untouched.