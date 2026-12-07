# Priya viseme shot s2-n08 - operator notes

- Of-record shot: `viseme-shot-s2n08-priya.mp4`, 640x480, 134 frames @ 12fps, ~11.17s, CRF HIGH. md5 `80eb446cdda78fe16ee46fd9622a2145`, 457860 bytes.
- Render provenance: `library/renders/lydia/20261207-071405-priya-s2-n08-lip-sync.mp4` (samples 10, wrapper ok). Mint history: the r2 standing card hollow-completed (agent plan step failed latently during provider instability; task closed silently, no render), re-minted as r3 (`series-pilot-lipshot-r3-s2n08-priya`; of-record task-38902, cancelled after pickup with fix chain task-38903) which rendered. Lingering working chains (38902/38903) cancelled; card deleted.
- Assets: `library/series/pilot/characters/priya/priya-rig.blend`, visemes key `line-s2-n08`, audio `library/audio/ben/line-s2-n02-take2.mp3` (paired at assembly; dialogue-audio.json is the mapping of record).
- Recipe DEVIATION (operator-approved, see approval record): samples 10 instead of 16 for this line; all other recipe constants unchanged (640x480, 12fps, amp 2.0, single call, timeoutS 600).
- Cue sequence (33): B A D B F C A A C B B D B D D B B A B C B C D D B A F D A C B A X, amp 2.0, end X.
- Motion gate (full-frame adjacent PNG MAD): same-shape max 0.414 (floor). Articulation pairs: C->D 6.314, A->D 4.968, D->A 4.959, B->D 4.924, D->B 4.905, F->D 4.632, A->C 3.684, C->A 3.498, C->B 3.461, B->C 3.443, F->C 3.418, A->X 0.711. Near-identical pairs A<->B 0.065 (max 0.160) and A->F 0.351 / B->F 0.307 are shape geometry, mirrors the reference and s2-n07. Dominant pairs 8-15x above floor. PASS.
- Agent provance notes: the successful chain wrote none at shots/ (no s2-n08 file found); task-38902 agent heartbeat was abandoned at ~293s of wrapper-wait before the render completed at ~403s.
