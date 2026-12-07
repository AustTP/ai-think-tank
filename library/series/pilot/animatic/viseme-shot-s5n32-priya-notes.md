# Priya viseme shot s5-n32 - operator notes

- Of-record shot: `viseme-shot-s5n32-priya.mp4`, 640x480, 57 frames @ 12fps, ~4.75s, CRF HIGH. md5 `9f5e6539e8431fa4f0bf297fc868b600`.
- Render provenance: `library/renders/lydia/20261207-081846-priya-s5-n32-lip-sync.mp4` (samples 16, wrapper ok, first mint `series-pilot-lipshot-s5n32-priya`, no redo needed; card deleted after pickup).
- Assets: `library/series/pilot/characters/priya/priya-rig.blend`, visemes key `line-s5-n32`, audio `library/audio/ruth/line-s5-n02.mp3` (paired at assembly; dialogue-audio.json is the mapping of record). Line: "That's the plan for the chairs. What's the plan for the laptop heartbeats?"
- Recipe of record: 640x480, samples 16, 12fps, amp 2.0, single call, timeoutS 300.
- Cue sequence (12): B B A B B F B A B C C X, amp 2.0, end X.
- Motion gate (full-frame adjacent PNG MAD): same-shape max 0.481 (floor). Articulation pairs: B->C 3.447, C->X 3.317 (this line's schedule has no D cues). Near-identical pairs A<->B 0.066/0.067 and B<->F 0.294/0.297 are shape geometry, mirrors the reference family. Dominant pairs 7x above floor. PASS.
- Agent provance notes: agent wrote `library/series/pilot/shots/s5-n32-viseme-shot-notes.md`.
