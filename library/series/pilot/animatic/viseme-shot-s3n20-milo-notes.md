# Milo viseme shot s3-n20 - operator notes

- Of-record shot: `viseme-shot-s3n20-milo.mp4`, 640x480, 65 frames @ 12fps, ~5.42s, CRF HIGH. md5 `1ee1d2a522d20f26aacf17e88d66568a`.
- Render provenance: `library/renders/lydia/20261207-075240-milo-s3-n20-lip-sync.mp4` (samples 16, wrapper ok, first mint `series-pilot-lipshot-s3n20-milo`, no redo needed; card deleted after pickup).
- Assets: `library/series/pilot/characters/milo/milo-rig.blend`, visemes key `line-s3-n20`, audio `library/audio/maya/line-s3-n20.mp3` (paired at assembly; dialogue-audio.json is the mapping of record). Line: "I produced a heartbeat. I was on a call. You heard my heartbeat. I mentioned it."
- Recipe of record: 640x480, samples 16, 12fps, amp 2.0, single call, timeoutS 300.
- Cue sequence (17): D A D C D F C D B C C A C D A D X, amp 2.0, end X.
- Motion gate (full-frame adjacent PNG MAD): same-shape max 0.512 (floor). Articulation pairs: C->D 5.707, D->C 5.705, D->A 4.670, A->D 4.660, D->B 4.522, D->F 4.057, A->C 3.823, C->A 3.822, B->C 3.740, F->C 3.579, D->X 3.386. No near-identical shape pairs in this line; dominant pairs 6-11x above floor. PASS.
- Agent provance notes: agent wrote `library/series/pilot/shots/s3-n20-viseme-shot-notes.md`.
