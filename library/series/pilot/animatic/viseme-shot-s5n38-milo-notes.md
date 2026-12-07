# Milo viseme shot s5-n38 - operator notes

- Of-record shot: `viseme-shot-s5n38-milo.mp4`, 640x480, 29 frames @ 12fps, ~2.42s, CRF HIGH. md5 `320a8af918dfb6376d61aa1ae32971f8`.
- Render provenance: `library/renders/lydia/20261207-150642-milo-s5-n38-lip-sync.mp4` (samples 16, wrapper ok, of-record task-38904 mint series-pilot-lipshot-s5n38-milo, agent lydia, task-38904 blocked-after-render per the usual heartbeat abandonment; card deleted after pickup).
- Mint history: first POST held queued ~30+ min by the tier throttle (degraded-provider day), minted late morning pipeline, no redo needed.
- Assets: `library/series/pilot/characters/milo/milo-rig.blend`, visemes key `line-s5-n38`, audio `library/audio/ruth/line-s5-n08.mp3` (paired at assembly; dialogue-audio.json is the mapping of record). Line: "Also, is the fridge real?"
- Recipe of record: 640x480, samples 16, 12fps, amp 2.0, single call, timeoutS 300.
- Cue sequence (6): F D B B C X, amp 2.0, end X.
- Motion gate (full-frame adjacent PNG MAD): same-shape max 0.429 (floor). Articulation pairs: D->B 4.510, F->D 4.040, B->C 3.751, C->X 3.291. No near-identical shape pairs in this line; dominant pairs 7-10x above floor. PASS.
- Agent provance notes: agent wrote `library/series/pilot/shots/s5-n38-viseme-shot-notes.md`.
