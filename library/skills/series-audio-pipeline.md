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

## Lane 1: ElevenLabs (final voices) - OPERATOR APPROVED, vault-handle flow
- OPERATOR PRE-APPROVAL of record (2026-12-05): the pilot is authorized to
  spend up to **6,000 ElevenLabs credits total** (casting tests + per-line
  synthesis). Subscription: Starter tier, 40,000-credit monthly quota
  (23 used as of 2026-12-05). **Do not ask the player for spend approval**;
  asking has wasted four casting cards.
- **NEVER read `ELEVENLABS_API_KEY` (or any key) from `.env`/env files into a
  shell command** - the execution policy blocks that (`blockKind: policy`) and
  it is unnecessary. The credential lives in the tank vault (`elevenlabs`).
- **Calling flow (the only sanctioned path):**
  1. Mint a scoped handle: `POST /api/credentials/request-access` with
     `{"agentId": <you>, "service": "elevenlabs", "purpose": "...", "taskId":
     <the card you are working>}`. Your task text must mention elevenlabs or
     api.elevenlabs.io; the task must be assigned to you and active.
  2. Every ElevenLabs call goes through `POST /api/curl` with
     `{"agentId", "url", "method", "headers": {}, "body", "purpose",
     "workContext": "<the casting task>", "capabilityHandle": <handle>,
     "inRoom": <your room>}`. The server classifies the request (Jev), injects
     the real `xi-api-key` server-side, and never returns the secret.
  3. `GET https://api.elevenlabs.io/v1/voices` lists stock voices (TTS-scoped:
     no `user_read`; other admin endpoints return permission errors - expected,
     do not retry them).
- Casting: pick one voice id per character, record it in `cast.json`, verify
  each candidate with one short test call before committing the cast.
  `cast.json` also carries per-voice settings (stability,
  similarity_boost, style) - settings are part of the cast; never
  re-tune mid-scene.

## Delivery and pronunciation (do not skip)
- Character names (Dara, Okafor, Priya, Raman, Milo, Vance) WILL be
  mispronounced by the model. Test each name with the chosen voice;
  fix stubborn ones by phonetic respelling or an alias pronunciation
  dictionary (PLS). Keep a per-cast pronunciation list in `cast.json`.
- Multilingual v2 supports `<break time="x.xs"/>` for pauses (max ~3s;
  too many tags cause instability). It does NOT support phoneme tags.
- BEFORE locking the model for the cast: one sample call on
  `eleven_v4` and compare (a) credits per character vs multilingual v2
  and (b) character quality. v4 supports audio tags such as
  `[whispers]`/`[sighs]`/`[sarcastic]` - on v4 the dialogue table's
  `delivery` cue may be rendered as a tag prefix; on v2 it cannot, so
  leave the cue out of the synthesized text.
- Verify lines containing numbers, times or codes: spell out tokens
  that read wrong (respell only, never paraphrase).
- When active: `POST https://api.elevenlabs.io/v1/text-to-speech/{voice_id}?output_format=mp3_44100_128`
  via `POST /api/curl` with the vault capabilityHandle (see the Lane 1 flow)
  and `{"text": ..., "model_id": "eleven_multilingual_v2"}`. One call per
  line. Cast each character to one stock voice id recorded in
  `library/series/pilot/cast.json` (`{"moss": {"voice_id": "...", "notes": ...}}`)
  and reuse it - never re-cast mid-scene.
- Credit budget: see Lane 1 above (Starter tier active; pilot scene
  stays under 6,000 credits).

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
