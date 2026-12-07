# Priya viseme shot s3-n17 - operator notes

- Of-record shot: `viseme-shot-s3n17-priya.mp4`, 640x480, 91 frames @ 12fps, 7.58s, CRF HIGH. md5 `e66357bd3ccb686cf37a195b93898ce6`, 282971 bytes.
- Render provenance: `library/renders/ruth/20261207-054103-priya-s3-n17-lip-sync.mp4` (wrapper blender_render, 328.8s, samples 16, outcome ok; delivered by the system's auto-Fix chain for task-38892 after the first attempt hit its 480s wrapper timeout).
- Assets: `library/series/pilot/characters/priya/priya-rig.blend`, visemes key `line-s3-n17`, audio `library/audio/maya/line-s3-n17.mp3` (paired at assembly).
- Cue sequence (21): A B B D D D D C D A F D A B A A B D B C X, amp 2.0, end X.
- Motion gate (full-frame adjacent PNG MAD): same-shape max 0.609 (floor). Articulation pairs: C->D 6.276, D->C 6.251, D->A 4.940, B->D 4.871, D->B 4.866, F->D 4.610, B->C 3.458, C->X 3.345, A->F 0.358, A<->B 0.066-0.067 (near-identical pair; matches the committed reference's A->B 0.006 - shape geometry, not a defect). All dominant pairs are 5-10x above floor. PASS.
- Recipe of record: 640x480, 16 samples, 12fps, amp 2.0, one blender_render call. Batch-3 lesson: two concurrent fix-runs each blew its own wrapper timeout (420s/480s) under mutual contention; serial single-card minting is the rule from here on, wrapper timeout 600s for the long lines.
- Agent provance notes: none (the chain closed itself before writing; duplicated stubs and probe artifacts by lydia/ruth deleted; auto-retry Fix chains cancelled at 38891/38893).
