> Operator directive 2026-12-04: characters are designed Blender-blockout
> first. No drawn character sheets. This doc sits before
> series-lip-sync-lane.md in the pipeline.

---
name: series-character-blockout
description: Design characters for "The Last Three Badges" as rough Blender blockouts (proxy meshes at real-world scale, turnaround renders, color-block palettes) with an operator approval gate, then finalize to rigged glTF with viseme shape keys. Use before any series character modeling or HeyGen avatar selection.
license: MIT
metadata:
  author: operator
  version: "1.0.0"
---

# Character Blockout (The Last Three Badges)

## Cast (source: library/projects/2026-it-crowd-concepts.md, concept 1)
- **Dara Okafor** - facilities/IT hybrid. Hoards good desks and spare
  monitors. Gives video tours of the empty floor like a nature documentary.
- **Milo Vance** - remote, never in the office. Wants proof the office is
  real. Appears only through the wall screen / webcam tile.
- **Priya Raman** - compliance lead. Weaponizes badge data. Announces
  attendance stats like a sports commentator.

Script source of truth: `library/projects/last-three-badges-pilot-draft.md`.
The retired weather-station transcript is NOT a source.

## Pass 1: blockout (this is the design)
For each character, one `.blend` with a proxy mesh built from primitives
(capsules, boxes, cones) at real-world scale - check `ob.dimensions`
against the scale table in `blender-scene-setup.md` (adult human 1.7-1.8 m).
No sculpting, no detail. The blockout IS the design artifact:

1. **Proportions**: height, head-to-body ratio, build, posture (Dara
   carries gear; Priya stands square; Milo is framed as a seated webcam
   tile - model him seated, waist-up presentation).
2. **Wardrobe volume**: one box/shape per garment layer (shirt, jacket,
   badge lanyard for office pair; headphones + blanket for Milo).
3. **Palette**: color-block materials, one flat color per garment, chosen
   so the three characters read distinctly in a wide shot (contrast in
   hue AND value; Milo's palette lives only inside screens - bias it
   cooler).
4. **Naming**: follow `blender-scene-setup.md` conventions (CH_Dara,
   body parts, garment objects) so the finalize pass can rework it.

## Renders (the approval sheet)
From each blockout, render and store in `library/series/pilot/characters/<name>/`:
- turnaround: front, 3/4, side (neutral camera, even light, beauty lane
  settings; note: the blender_render wrapper forces Cycles CPU with
  denoising OFF -- no OIDN in the Ubuntu build, see
  library/skills/blender-scene-setup.md);
- key poses: standing, seated, one gesture tied to their "bit" (Dara
  holding a monitor, Priya mid-announcement, Milo on his chair);
- Milo additionally: 1920x1080 webcam-tile framing test.
Renders go to the private repo `AustTP/tv-series-set-renders`
(`blockouts/` folder) AND stay in the tank library.

## Design note
A short `design-note.md` per character: 3-6 lines mapping each visual
choice to a script line or concept trait. If a choice is not backed by
the script or the concept doc, flag it instead of inventing it.

## Approval gate
Post the turnaround renders to the operator (telegram note) and WAIT.
Do not start the finalize pass before the operator approves silhouette
and palette.

## Pass 2: finalize (only after approval)
Replace proxies with real mesh, add the rig and the A-X viseme shape
keys exactly per `series-lip-sync-lane.md`, run the `blender-asset-qa`
gate, export `character.glb` + `shapes.json`, then re-render the same
turnaround set as a before/after for the operator.

## HeyGen note (close-up lane only)
HeyGen's stock avatars are photoreal humans; they will not match the
blockout style. Select candidates for the comparison test using the
blockout sheet (age/build/wardrobe match) - the blockout note is the
casting sheet for that lane.

## Verification packet requirements (2026-12-04 review loop)
The 12:57 reviews sent Pass 1 back on verification, not on the mesh.
Every blockout packet must let a reviewer verify WITHOUT a browser:

- Write the three turnaround views as static text artifacts in the
  packet (SVG files or a plain-text projection table), generated from
  the OBJ by a committed script. A `review-views.html` that loads the
  data with `file://` fetches is NOT verifiable - reviewers' probes
  refuse file-scheme links.
- Include `verify_blockout.py` in the packet: it reads the OBJ, prints
  vertex/face counts, and regenerates the three views deterministically.
  Reviewers run it; matching output is the verification.
- Keep `index.html` listing every artifact with byte counts + SHA-256,
  but never make it the only path to the data.
