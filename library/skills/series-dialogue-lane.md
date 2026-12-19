# Dialogue table lane (The Last Three Badges pilot)

Premise: approved — see `series-premise-approved.md`. Script of record:
`library/projects/last-three-badges-pilot-draft.md`. Weather Station is
retired; do not write decision records.

## Deliverable

`library/series/pilot/dialogue.json` — one JSON array, every spoken line
of the pilot in script order. Each element:

```json
{
  "scene": 1,
  "order": 1,
  "character": "Milo",
  "line": "(verbatim text from the script draft)",
  "delivery_notes": "deadpan, slight shrug",
  "pause_after_s": 0.4
}
```

Rules:
- Lines are **verbatim** from the script draft. No paraphrase, no
  invented lines, no merging two speakers into one.
- Keep parenthetical stage directions out of `line` (they go in
  `delivery_notes` when they describe voice).
- `delivery_notes`: voice direction for the ElevenLabs lane (see
  `series-audio-pipeline.md`): tone, pace, emphasis.
- `pause_after_s`: 0.2-0.6 default; larger only where the script has a
  beat. This feeds the lip-sync/audio timing.
- Include narration/VO lines with `"character": "NARRATOR"` if the
  draft has any.

## Mechanics

1. Work inside the card's workspace repo. `mkdir -p library/series/pilot`.
2. Write `library/series/pilot/dialogue.json` there (from the workspace
   root). Validate with
   `python3 -c "import json;json.load(open('library/series/pilot/dialogue.json'))"`.
3. `git add library/series/pilot/dialogue.json && git commit`. A card
   that publishes no staged change is refused as an empty change.
4. Publish the same file into the shared Library with the library_write
   tool at path `library/series/pilot/dialogue.json`. The workspace
   commit alone strands the file in the sandbox clone: reviewers and
   the completion gate read the Library copy (2026-12-04 review loop,
   tasks 38470/38471). If the file already exists in the Library and is
   unchanged, cite the Library path in the card note instead of
   re-running the lane; an empty second pass is a failure, not a pass.
5. The JSON is the deliverable — not a `.md` summary, status file, or
   decision record.
6. Library note at `library/series/pilot/status-dialogue-table.md`
   (path + line count + any script ambiguities resolved). Cite it as
   the card's report.

Downstream consumers: `cast.json` voices key characters by name exactly
as spelled in the draft; the lip-sync lane splits WAVs per line using
`order`.
