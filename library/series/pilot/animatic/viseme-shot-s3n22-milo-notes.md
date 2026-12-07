# Milo viseme shot s3-n22 - operator notes

- Of-record shot: `viseme-shot-s3n22-milo.mp4`, 640x480, 27 frames @ 12fps, ~2.25s, CRF HIGH. md5 `b461e834cdb25ff090a7a8d804d846e8`, 80361 bytes.
- Render provenance: `library/renders/lydia/20261207-081218-milo-s3-n22-lip-sync.mp4` (samples 16, wrapper ok, of-record task-38914 from card `series-pilot-lipshot-r2-s3n22-milo`; card deleted after pickup).
- Mint history: the first mint (task-38912) hollow-completed: lydia's three blender_render attempts were cut off at the token limit / malformed (no render happened); she filed HAROL-117 (dante fix chain task-38913 closed it) per contract v2. Re-minted fresh taskId + (redo 2) suffix.
- Assets: `library/series/pilot/characters/milo/milo-rig.blend`, visemes key `line-s3-n22`, audio `library/audio/maya/line-s3-n22.mp3` (paired at assembly; dialogue-audio.json is the mapping of record). Line: "The chair sensors did not hear my heart."
- Recipe of record: 640x480, samples 16, 12fps, amp 2.0, single call, timeoutS 300.
- Cue sequence (8): B B B B C A C X, amp 2.0, end X.
- Motion gate (full-frame adjacent PNG MAD): same-shape max 0.410 (floor). Articulation pairs: A->C 3.833, C->A 3.832, B->C 3.746, C->X 3.284. Dominant pairs ~8-9x above floor. PASS.
- Agent provance notes: agent wrote `library/series/pilot/shots/s3-n22-viseme-shot-notes.md`; refusal note `library/archive/1796630713601-spike-task-38912.md` documents the failed first mint.
