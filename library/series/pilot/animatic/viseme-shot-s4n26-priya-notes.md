# Viseme shot of record: s4-n26 (Priya Raman)

Published: 2026-12-07, operator gate. Dara precedent followed
(viseme-shot-s1n01-v3.mp4 sits beside it).

- File: `viseme-shot-s4n26-priya.mp4` (681,967 bytes)
- 1280x960, 57 frames @ 12 fps (4.75 s), H264, CRF HIGH
- Line: `s4-n26`, character Priya: "This is an outrage. I have the best
  attendance statistics in the company, ... and the empty desk report
  above my chair."
- Audio of record pairs at assembly: `library/audio/lydia/line-s4-n04.mp3` (4.7 s).
- Rig of record: `library/series/pilot/characters/priya/priya-rig.blend`
- Visemes of record: `library/visemes-batch.json` key `line-s4-n26`
  (13 cues; values A,B,C,D,X).
- Keyframe drive: every shape keyed per frame; hold amplitude 2.0.

## Operator verification (independent of agent runs)

ffprobe: 1280x960, nb_frames 57, 12/1 fps, 4.75 s. Whole-frame MAD
between frames f1(B) and f30(D): 0.43 with mouth-band (rows 50-85%,
cols 25-75%) carrying 0.56-0.67 - mouth motion is present and
localized. Per-shape-pair max MAD (1 fps sampling): B-D 0.559.
Same-shape adjacent frames 0-0.001 (clean holds).

## Provenance

Rendered by ruth (visit2 card series-pilot-visit2-shot-priya-s4n26,
task-38874 chain), pinned here unchanged from
`library/renders/ruth/20261207-034327-priya-s4-n26-viseme.mp4`.
A 640x480 rendition (20261207-033718, 177 KB) was superseded; a
diagnostic 4-frame probe MP4 by ruth confirmed the wrapper path works
and was deleted after review.

## Gate question (carried)

Same as Milo's: motion visible but small. Whether 1280x960 becomes the
standard recipe for Priya close-ups (cost ~480s CPU) or amp gets raised
is an operator call before the dialogue-shot lane.
