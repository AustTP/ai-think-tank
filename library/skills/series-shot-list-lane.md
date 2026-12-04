# Shot list lane (The Last Three Badges pilot)

Premise: approved — see `series-premise-approved.md`. Script of record:
`library/projects/last-three-badges-pilot-draft.md`. Weather Station is
retired; do not write decision records.

## Deliverable

`library/series/pilot/shots.json` — one JSON array of ordered shots for
the whole pilot (cold open through the badge gag). 12 to 24 shots. Each
element:

```json
{
  "id": "S01",
  "scene": 1,
  "beat": "short label of the script beat this shot serves",
  "shot_size": "wide | medium | closeup",
  "camera": {"move": "static | pan | tilt | push_in | pull_out | track",
             "direction": "left | right | up | down | forward | back",
             "notes": "one line on why this camera choice"},
  "duration_s": 6.0,
  "characters": ["Milo", "Dara"]
}
```

Rules:
- Every shot maps to a concrete script beat from the draft. No invented
  scenes, no filler shots.
- Camera moves are modest: static holds, pans, push-ins are the pilot's
  language (IT-Crowd-style staging). One camera move per shot.
- `duration_s` sums to roughly the pilot's runtime budget; aim for 8-14
  s per shot in the animatic.

## Mechanics

1. Work inside the card's workspace repo. `mkdir -p library/series/pilot`.
2. Write `library/series/pilot/shots.json` there (from the workspace
   root). Validating `python3 -c "import json;json.load(open('library/series/pilot/shots.json'))"`
   is part of the work.
3. `git add library/series/pilot/shots.json && git commit`. A card that
   publishes no staged change is refused as an empty change.
4. Publish the same file into the shared Library with the library_write
   tool at path `library/series/pilot/shots.json`. The workspace commit
   alone strands the file in the sandbox clone: reviewers and the
   completion gate read the Library copy (2026-12-04 review loop). If
   the file already exists in the Library and is unchanged, cite the
   Library path in the card note instead of re-running the lane; an
   empty second pass is a failure, not a pass.
5. Do not deliver a `.md` decision record, status note, or prose file as
   the deliverable — the JSON is the deliverable.
6. Library note at `library/series/pilot/status-shot-list.md` (path +
   shot count + any script ambiguities you resolved). Cite it as the
   card's report.

The animatic lane binds per-shot renders to `shots.json` ids, so the ids
must be stable.
