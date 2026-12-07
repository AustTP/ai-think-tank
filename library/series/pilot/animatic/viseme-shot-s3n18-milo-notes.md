# Milo viseme shot s3-n18 - operator notes

- Of-record shot: `viseme-shot-s3n18-milo.mp4`, 640x480, 38 frames @ 12fps, 3.09s, CRF HIGH. md5 `f7f7cdc6cfae1a77ccdbafee3f1e05c3`, 131951 bytes.
- Render provenance: `library/renders/stella/20261207-044930-milo-s3-n18-lip-sync.mp4` (wrapper blender_render, 285.8s, samples 16, outcome ok). Second agent take `20261207-045604-viseme-shot-s3n18-milo.mp4` was an auto-Fix-chain duplicate and was deleted.
- Assets: `library/series/pilot/characters/milo/milo-rig.blend`, visemes key `line-s3-n18`, audio `library/audio/maya/line-s3-n18.mp3` (audio is paired at assembly; audio filename need not match line id - `dialogue-audio.json` is the mapping of record).
- Cue sequence (10): B D D B C D C D A X, amp 2.0, end X.
- Motion gate (full-frame adjacent PNG MAD, 0-255): same-shape adjacent holds max 0.547 (encode-noise floor; the committed reference s4n30 measures 0.845 on the same method). Articulation pairs: B->D 4.522, C->D 5.694, D->C 5.694, D->A 4.939, D->B 4.506, B->C 3.747, A->X 1.307. All dominant pairs are 6-10x above the flicker floor. PASS.
- Recipe of record: 640x480, 16 samples, 12fps, amp 2.0, one blender_render call (timeoutS 300).
- Agent provance notes: `library/series/pilot/shots/s3-n18-viseme-shot-notes.md` (stella).
