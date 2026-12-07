# Priya viseme shot s4-n28 - operator notes

- Of-record shot: `viseme-shot-s4n28-priya.mp4`, 640x480, 22 frames @ 12fps, 1.83s, CRF HIGH. md5 `a6feb81da0347da877fccc9ee1d41bb8`, 76872 bytes.
- Render provenance: `library/renders/lydia/20261207-044937-priya-s4-n28-lip-sync.mp4` (wrapper blender_render, 223.1s, samples 16, outcome ok; cited verbatim in the agent notes).
- Assets: `library/series/pilot/characters/priya/priya-rig.blend`, visemes key `line-s4-n28`, audio `library/audio/lydia/line-s4-n06.mp3` (paired at assembly; dialogue-audio.json is the mapping of record - the audio filename/line-id offset the agent flagged is expected, not a defect).
- Cue sequence (6): B D B B B X, amp 2.0, end X.
- Motion gate (full-frame adjacent PNG MAD): same-shape adjacent holds max 0.466. Articulation pairs: B->D 4.878, D->B 4.878, B->X 0.649. Dominant pairs ~10x above the flicker floor. PASS.
- Recipe of record: 640x480, 16 samples, 12fps, amp 2.0, one blender_render call (timeoutS 300).
- Agent provance notes: `library/series/pilot/shots/s4-n28-viseme-shot-notes.md` (lydia).
