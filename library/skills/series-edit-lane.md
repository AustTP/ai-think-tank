# Series Edit Lane

The assembly pass: rendered shots + dialogue audio become a cut episode.
Editing principles are adapted from Forward-Future/scarlet's MIT-licensed
editing skills (the `/dialogue-pass`, `/add-captions`, and `/music-under-
speech` workflows) -- the judgment guidance, not the software. Execution is
the tank's own `ffmpeg_render` tool.

## Principles of the dialogue pass (adapted)

- Preserve pacing. The scripted `pause_after_s` IS the comedy timing; trim
  accident, not rhythm.
- Never cut inside a spoken word. Head/tail trims stop at the first/last
  syllable with 0.15s of breath left.
- Mechanical work is safe (dead air, level matching). Judgment calls
  (reorder, drop a line) are flagged in the notes for the operator, never
  applied silently.
- Every deliverable reports MEASURED durations (ffprobe), never the
  synthesis-time estimates.

## State of the pipeline

- Dialogue: `library/series/pilot/dialogue-audio.json` -- 22 lines,
  scenes 1-3, every audio file present on disk
  (`library/audio/june/line-s*-n*.mp3`). Fields: scene, order, character,
  line, delivery_notes, pause_after_s, audio, duration_s.
  `duration_s` is the synthesis-time estimate; it runs ~0.9% LONGER than
  the decoded file. Trust ffprobe, not the JSON.
- Shots: blockout stage; the of-record lip-sync shot is
  `library/series/pilot/animatic/viseme-shot-s1n01-v3.mp4`.
- Tool: `ffmpeg_render` (ask-tool; also POST /api/ffmpeg/render operator
  endpoint). Inputs must live under `library/`; the single output lands in
  `library/renders/<your-id>/`; no network sources; `-nostdin`, one
  subprocess, hard timeout.

## Recipe of record: dialogue edit (per scene)

Proven 2026-12-06 on scene 1 (operator-side, exact command):

    ffmpeg -hide_banner -nostdin -y \
      -i library/audio/june/line-s1-n01.mp3 \
      ... (one -i per line, in script order) ...
      -filter_complex "[0:a]apad=pad_dur=0.4[p0];...[pN]; \
        [p0]...[pN]concat=n=N:v=0:a=1[cat]; \
        [cat]loudnorm=I=-16:TP=-1.5:LRA=11[out]" \
      -map "[out]" -ar 44100 -b:a 192k OUT.mp3

- `apad=pad_dur=<pause_after_s>` after each line = the scripted beat;
  the last line keeps its pause too (scene tail).
- `loudnorm=I=-16:TP=-1.5:LRA=11` = YouTube/podcast delivery target.
- Measured on scene 1: 40.62s decoded vs 40.99s estimated
  (sum(duration_s)+sum(pause_after_s)) -- the drift is ElevenLabs'
  reported durations, not the edit. Within 0.5s of the sum of MEASURED
  line lengths + pauses is the pass bar.
- Observed estimate drift (2026-12-06): the JSON duration_s sum runs
  ~1% LONGER than the decoded cut (s1 40.99 -> 40.62, s2 39.37 ->
  39.05, s3 58.47 -> 57.76). Cards therefore embed the
  OPERATOR-MEASURED expected duration per scene, not the JSON sum.

## QA of record (every edit pass)

1. `ffprobe -show_entries format=duration` the output; compare against
   the sum of MEASURED line durations + the scripted pauses (not the JSON
   estimates). Pass bar: within 0.5s.
2. `ffmpeg -i OUT.mp3 -af loudnorm=print_format=summary -f null -` and
   report Input Integrated / True Peak. Pass bar: -16 +/-1 LUFS,
   true peak <= -1.5 dBTP.
3. Record both numbers plus the exact ffmpeg command in the notes file.

## Deferred until shots land

- Caption burn-in (`subtitles` filter off `dialogue.json` timings).
- Music under speech (`sidechaincompress` ducking).
- Video assembly + J/L cuts (Scarlet's `/split-edits` principles apply
  once there is more than one camera/shot per beat).
