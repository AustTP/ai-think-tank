# Milo viseme shot s3-n14 - operator notes

- Of-record shot: `viseme-shot-s3n14-milo.mp4`, 640x480, 27 frames @ 12fps, 2.25s, CRF HIGH. md5 `48b91b774181998248a4fc7830026c35`, 99203 bytes.
- Render provenance: `library/renders/stella/20261207-052337-milo-s3-n14-lip-sync.mp4` (wrapper blender_render, 90.6s, samples 16, outcome ok; task-38886 done).
- Assets: `library/series/pilot/characters/milo/milo-rig.blend`, visemes key `line-s3-n14`, audio `library/audio/maya/line-s3-n14.mp3` (paired at assembly).
- Cue sequence (6): F C C D C X, amp 2.0, end X.
- Motion gate (full-frame adjacent PNG MAD): same-shape max 0.429 (floor). Articulation pairs: C->D 5.690, D->C 5.687, F->C 3.586, C->X 3.288. All 8-13x above floor. PASS.
- Recipe of record: 640x480, 16 samples, 12fps, amp 2.0, one blender_render call (timeoutS 300).
- Concurrency lesson (batch 2): three concurrent renders inflated solo estimates; the two long cards (s3-n12 120f, s3-n17 91f) blew their 300s wrapper cap and produced 48-byte stubs - runs cancelled, stubs deleted, re-minted at 600s. Timeout rule going forward: ceil(solo estimate x 2.5 / 60) x 60, clamp [300, 900].
- Agent provance notes: `library/series/pilot/shots/s3-n14-viseme-shot-notes.md` (stella).
