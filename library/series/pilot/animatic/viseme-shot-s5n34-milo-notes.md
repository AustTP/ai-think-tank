# Milo viseme shot s5-n34 - operator notes

- Of-record shot: `viseme-shot-s5n34-milo.mp4`, 640x480, 28 frames @ 12fps, ~2.33s, CRF HIGH. md5 `c4b884054f3c2517f252761194654275`, 96710 bytes.
- Render provenance: `library/renders/lydia/20261207-130500-milo-s5-n34-lip-sync.mp4` (samples 16, wrapper ok; of-record task-38922/38904 lineage muddled by a mid-flight village restart, see below).
- Mint history: the original mint died to `HTTP 402 Payment Required` on the model pool (ruth tasks-38918..38921 auto-closed, no render). A village server restarted mid-recovery and re-registered the standing cards; the re-registered r2 card minted a run whose of-record task-39004 landed as blocked-after-render for lydia (cancelled after pickup; all s5-n34 standing cards deleted).
- Assets: `library/series/pilot/characters/milo/milo-rig.blend`, visemes key `line-s5-n34`, audio `library/audio/ruth/line-s5-n04.mp3` (paired at assembly; dialogue-audio.json is the mapping of record). Line: "My heartbeat is the problem, isn't it."
- Recipe of record: 640x480, samples 16, 12fps, amp 2.0, single call, timeoutS 300.
- Cue sequence (8): A C D B A D D X, amp 2.0, end X.
- Motion gate (full-frame adjacent PNG MAD): same-shape max 0.437 (floor). Articulation pairs: C->D 5.711, A->D 4.666, D->B 4.526, A->C 3.841, D->X 3.375. Near-identical pair B->A 0.147 is shape geometry (A<->B family). Dominant pairs 7-13x above floor. PASS.
- Agent provance: no agent notes at shots/; operator note is provenance.
