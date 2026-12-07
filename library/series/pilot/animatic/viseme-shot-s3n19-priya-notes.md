# Priya viseme shot s3-n19 - operator notes

- Of-record shot: `viseme-shot-s3n19-priya.mp4`, 640x480, 123 frames @ 12fps, ~10.25s, CRF HIGH. md5 `cdf776ef62593b5f908ebd976dcd0e58`, 343404 bytes.
- Render provenance: `library/renders/lydia/20261207-074107-priya-s3-n19-lip-sync.mp4` (samples 16, wrapper ok, 423.7s inside timeoutS 660; of-record run task-38908; task-38907 blocked + fix chain task-38909 cancelled after pickup; card deleted).
- Assets: `library/series/pilot/characters/priya/priya-rig.blend`, visemes key `line-s3-n19`, audio `library/audio/maya/line-s3-n19.mp3` (paired at assembly; dialogue-audio.json is the mapping of record). Line: "The system doesn't accept passports. It accepts badge swipes, chair sensors and laptop heartbeats. You have produced zero of all three since the audit started."
- Recipe of record: 640x480, samples 16, 12fps, amp 2.0, single call, timeoutS 660.
- Cue sequence (25): B B B D A D D A B B B D C C C C A B C F B B B F B X, amp 2.0, end X.
- Motion gate (full-frame adjacent PNG MAD): same-shape max 0.393 (floor). Articulation pairs: D->C 6.262, D->A 5.122, A->D 4.921, B->D 4.869, C->A 3.478, B->C 3.439, C->F 3.373, B->X 0.643. Near-identical pairs A->B 0.068, B->F 0.295, F->B 0.313 are shape geometry, mirrors the reference family. Dominant pairs 8-16x above floor. PASS.
- Agent provance notes: agent wrote `library/series/pilot/shots/s3-n19-viseme-shot-notes.md` (verbatim wrapper result, 343404 bytes, 423.7s).
