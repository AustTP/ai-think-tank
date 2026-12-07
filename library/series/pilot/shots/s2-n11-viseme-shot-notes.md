## Priya S2-N11 Lip-Sync Shot Notes

**Render Output:** `/renders/lydia/20261207-073519-priya-s2-n11-lip-sync.mp4` (86141 bytes, 640x480)

**Character:** Priya
**Line ID:** line-s2-n11  
**Line Text:** "Do not thank me. I am merely the scoreboard."

**Assets Used:**
- Rig: `series/pilot/characters/priya/priya-rig.blend`
- Visemes: `visemes-batch.json` (key: line-s2-n11)
- Audio: `audio/ben/line-s2-n05-take2.mp3` (duration 2.9s)

**Render Spec:**
- Frames: 35
- FPS: 12 (2.9s duration)
- Resolution: 640x480
- Samples: 16
- Amplification: 2.0
- Engine: Cycles CPU
- Last viseme: X

**Blender Script Output:**
```
VISEME_OK frames=35 cues=8 amp=2.0 last=X
```

**Operator Gate Question:**
Is the mouth motion visibility at amplification 2.0 sufficient for clear lip-sync readability in the close-up shot, or should the amplification be adjusted for better visual clarity?

**Technical Notes:**
- Successfully loaded priya-rig.blend with verified head orientation (rotation identity)
- Confirmed 8 mouth cues from visemes file matching line duration
- Applied 2.0 amplification to shape keys A-H, idle state X
- Camera setup: target (0,-0.09,head_z), camera (0,-1.30,head_z+0.02), 85mm lens
- Single sun light at 50 degrees, energy 3.0
- Animation data verified with keyframes on all used shapes
- Render completed in ~110 seconds with 16 samples