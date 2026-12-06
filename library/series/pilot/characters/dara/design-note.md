# Dara Okafor - Pass 1 blockout design note

Written operator-side 2026-12-06 to record what the in-library packet
verifiably holds. This file was missing from the packet (the 12-04 review
loop stored the full design rationale with the render sheets in the
operator's private renders repo, `AustTP/tv-series-set-renders`,
`blockouts/`); it does not revise any packet file.

## Verifiable in this packet

- Real-world scale: the blockout mesh is an adult at 1.80 m
  (`dara-okafor.obj`; the rig copy measures 0.641 x 0.295 x 1.800 m in the
  headless probe of `dara-rig.blend`).
- Geometry: primitives-only proxy mesh, 160 vertices / 120 faces per the
  committed verifier, posture and garment layers carried in the silhouette.
- The packet's README deliberately claims NO palette, material, or pose
  approval: `verify_blockout.py` regenerates the three text views and
  prints vertex/face counts; matching output is the verification.

## Character traits (source: library/projects/2026-it-crowd-concepts.md,
concept 1; script: library/projects/last-three-badges-pilot-draft.md)

- Facilities/IT hybrid. Hoards good desks and spare monitors.
- Gives video tours of the empty floor like a nature documentary.
- Carries gear; wardrobe layers read as a work vest/jacket over a shirt.

## Palette provenance

Dara's approved blockout palette (warm office scheme) lives in the
operator's private renders repo with the approval sheet; the library
packet carries no material colors, and nothing here claims them. Any new
character palette must contrast Dara in hue AND value; the operator gate
checks the three blockout sheets side by side, so cross-palette contrast
is verified at the gate, not inferred here.
