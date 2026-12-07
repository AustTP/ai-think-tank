# Milo viseme shot s3-n12 - operator notes

- Of-record shot: `viseme-shot-s3n12-milo.mp4`, 640x480, 120 frames @ 12fps, 9.95s, CRF HIGH. md5 `18a89967d1e03f6e88bf638fc75646b7`, 324924 bytes.
- Render provenance: `library/renders/lydia/20261207-062707-milo-s3-n12-lip-sync.mp4` (wrapper blender_render, 402.8s, samples 16, 640x480; the agent run was abandoned on its heartbeat mid-wait and the wrapper subprocess completed the render anyway; the fix chain was cancelled, no duplicate takes were produced beyond this one).
- Assets: `library/series/pilot/characters/milo/milo-rig.blend`, visemes key `line-s3-n12`, audio `library/audio/maya/line-s3-n12.mp3` (paired at assembly).
- Cue sequence (30): A F B D F D C C B D B B A B C D C B A B B B A B B D B B C X, amp 2.0, end X.
- Motion gate (full-frame adjacent PNG MAD): same-shape max 0.502 (floor). Articulation pairs: C->D 5.692, D->C 5.703, D->B 4.528, B->D 4.513, D->F 4.041, F->D 4.048, B->C 3.743, C->B 3.851, C->X 3.287; A<->B 0.142 and F->B 0.498 are near-identical pairs (shape geometry; the committed reference shows the same behaviour). Dominant pairs 6-11x above floor. PASS.
- Recipe of record: 640x480, 16 samples, 12fps, amp 2.0, one blender_render call (timeoutS 600; solo serial mint).
- The earlier agent provance notes at shots/s3-n12-viseme-shot-notes.md were rewritten by the successful run asking for operator verification (the tool output compressor hid its VISEME_OK line); the operator gate above is the verification of record.
- Standing-card lifecycle lesson: the scheduler consumed this card's occurrence on the FIRST start tick even though the queued card never landed (empty workQueue, dedup-twin on the cancelled-but-unreaped task-38889). Re-declaring under the same taskId cannot recover; fresh taskId + a changed card name (dedup twin is title-keyed) re-queues.
