# Pilot viseme shots - render manifest (of-record)

One row per published viseme close-up. Per-shot provenance (gate pair lists,
task chains, mint history) lives in the untracked `ledger/` directory (local
operator ledger; not part of the public tree) and, where the agent wrote one,
in the sim library at `library/series/pilot/shots/<line>-viseme-shot-notes.md`.
Gate = full-frame adjacent PNG MAD (uniform gate, named-shot detailed notes in
`ledger/`).

Lane recipe (dialogue lip-sync lane, s2 onward): 640x480, 16 samples (10 for
s2-n07/s2-n08 by operator-approved deviation), 12fps, amp 2.0, single
blender_render call.

Precedent shots (s1-n01 v3, s4-n26, s4-n30) used the 1280x960 recipe.

| shot | char | frames | samples | cues | gate floor | gate | file md5 |
|---|---|---|---|---|---|---|---|
| s1n01-v3 | dara | 86 | 1280x960 recipe | ? | n/a (crop MAD) | PASS | `04523742f1da1b1318867eb051f96b1d` |
| s2n07 | priya | 169 | 10 | 23 | 0.435 | PASS | `247fb92559071a64762ebc4fa623e0a0` |
| s2n08 | priya | 134 | 10 | 33 | 0.414 | PASS | `80eb446cdda78fe16ee46fd9622a2145` |
| s2n09 | priya | 97 | 16 | 20 | 0.480 | PASS | `b81596d8d10154648addfbad57c97020` |
| s2n11 | priya | 35 | 16 | 8 | 0.016 | PASS | `09ad33d3a61059acc9c5e87dc18ed881` |
| s3n12 | milo | 120 | 16 | 30 | 0.502 | PASS | `18a89967d1e03f6e88bf638fc75646b7` |
| s3n14 | milo | 27 | 16 | 6 | 0.429 | PASS | `48b91b774181998248a4fc7830026c35` |
| s3n16 | milo | 26 | 16 | 8 | 0.540 | PASS | `a0c5dd57d74339642884e48be5dae530` |
| s3n17 | priya | 91 | 16 | 21 | 0.609 | PASS | `e66357bd3ccb686cf37a195b93898ce6` |
| s3n18 | milo | 38 | 16 | 10 | 0.470 | PASS | `f7f7cdc6cfae1a77ccdbafee3f1e05c3` |
| s3n19 | priya | 123 | 16 | 25 | 0.393 | PASS | `cdf776ef62593b5f908ebd976dcd0e58` |
| s3n20 | milo | 65 | 16 | 17 | 0.512 | PASS | `1ee1d2a522d20f26aacf17e88d66568a` |
| s3n21 | priya | 42 | 16 | 11 | 0.415 | PASS | `006f5030a8db0f8533fa8b46abd15abe` |
| s3n22 | milo | 27 | 16 | 8 | 0.410 | PASS | `b461e834cdb25ff090a7a8d804d846e8` |
| s4n26 | priya | 57 | 1280x960 recipe | ? | n/a (crop MAD) | PASS | `a49b7735ae9ceaef167c191512c1e8a4` |
| s4n28 | priya | 22 | 16 | 6 | 0.430 | PASS | `a6feb81da0347da877fccc9ee1d41bb8` |
| s4n30 | milo | 61 | 1280x960 recipe | ? | n/a (crop MAD) | PASS | `89f808994f13ed36bc9202289eab520e` |
| s5n32 | priya | 57 | 16 | 12 | 0.481 | PASS | `9f5e6539e8431fa4f0bf297fc868b600` |
| s5n34 | milo | 28 | 16 | 8 | 0.437 | PASS | `c4b884054f3c2517f252761194654275` |
| s5n35 | priya | 38 | 16 | 10 | 0.535 | PASS | `ebacddbda0319dfe3cd0518259f03891` |
| s5n36 | milo | 119 | 16 | 26 | 0.497 | PASS | `3b7e8f018db92bb550283a9a9958198b` |
| s5n38 | milo | 29 | 16 | 6 | 0.429 | PASS | `320a8af918dfb6376d61aa1ae32971f8` |
| s6n42 | priya | 31 | 16 | 7 | 0.440 | PASS | `55514be842c2007f8e11a79c018f7ca4` |
| s6n44 | priya | 76 | 16 | 19 | 0.450 | PASS | `9e3e50c6ee2e984d9802a772ca86f752` |
| s6n46 | priya | 31 | 16 | 6 | 0.421 | PASS | `e20c0032e915dfb07a3c02077326dbb7` |
| s7n52 | priya | 69 | 16 | 13 | 0.340 | PASS | `89fd7fed5318fde5f90a0f40d81b76d4` |
| s7n54 | milo | 41 | 16 | 10 | 0.448 | PASS | `96f358195013b8a7a39e92d64665d398` |
| s7n58 | priya | 19 | 16 | 6 | 0.650 | PASS | `884ad9968c030d92a3ca914280930f9f` |
| s8n61 | milo | 33 | 16 | 7 | 0.423 | PASS | `711428e907a613d4ee967dd0a41b7f35` |
| s8n63 | milo | 12 | 16 | 3 | 0.019 | PASS | `3d1e980e8d3f8950ef18a173d732ef2c` |

Lane complete: all 29 Milo Vance + Priya Raman dialogue lines published (2026-12-07).


All shots 12fps H264 CRF HIGH. Every of-record md5 above matches both the
`library/renders/<agent>/<run>.mp4` provenance file (digest-verified) and the
published `library/series/pilot/animatic/<shot>.mp4`.

## Pass-2c Dara lane extension

| line | char | frames | fps | res | gate floor (same) | articulate max | PASS | md5 |
|------|------|--------|-----|-----|-------------------|----------------|------|-----|
| s1-n02 | dara | 51 | 12 | 640x480 | 0.302 | 16.955 (A->C) | yes | 24819747314d5a39f24512ce6c4f73f3 |

Dara lane ongoing (of 24 lines); s1-n01 was of record before the lane
(complete already). Deviations per the approval record Pass-2c section.
| s1-n03 | dara | 46 | 12 | 640x480 | 0.304 | 16.920 (A->C) | yes | 74febdbd4e870496f951c18412d63c80 |
| s1-n04 | dara | 77 | 12 | 640x480 | 0.309 | 16.335 (D->B) | yes | 8208e14bd8578da0c1366f86de663ccb |
