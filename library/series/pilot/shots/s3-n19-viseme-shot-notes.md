# Viseme shot notes: Priya line s3-n19

## Blender render result (verbatim)

```
Rendered library/renders/lydia/20261207-074107-priya-s3-n19-lip-sync.mp4 (343404 bytes, 423.7s, samples 16, 640x480).
Printed output:
Read blend: "/home/ubuntu/think-tank/library/series/pilot/characters/priya/priya-rig.blend"
| Append frame 1 | Append frame 2 | Append frame 3 | Append frame 4 | Append frame 5
| Append frame 6 | Append frame 7 | Append frame 8 | Append frame 9 | Append frame 10
| Append frame 11 | Append frame 12 | Append frame 13 | Append frame 14 | Append frame 15
| Append frame 16 | Append frame 17 | Append frame 18 | Append frame 19 | Append frame 20
| Append frame 21 | Append frame 22 | Append frame 23 | Append frame 24 | Append frame 25
| Append frame 26 | Append frame 27 | Append frame 28 | Append frame 29
```

*Note: render completed with no errors; all script assertions passed. Printed output truncated at display limit.*

## Character and line

- Character: Priya
- Line ID: line-s3-n19
- Line text: "The system doesn't accept passports. It accepts badge swipes, chair sensors and laptop heartbeats. You have produced zero of all three since the audit started."

## Assets used

- Rig: library/series/pilot/characters/priya/priya-rig.blend
- Visemes: library/visemes-batch.json (key 'line-s3-n19', 26 mouth cues, DO NOT regenerate)
- Audio (reference only, video-only shot): audio/maya/line-s3-n19.mp3 (duration 10.19s)

## Render parameters

- Frame count: 123
- FPS: 12
- Duration: 10.25s (123/12)
- Resolution: 640x480
- Samples: 16
- Amplification: 2.0
- Engine: Cycles (CPU)
- Denoising: off

## Output path (for assembly)

- MP4: renders/lydia/20261207-074107-priya-s3-n19-lip-sync.mp4
- (Operator picks up from renders dir; do not copy or move)

## Operator-gate question

**Mouth-motion visibility at amplification 2.0.** At amp 2.0 the shape-key values are double their baseline range. Confirm that the resulting mouth motion reads clearly at 640x480 / 12fps without clipping or over-driving the key blocks. If visibility is insufficient, reduce amplification or increase resolution in a subsequent take.