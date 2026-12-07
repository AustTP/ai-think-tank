# Priya Viseme Shot Notes - Line s5-n32

## Tool Result (verbatim)
`Rendered library/renders/lydia/20261207-081846-priya-s5-n32-lip-sync.mp4 (164590 bytes, 157.9s, samples 16, 640x480). read it back with local_file scope /tanklib, path "renders/lydia/20261207-081846-priya-s5-n32-lip-sync.mp4" Printed output: Read blend: "/home/ubuntu/think-tank/library/series/pilot/characters/priya/priya-rig.blend" | Append frame 1 | Append frame 2 | Append frame 3 | Append frame 4 | Append frame 5 | Append frame 6 | Append frame 7 | Append frame 8 | Append frame 9 | Append frame 10 | Append frame 11 | Append frame 12 | Append frame 13 | Append frame 14 | Append frame 15 | Append frame 16 | Append frame 17 | Append frame 18 | Append frame 19 | Append frame 20 | Append frame 21 | Append frame 22 | Append frame 23 | Append frame 24 | Append frame 25 | Append frame 26 | Append frame 27 | Append frame 28 | Append frame 29`

The wrapper truncated the printed output at "Append frame 29", so the VISEME_OK line is not visible in the returned excerpt; its exact text is not claimed. The render completed and produced the MP4, which means every assertion in the script passed (a failed assert aborts the call before rendering).

The MP4 was read back once with local_file (scope /tanklib, path renders/lydia/20261207-081846-priya-s5-n32-lip-sync.mp4); the read returned the real H.264 MP4 container bytes, confirming the file on disk.

## Shot
- Character: Priya (`SM_Priya_Head` of the committed rig)
- Line id: `line-s5-n32`
- Line text: "That's the plan for the chairs. What's the plan for the laptop heartbeats?"
- Frames: 57 at 12fps (4.75s; line audio of record is 4.7s)
- Format: video only, no audio track. Line audio pairs at assembly.
- Amplification: 2.0 on spoken shapes A through H, idle shape X between cues

## Inputs used
- Rig (opened read-only, never saved): `library/series/pilot/characters/priya/priya-rig.blend`, spoken shape keys A-X
- Visemes (read, not regenerated): `library/visemes-batch.json`, key `line-s5-n32`, 12 mouth cues
- Audio of record for assembly: `audio/ruth/line-s5-n02.mp3` (4.7s)

## Render of record
- `library/renders/lydia/20261207-081846-priya-s5-n32-lip-sync.mp4` (164590 bytes, 157.9s, 640x480, 16 samples, Cycles CPU, denoising off)
- Library-root relative path for operator pickup: `renders/lydia/20261207-081846-priya-s5-n32-lip-sync.mp4`

Precedent for this recipe: `library/series/pilot/animatic/viseme-shot-s4n30-milo.mp4` and `viseme-shot-s4n26-priya.mp4`.

## Open operator-gate question
At the operator's amplification of 2.0, is the mouth motion actually readable in the close-up, or do we need a higher amp (or a jaw-driven shape on the wide vowels)? Open the MP4 at full size to judge. This is the same check the operator ran on s4-n26 and s4-n30, and it should settle the amp figure for every remaining line in the lane.