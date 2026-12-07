# Milo viseme shot s3-n16 - operator notes

- Of-record shot: `viseme-shot-s3n16-milo.mp4`, 640x480, 26 frames @ 12fps, 2.14s, CRF HIGH. md5 `a0c5dd57d74339642884e48be5dae530`, 81348 bytes.
- Render provenance: `library/renders/ruth/20261207-044937-milo-s3-n16-lip-sync.mp4` (wrapper blender_render, action_log 795053, 245.5s, bytes 81348, outcome ok). The agent run (task-38878) hit its per-task budget ceiling after the render, before writing its notes; wrapper result above is the provenance of record.
- Assets: `library/series/pilot/characters/milo/milo-rig.blend`, visemes key `line-s3-n16`, audio `library/audio/maya/line-s3-n16.mp3` (paired at assembly).
- Cue sequence (8): B F D B B F B X, amp 2.0, end X.
- Motion gate (full-frame adjacent PNG MAD): same-shape adjacent holds max 0.411. Articulation pairs: D->B 4.529, F->D 4.049, B->X 1.170, B->F 0.496, F->B 0.497. B<->F is a near-identical shape pair at amp 2.0 (mirrors the committed reference's A->B 0.006); the strongest pairs are 10x above floor. PASS.
- Recipe of record: 640x480, 16 samples, 12fps, amp 2.0, one blender_render call (timeoutS 300).
- Agent provance notes: none (budget ceiling); single auto-Fix chain was cancelled before any duplicate spit (task-38883 cancelled).
