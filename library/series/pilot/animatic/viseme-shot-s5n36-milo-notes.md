# Milo viseme shot s5-n36 - operator notes

- Of-record shot: `viseme-shot-s5n36-milo.mp4`, 640x480, 119 frames @ 12fps, ~9.92s, CRF HIGH. md5 `3b7e8f018db92bb550283a9a9958198b`, 358183 bytes.
- Render provenance: `library/renders/june/20261207-142716-milo-s5-n36-lip-sync.mp4` (samples 16, wrapper ok, of-record task-38904-lineage mint series-pilot-lipshot-s5n36-milo, agent june, task went to repairing mid-run per the usual heartbeat abandonment; card deleted after pickup).
- Mint history: first POST held ~30 min by the tier throttle (degraded-provider day), then minted and rendered. No redo needed.
- Assets: `library/series/pilot/characters/milo/milo-rig.blend`, visemes key `line-s5-n36`, audio `library/audio/ruth/line-s5-n06.mp3` (paired at assembly; dialogue-audio.json is the mapping of record). Line: "I will come in. Once. But I want it recorded that I think the office is a shared hallucination and I am attending the hallucination under protest."
- Recipe of record: 640x480, samples 16, 12fps, amp 2.0, single call, timeoutS 420.
- Cue sequence (26): D F B D F A D F D C B D B B C D D B C D D D B C C A X, amp 2.0, end X.
- Motion gate (full-frame adjacent PNG MAD): same-shape max 0.497 (floor). Articulation pairs: C->D 5.702, D->C 5.700, A->D 4.637, B->D 4.525, D->B 4.524, D->F 4.069, F->D 4.036, B->C 3.983, C->A 3.834, C->B 3.738, A->X 1.310. Near-identical pairs F->B 0.500 and F->A 0.630 are shape geometry, mirrors the reference family. Dominant pairs 7-11x above floor. PASS.
- Agent provance: no agent notes at shots/; operator note is provenance.
