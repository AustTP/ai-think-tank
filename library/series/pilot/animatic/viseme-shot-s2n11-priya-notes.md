# Priya viseme shot s2-n11 - operator notes

- Of-record shot: `viseme-shot-s2n11-priya.mp4`, 640x480, 35 frames @ 12fps, ~2.92s, CRF HIGH. md5 `09ad33d3a61059acc9c5e87dc18ed881`, 86141 bytes.
- Render provenance: `library/renders/lydia/20261207-073519-priya-s2-n11-lip-sync.mp4` (samples 16, wrapper ok, first mint `series-pilot-lipshot-s2n11-priya`, no redo needed).
- Assets: `library/series/pilot/characters/priya/priya-rig.blend`, visemes key `line-s2-n11`, audio `library/audio/ben/line-s2-n05-take2.mp3` (paired at assembly; dialogue-audio.json is the mapping of record). Line: "Do not thank me. I am merely the scoreboard."
- Recipe of record: 640x480, samples 16, 12fps, amp 2.0, single call, timeoutS 300.
- Cue sequence (8): B B A D A B B X, amp 2.0, end X.
- Motion gate (full-frame adjacent PNG MAD): same-shape max 0.016 (floor). Articulation pairs: D->A 4.928, A->D 4.931, B->X 1.051; near-identical A<->B 0.066/0.067 is shape geometry, mirrors the reference family. Dominant pairs ~300x above floor. PASS.
- Agent provance notes: agent wrote `library/series/pilot/shots/s2-n11-viseme-shot-notes.md` (full tool result, VISEME_OK frames=35 cues=8, ~110s render).
