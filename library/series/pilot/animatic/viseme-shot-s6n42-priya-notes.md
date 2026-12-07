# Priya viseme shot s6-n42 - operator notes

- Of-record shot: `viseme-shot-s6n42-priya.mp4`, 640x480, 31 frames @ 12fps, ~2.58s, CRF HIGH. md5 `55514be842c2007f8e11a79c018f7ca4`, 112678 bytes.
- Render provenance: `library/renders/ben/20261207-162242-priya-s6-n42-lip-sync.mp4` (samples 16, wrapper ok, 85.2s, of-record task-38904, agent ben, card `series-pilot-lipshot-r2-s6n42-priya` deleted after pickup).
- Mint history: the first card (series-pilot-lipshot-s6n42-priya) minted three hollow auto-closes (dev: "model call failed: openai/gpt-6-astra-flex is temporarily circuit-broken after rate limiting", tasks-38904/38925..38927 range, no render); re-minted r2 + fresh taskId; tier throttle released ~15 min later and ben rendered.
- Assets: `library/series/pilot/characters/priya/priya-rig.blend`, visemes key `line-s6-n42`, audio `library/audio/stella/line-s6-n42.mp3` (paired at assembly; dialogue-audio.json is the mapping of record). Line: "Gerald Fitch has a performance review?"
- Recipe of record: 640x480, samples 16, 12fps, amp 2.0, single call, timeoutS 300.
- Cue sequence (7): B B C D A C X, amp 2.0, end X.
- Motion gate (full-frame adjacent PNG MAD): same-shape max 0.440 (floor). Articulation pairs: C->D 6.255, D->A 4.910, A->C 3.501, B->C 3.443, C->X 3.361. Dominant pairs 7-14x above floor. PASS.
- Agent provance notes: agent wrote `library/series/pilot/shots/s6-n42-viseme-shot-notes.md` (verbatim wrapper result).
