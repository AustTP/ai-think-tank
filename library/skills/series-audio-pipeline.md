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

## Lane 2 status (2026-12-05): DONE - 65/65 lines synthesized
- `library/series/pilot/dialogue-audio.json` is the audio-complete table of
  record: 65 rows, every row carries `audio` (Library-relative MP3 path) +
  `duration_s` (CBR-derived: bytes/16000 at 128 kbps). Total speech 305.8s.
- Produced by the tank itself: 8 parallel scene cards (taskType spike,
  approvedTools elevenlabs_tts + write_library_file) wrote per-scene
  fragments under `library/series/pilot/audio-tables/`; the fragments merged
  into the full table (operator-completed after two merge attempts hit
  provider timeout + card budget limits -- the merge is deterministic).
- Raw MP3s live under `library/audio/<agent>/line-s<scene>-n<NN>.mp3`;
  production copies with clean names (`s01-n01-dara.mp3` + manifest.json)
  are in the tv-series-set-renders repo under series/pilot/audio/.
- elevenlabs_tts is now IDEMPOTENT by outputName: the same name returns the
  same file with no second billing (retries and card re-fires are free); a
  deliberate re-take changes the name (-take2).
- `order` in dialogue.json is a GLOBAL running counter 1..65, NOT per-scene.
  Scene cards that numbered files per-scene (s8-n01 vs s8-n60) were stitched
  positionally with a character+line content cross-check; future batch
  cards should use the GLOBAL order in outputNames.

## Lane 1: ElevenLabs (final voices) - OPERATOR APPROVED, curated tools
- OPERATOR PRE-APPROVAL of record (2026-12-05): the pilot is authorized to
  spend up to **6,000 ElevenLabs credits total** (casting tests + per-line
  synthesis). Subscription: Starter tier, 40,000-credit monthly quota
  (23 used as of 2026-12-05). **Do not ask the player for spend approval**;
  asking has wasted four casting cards.
- **NEVER read `ELEVENLABS_API_KEY` (or any key) from `.env`/env files into a
  shell command** - the execution policy blocks that (`blockKind: policy`) and
  it is unnecessary. The credential lives in the tank vault (`elevenlabs`)
  and is injected server-side.
- **Calling flow (the only sanctioned path - the curated tools):** the
  executor tool surface now has dedicated tools, wired into the spike lane
  (2026-12-05). Do NOT use `POST /api/credentials/request-access` or
  `POST /api/curl` with handles: agents cannot reach those endpoints from the
  executor surface, and every card that tried failed (v2-v6).
  1. `elevenlabs_subscription` - real credit position before and after a batch.
  2. `elevenlabs_list_voices` - the real catalog (voice_id, name, category,
     labels); never invent a voice_id.
  3. `elevenlabs_tts` - one MP3 per call, filed under `library/audio/<you>/`,
     path returned. voice_id + text (2,000-char cap) + outputName +
     optional voiceSettings/previousText/nextText. Metered 1 credit/char.
- Casting: DONE (2026-12-05, casting v11 -- real run, card task-38668).
  `library/series/pilot/cast.json` is the cast of record: Dara Okafor =
  `Xb7hH8MSUJpSbSDYk0k2` (Alice, clear engaging educator), Milo Vance =
  `TX3LPaxmHKxFdv7VOQHJ` (Liam, energetic creator), Priya Raman =
  `XrExE9yKIg1WjnnlVkGX` (Matilda, professional), Barbara = `SAz9YHcvj6GT2YYXdXww`
  (River, relaxed neutral). All four samples are in `library/audio/ruth/`
  ( audible-verified, multilingual v2, default settings, 0.7/0.5 stability/
  similarity recorded in cast.json). Never re-cast mid-scene; cast.json
  carries the pronunciation plan (Dara Okafor DAH-rah oh-KAH-for, Priya
  Raman PREE-yah RAH-mahn, Milo Vance MY-lo VANCE, Barbara BAR-bra).
- Deliverable paths: a task with a NAMED deliverable path writes it with the
  `write_library_file` tool (added 2026-12-05; commit-tier, pre-approved via
  the card's approvedTools). write_spike_report only saves the task report
  under archive/ -- casting v11's verified cast.json stranded there until
  the tool existed. approvedTools must list the EXACT tool names.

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
- When active: one `elevenlabs_tts` call per line with the cast's voice_id
  and `{"text": ..., "modelId": "eleven_multilingual_v2"}` (default model).
  Cast each character to one stock voice id recorded in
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
