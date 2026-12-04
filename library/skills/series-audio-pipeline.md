> Operator directive 2026-12-04: this lane is the sanctioned way to produce
> series audio. Read series-lip-sync-lane.md too; the two are paired.

---
name: series-audio-pipeline
description: Produce character voiceovers for the 2026 IT Crowd-style TV series - dialogue table from the script, ElevenLabs synthesis when a paid tier exists, espeak-ng scratch audio now, loudness-normalized WAVs per character pushed to the private set repo. Use when starting any series audio work.
license: MIT
metadata:
  author: operator
  version: "1.0.0"
---

# Series Audio Pipeline

## Target repo
- `AustTP/tv-series-set-renders` (private). `gh` CLI is authed as AustTP.
- Push audio under `audio/<character>/` and reports under `reports/`, via a branch + PR or direct push to that repo's main (media repo, no CI gate).
- Do not push audio into the tank repo (`ai-think-tank`) except the dialogue table itself, which lives at `library/series/pilot/dialogue.json`.

## Dialogue table (produce first, costs nothing)
One JSON row per spoken line, extracted from the series script cards:

```json
{"line_id": "pilot-s01-004", "scene": "reception", "shot": "sh-03",
 "character": "moss", "text": "Full line text exactly as scripted.",
 "delivery": "deadpan, exhausted", "audio": "audio/moss/pilot-s01-004.wav",
 "duration_s": null}
```

Rules: `text` is copied verbatim from the script (no paraphrase). `delivery`
is one short cue for the voice performance. `audio`/`duration_s` are filled
in after synthesis. The table is the single source the lip-sync lane reads.

## Lane 1: ElevenLabs (final voices) - BLOCKED until a paid tier
- Key: `ELEVENLABS_API_KEY` in the repo `.env` and `/etc/think-tank.env`.
  It is TTS-scoped (no `user_read`; voice listing and subscription endpoints
  return permission errors - that is expected, do not retry them).
- As of 2026-12-04 the account is on the free tier: synthesis on library
  voices returns HTTP 402 `paid_plan_required`. **Do not burn attempts
  retrying it.** The lane activates when the operator upgrades to a paid
  plan; until then skip to Lane 2 for anything audible.
- When active: `POST /v1/text-to-speech/{voice_id}?output_format=mp3_44100_128`
  with `{"text": ..., "model_id": "eleven_multilingual_v2"}`. One call per
  line. Cast each character to one stock voice id recorded in
  `library/series/pilot/cast.json` (`{"moss": {"voice_id": "...", "notes": ...}}`)
  and reuse it - never re-cast mid-scene.
- Credit budget: the pilot scene must stay under 6,000 credits total
  (key currently holds 10,000). Count characters of `text` before each call
  and stop with a clear report when the budget would be exceeded.

## Lane 2: espeak-ng scratch audio (works now, ARM VM)
- `espeak-ng -v <voice> -s <wpm> -w out.wav "<line>"` synthesizes WAV to file
  (ALSA warnings on stdout are harmless - this VM has no sound card; ignore
  stderr, keep stdout).
- Use it for timing/animatic passes and camera blocking only. Label every
  scratch file with a `-scratch` suffix so it can never be mistaken for
  final audio.

## Post-processing (both lanes)
```
ffmpeg -i in.mp3 -af "loudnorm=I=-16:TP=-1.5:LRA=11" -ar 48000 -ac 1 out.wav
```
Mono 48 kHz, -16 LUFS. Fill `duration_s` from `ffprobe`. Every produced
line's WAV name must equal its `line_id`.

## Report
Finish with `reports/audio-pilot-<date>.md`: lines produced vs table rows,
per-character voice choices, credits spent, any lines missing audio.
