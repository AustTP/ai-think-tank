# Priya viseme shot s2-n09 - operator notes

- Of-record shot: `viseme-shot-s2n09-priya.mp4`, 640x480, 97 frames @ 12fps, ~8.08s, CRF HIGH. md5 `b81596d8d10154648addfbad57c97020`, 328552 bytes.
- Render provenance: `library/renders/lydia/20261207-072640-priya-s2-n09-lip-sync.mp4` (samples 16, wrapper ok, first mint `series-pilot-lipshot-s2n09-priya`, no redo needed).
- Assets: `library/series/pilot/characters/priya/priya-rig.blend`, visemes key `line-s2-n09`, audio `library/audio/ben/line-s2-n03-take2.mp3` (paired at assembly; dialogue-audio.json is the mapping of record). Line: "And there goes Dara Okafor, 38 swipes this week, most in division. A workhorse. An athlete of attendance."
- Recipe of record: 640x480, samples 16, 12fps, amp 2.0, single call, timeoutS 540.
- Cue sequence (20): D B B B C B D B B F A D B D F D D C D X, amp 2.0, end X.
- Motion gate (full-frame adjacent PNG MAD): same-shape max 0.480 (floor). Articulation pairs: C->D 6.252, D->C 6.248, A->D 4.900, D->B 4.882, B->D 4.863, D->F 4.585, F->D 4.565, D->X 4.251, B->C 3.451, C->B 3.432. Near-identical pairs B->F 0.296 and F->A 0.352 are shape geometry, mirrors the reference and s2-n07/s2-n08. Dominant pairs 7-13x above floor. PASS.
- Agent provance notes: check `library/series/pilot/shots/s2-n09-viseme-shot-notes.md` if the chain wrote one; the operator note above is the of-record summary either way.
