> Operator directive 2026-12-04: the blockout-first approach applies to
> the ENTIRE set as well as characters, and the pilot deliverable is an
> ANIMATED animatic - staged shots with camera angles, pans, zooms and
> dollies. Paired with series-character-blockout.md and
> series-lip-sync-lane.md.

---
name: series-animatic-lane
description: Produce the animated blockout animatic for "The Last Three Badges" pilot - blockout sets and characters in one scene, camera moves per shot (static, pan, zoom, dolly, tracking), fast flat-shaded frame rendering, ffmpeg assembly with audio. Use when building the pilot animatic or any series previz.
license: MIT
metadata:
  author: operator
  version: "1.0.0"
---

# Series Animatic Lane (animated blockout previz)

## What the deliverable is
A cut of the pilot scene where everything is a blockout: proxy sets,
proxy characters, flat colors, real staging, real camera work and real
timing. It is the approval artifact for the look of the show BEFORE any
finalize modeling happens.

## Sets as blockouts
- Source of truth for geometry: `library/projects/last-three-badges-set-plan.md`
  (dimensions in metres per item; the script quotes for what must exist).
- Build each set from primitives (boxes/cylinders/planes) at the plan's
  dimensions. Reuse what already exists: the Dec-2 empty set builds may
  serve directly IF they are lightweight - keep whichever is cheaper to
  animate with; do not rebuild what exists without saying why.
- Color-code: one flat material per functional zone (floors, walls,
  props, the wall screen). The wall screen is a live plane - remote
  characters appear ON it.
- Name per `blender-scene-setup.md` conventions; one collection per set
  (`SET_Reception`, `SET_HRVideoRoom`, `SET_ComplianceCorner`,
  `SET_MilosHome`), all four in ONE .blend file so the pilot can cut
  between them in a single scene graph.

## Characters in the animatic
- Use the approved Pass-1 character blockouts (per
  `series-character-blockout.md`). No rigs needed for the animatic:
  pose by transform, cheat limbs, keep it readable. Milo exists only
  as the webcam-tile image on the wall screen (his blockout render,
  framed 16:9, as a texture plane).

## Camera work (the point of this lane)
Per shot from `library/series/pilot/shots.json` (cora's shot list -
camera_move field). Supported moves, all implemented in the shot script:
- `static` - fixed camera.
- `pan` - fixed position, yaw (and/or pitch) sweep over the shot duration.
- `zoom` - fixed position, focal length change (or slow dolly-in if
  marked "creep").
- `dolly` - position move along a straight path, optional look-at target.
- `track` - position move following a moving character (moves stay
  transform-keyed cheats at blockout stage).
Each shot script is bounded (<=8000 chars, same as the render lane).
Frame rate 24; blockout animatic may render at 12 fps with frame
doubling if CPU time becomes the bottleneck - SAY SO in the report if
you drop below 24.

## Rendering (fast, flat)
- Engine: Workbench or EEVEE solid/flat shading - NO Cycles for the
  animatic. Blockout look is the look.
- Resolution 1280x720. Frame range per shot =
  `duration_s * fps` from the shot list.
- Frames to `animatic/frames/<shot_id>/shot-####.png`, then:
  `ffmpeg -framerate 24 -i shot-%04d.png -c:v libx264 -pix_fmt yuv420p <shot_id>.mp4`
- One video per shot first; assemble the cut after audio exists:
  `ffmpeg -f concat -safe 0 -i shots.txt -i audio-track.wav -c:v copy -af loudnorm=I=-16:TP=-1.5 pilot-animatic.mp4`
  (scratch espeak audio is fine for the first cut; swap in ElevenLabs
  lines as they land.)

## Storage
- Everything under `library/series/pilot/animatic/` in the tank repo
  (scripts, shots.json bindings, reports) AND the finished cut pushed to
  the private repo `AustTP/tv-series-set-renders` under `animatic/`.

## Approval gates
1. Operator approves character blockout sheets (existing gate).
2. First assembled animatic cut is posted to the operator BEFORE
   investing in per-shot polish - staging and camera language get
   approved on the rough cut, then refined.
3. Finalize modeling only after both gates.

## Model-call note
Paid model calls now draw from a $100/month router pool (raised
2026-12-04) - plan work without artificial throttling, but keep the
usual bounded-task discipline.
