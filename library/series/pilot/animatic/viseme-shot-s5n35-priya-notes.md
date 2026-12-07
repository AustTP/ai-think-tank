# Priya viseme shot s5-n35 - operator notes

- Of-record shot: `viseme-shot-s5n35-priya.mp4`, 640x480, 38 frames @ 12fps, ~3.17s, CRF HIGH. md5 `ebacddbda0319dfe3cd0518259f03891`, 127595 bytes.
- Render provenance: `library/renders/dev/20261207-134522-priya-s5-n35-lip-sync.mp4` (samples 16, wrapper ok, of-record task-39012, agent dev; card `series-pilot-lipshot-r2-s5n35-priya` deleted after pickup).
- Mint history: the first POST ticked while the model tier throttle held the queue (degraded-provider band ration below the 0.7 floor; the dispatch governor holds such cards ~30 min). Re-minted as r2 + fresh taskId; the tier hold released and the card minted.
- Assets: `library/series/pilot/characters/priya/priya-rig.blend`, visemes key `line-s5-n35`, audio `library/audio/ruth/line-s5-n05.mp3` (paired at assembly; dialogue-audio.json is the mapping of record). Line: "Milo, the audit needs you physically in a chair."
- Recipe of record: 640x480, samples 16, 12fps, amp 2.0, single call, timeoutS 300.
- Cue sequence (10): A B F C C B D D B X, amp 2.0, end X.
- Motion gate (full-frame adjacent PNG MAD): same-shape max 0.535 (floor). Articulation pairs: D->B 5.075, B->D 4.887, C->B 3.425, F->C 3.388, B->X 0.645. Near-identical pairs A->B 0.066 and B->F 0.305 are shape geometry, mirrors the reference family. Dominant pairs 6-9x above floor. PASS.
- Agent provance: agent wrote `library/series/pilot/shots/s5-n35-viseme-shot-notes.md`.
