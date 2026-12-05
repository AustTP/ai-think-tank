> Research pass 2026-12-04 (operator), sources: ElevenLabs docs, HeyGen
> developer docs, Rhubarb 1.14 README (local). Fold these into practice;
> do not re-research before a pipeline decision.

---
name: series-lessons-learned
description: External lessons for the series pipeline - ElevenLabs delivery/pronunciation rules, HeyGen v3 lipsync endpoint (v1/v2 sunset), Rhubarb accuracy tips, animatic-to-production discipline. Read alongside the four series-*.md lane docs.
license: MIT
metadata:
  author: operator
  version: "1.0.0"
---

# Series Pipeline Lessons Learned

## ElevenLabs (elevenlabs.io/docs, fetched 2026-12-04)
- **Pronunciation of names is the top failure mode.** Multilingual v2 does
  NOT support phoneme tags. For character names (Dara, Okafor, Priya,
  Raman, Milo, Vance) build a per-cast pronunciation list in `cast.json`
  and either upload a PLS pronunciation dictionary (alias or phoneme
  lexemes) or respell stubborn names phonetically. Test each name with
  the chosen voice before batch synthesis.
- **Pause control differs by model.** Multilingual v2 supports
  `<break time="x.xs"/>` (up to ~3s; too many tags cause instability -
  artifacts, speed-ups). Eleven v3/v4 do NOT support break tags: use
  ellipses, punctuation and text structure instead.
- **eleven_v4 is the current best model** for delivery control: audio
  tags (`[whispers]`, `[sighs]`, `[laughs]`, `[sarcastic]`), emphasis via
  capitalization, multi-speaker dialogue. It can follow tags even when
  the voice was not trained on that delivery, though results are better
  when the delivery exists in the voice's data. BEFORE switching the
  cast to v4: one sample call, compare credits-per-character against
  multilingual v2 (v4 may cost more credits), and compare character.
  If v4 is adopted, the dialogue table's `delivery` cue can be rendered
  as an audio tag prefix - on v2 it cannot, so leave delivery out of
  the synthesized text.
- **Voice settings are part of the cast.** stability, similarity_boost
  and style live per-voice in `cast.json`; speed 0.7-1.2 (extremes
  degrade quality). Do not re-tune mid-scene.
- **Text normalization:** numbers, dates, phone numbers and URLs are
  read oddly by smaller models; multilingual v2 generalizes well but
  verify lines containing badge codes or timestamps, and spell out
  tokens that read wrong (respell, never paraphrase).
- **Distinct library voices per character** is the endorsed multi-speaker
  pattern - matches the cast.json design already in place.
- Professional Voice Clones underperform on v3; use v4 if a PVC is ever
  needed.

## HeyGen (developers.heygen.com, fetched 2026-12-04)
- **v1/v2 endpoints passed their sunset 2026-10-31** and are being
  removed. All tank HeyGen calls must be v3.
- **The lip-sync problem has a direct endpoint:** `POST /v3/lipsyncs`
  with `{video: {type: asset_id|url}, audio: {type: asset_id|url},
  mode: "speed"|"precision"}` - bring your own video and audio, the
  engine redraws the mouth. Poll `GET /v3/lipsyncs/{id}`
  (pending -> running -> completed|failed); `video_url` is presigned on
  completion. This is the exact "video file + voiceover" use case.
- **Upload, don't host:** the set repo is PRIVATE, so renders cannot be
  fetched from a public URL. Upload via `POST /v3/assets` and pass
  `asset_id`. (Public raw URLs from a private repo will 400
  `download_failed`.)
- Useful options: partial lipsync via `start_time`/`end_time`,
  `keep_the_same_format`, `fps_mode: "cfr"`, `callback_url` webhooks,
  batches for many shots. `enable_dynamic_duration` defaults true -
  output length follows the audio.
- Speed mode = drafts; **Precision mode = final quality**. Iterate in
  speed, render the comparison shot in precision.
- Respect `Retry-After` on 429; back off, never retry-spam.
- HeyGen Avatar 6 (`POST /v3/models/avatars`): photo + audio -> talking
  video. HeyGen Video 1 (`POST /v3/models/videos`): prompt/image ->
  video WITH sound, including cartoon/mascot characters - the stylized
  path if we ever want generated inserts.

## Rhubarb 1.14 (local README, upstream)
- **Always pass `--dialog <script file>`** with the verbatim line text.
  Recognition prefers words/phrases from the dialog file, which
  produces far more reliable cues even when the audio deviates slightly.
  Our lane already has the text - pass it.
- `extendedShapes` defaults to `GHX`. G = closed variant of talking
  mouths, H = long "L" (needs a visible tongue - pointless if the head
  angle never shows it), X = relaxed idle. Decide per character whether
  the art style can express G/X distinctly; if not, restrict
  extendedShapes rather than modeling duplicates.
- `--machineReadable` emits JSON status on stderr (start/progress/
  success/failure) - use it for batch scripts instead of parsing prose.
- The last TSV cue is always a closed mouth at the recording's end.
- Preston Blair shape names exist only as an export mapping for
  OpenToonz - stick to the alphabetical A-X names everywhere else.

## Animatic-to-production discipline
- The animatic locks TIMING, STAGING and SEQUENCE ORDER; the rough-cut
  review locks CAMERA LANGUAGE. Polish before approval is wasted work -
  the lane docs encode this as gates for exactly this reason.
- Keep 24 fps target; 12 fps with frame doubling is acceptable for
  blockout animatics if CPU-bound (document the drop).

## Standing-task cards route by taskType (2026-12-05)
- queue_work defaults every card to taskType 'code' -> the coding sandbox
  (shell loop, no curated tools, no library_write, key-reading policy
  blocked). SEVEN casting cards (v1-v7) died there before anyone looked at
  the router.
- Fix (commit 3f44ab8): a standing-task declaration may now carry
  `taskType`; the tick passes it through. Declare tool-deliverable work with
  `taskType: 'spike'` so the card reaches the spike tool loop.
- Corollary: any card whose deliverable is a Library file written by a
  curated tool (not code in a repo) must NOT be taskType 'code'. The
  executor surface and the lane routing are coupled - check both.

## Deliverable paths strand in archive/ without a generic write (2026-12-05)
- The spike toolbelt had search_library + read_library_file, but its only
  write was write_spike_report -- PATH-PINNED to archive/<ts>-spike-<id>.md.
  Casting v11 produced a verified cast.json and could only file it as the
  task's archive report; the completion contract (library/series/pilot/
  cast.json) read as missed.
- Fix (commit 08d16d4): `write_library_file` tool on the spike surface,
  commit-tier, riding /api/library/file (ACL + redaction + provenance stay
  server-side), with a read-back verification guard against false 200s.
  Cards with named deliverables should list it in approvedTools.
- Corollary: approvedTools must list the EXACT tool names; a near-miss name
  ('library_write' vs 'write_library_file') is a silent no-op, and the model
  improvises instead.

## Standing-task deletes do not survive restarts (2026-12-05)
- DELETE /api/standing-tasks/{id} returns ok, but a later restart resurrected
  v8/v10 from a stale state snapshot and they re-fired (dedup guards mostly
  caught the mints; the churn still burned card slots + tokens).
- Working rule: delete standing declarations AFTER any restart, and re-verify
  the list is empty post-restart before declaring anything new.

## Batch-synthesis cards: split by scene (2026-12-05)
- One card cannot run 65 tool calls: the spike loop caps at 50 iterations
  and the standard $0.60 model budget exhausts first. Eight per-scene cards
  (approvedTools: elevenlabs_tts + write_library_file) ran in parallel
  across agents and finished in ~20 minutes.
- Idempotency by stable outputName makes re-fires free (elevenlabs_tts
  reuses the file, no second bill) - commit d090e01 turned the tool
  description's old promise into code after observing re-billing on retries.
- Deterministic data merges (fragment -> full table) are poor spike cards:
  read-heavy, budget-hungry, and both attempts died (model timeout, budget
  gate). Do them operator-side or as a tiny script, not as a spike.
- dialogue.json's `order` is a global counter 1..65; per-scene file naming
  by agents (s8-n01) vs global (s7-n50) must be stitched by
  position + content cross-check. Next batch should pin global order
  numbering in the card text.
