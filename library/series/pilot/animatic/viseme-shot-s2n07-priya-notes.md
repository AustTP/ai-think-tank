# Priya viseme shot s2-n07 - operator notes

- Of-record shot: `viseme-shot-s2n07-priya.mp4`, 640x480, 169 frames @ 12fps, 14.06s, CRF HIGH. md5 `247fb92559071a64762ebc4fa623e0a0`, 533448 bytes.
- Render provenance: `library/renders/lydia/20261207-065325-priya-s2-n07-lip-sync.mp4` (samples 10, wrapper ok). The task-38897..38900 chain: two hollow completions (task-38896/38898) happened under the pre-deviation card mismatch (card said samples 10 / timeout 900; the approval record then said 16 / 600; the agent correctly refused to render until the record matched); the record was amended and the r3 mint rendered.
- Assets: `library/series/pilot/characters/priya/priya-rig.blend`, visemes key `line-s2-n07`, audio `library/audio/ben/line-s2-n01-take2.mp3` (paired at assembly; dialogue-audio.json is the mapping of record).
- Recipe DEVIATION (operator-approved, see approval record): samples 10 instead of 16 for this line; all other recipe constants unchanged (640x480, 12fps, amp 2.0, single call, timeoutS 600).
- Cue sequence (23): B A B B A B B F D B A B C C C B B D D A B C X, amp 2.0, end X.
- Motion gate (full-frame adjacent PNG MAD): same-shape max 0.435 (floor). Articulation pairs: D->B 5.009, B->D 4.916, D->A 4.961, F->D 4.628, C->X 3.350, C->B 3.464, B->C 3.477; A<->B 0.062 and B->F 0.299 are near-identical pairs (shape geometry, mirrors the reference). Dominant pairs 8-11x above floor. PASS.
- Agent provance notes: the successful chain wrote none at shots/ (no s2-n07 file found); archive note library/archive/1796626757821-spike-task-38899.md (+the two refusal notes) document the chain.
