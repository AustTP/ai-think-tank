# Viseme shot of record: s4-n30 (Milo Vance)

Published: 2026-12-07, operator gate. Dara precedent followed
(viseme-shot-s1n01-v3.mp4 sits beside it).

- File: `viseme-shot-s4n30-milo.mp4` (405,592 bytes)
- 640x480, 58 frames @ 12 fps (4.833 s), H264, CRF HIGH
- Line: `s4-n30`, character Milo: "See, this is why I never come in. The
  building doesn't believe in me either."
- Audio of record pairs at assembly: `library/audio/lydia/line-s4-n08.mp3`
  (4.76 s; lydia's run cut 58 frames to cover it).
- Rig of record: `library/series/pilot/characters/milo/milo-rig.blend`
- Visemes of record: `library/visemes-batch.json` key `line-s4-n30`
  (cues, 16; values A,B,C,D,F,X only - H/G/E never cue in this line).
- Keyframe drive: every shape keyed per frame; hold amplitude 2.0
  (slider_max widened; boost per Milo's 4x-smaller voice deltas vs Dara).

## Operator verification (independent of agent runs)

ffprobe: 640x480, nb_frames 58, 12/1 fps, 4.833 s. Not the 48-byte
empty-MP4 stub pattern from the abandoned parallel runs (deleted).

Mouth-band (rows 50-85%, cols 25-75%, every 2 frames) mean-abs RGB MAD
between differing cue values, per pair, max over sampled frames:
- D-B 1.432, F-B 1.432, C-B 1.308, A-B 1.308,
  D-A 1.212, F-D/F-A 1.212, B-D/B-A 1.211, D-C/F-C/B-C 1.209,
  D-C 0.204, F-B(alt crop pass) small.
Same-shape adjacent frames are 0-0.001 (clean holds). Cue alignment
checked frame-by-frame against the visemes file timeline.

## Provenance

Rendered by lydia (agent run, visit2 card series-pilot-visit2-shot-
milo-s4n30, task-38873 chain), pinned here unchanged from
`library/renders/lydia/20261207-040505-milo-s4-n30-lip-sync.mp4`.
An earlier stella rendition (20261207-032801, 171 KB) was superseded.
The agent's own notes live at
`library/series/pilot/shots/s4-n30-viseme-shot-notes.md`.

## Gate question (carried)

Mouth motion is detectable (amp 2.0) but small in absolute terms at 640x480
close-up. Gate: does the operator want amp raised (3.0+) or the higher-
fidelity recipe (1280x960) for the dialogue-shot lane?
