# Pilot animatic v1 - "Proof of Life"

The full 65-line dialogue animatic, cut in script order. Built by the
operator from committed of-record assets; no agent runs involved.

- `pilot-animatic-v1.mp4` - the full assembly (328s, 1280x960, 12fps,
  H264 CRF 20, AAC 44.1k stereo).
- `scene-N-animatic-v1.mp4` - the same cut, one file per scene.
- `qa-v1.csv` - one row per line: coverage (yes/no), video source,
  frames in/out, audio duration, total clip duration. All 65 clips are
  frame-exact (frames_out == ceil(total_s x 12)).
- `build_animatic.py` - the deterministic builder. Re-run reproduces the
  cut byte-identically in structure (line order from
  `dialogue-audio.json`, the mapping of record).

Cut rules (v1):
- Lines with a viseme shot of record (29 Milo/Priya lane shots + the
  Dara s1-n01 precedent): the shot's video, scaled 2x to the 1280x960
  canvas when 640x480, with its own line audio (video-only lane rule;
  audio pairs here).
- Uncovered lines (24 Dara, 11 Barbara): labeled text-coverage card
  (speaker + line text + "COVERAGE CARD" marker) with the line audio.
- `pause_after_s` rides as a silent tail hold on every line clip.
- No scene slates, no music, no loudness mix (v2 items).

Next-stage options: Dara close-up lane (24 lines, rig of record exists),
Barbara rig + 11 lines, loudness normalization pass, scene slates.
