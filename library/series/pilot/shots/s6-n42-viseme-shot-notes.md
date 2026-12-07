# s6-n42 viseme close-up notes (Priya, PILOT lip-sync lane, redo 2)

## Tool result (as retained)

The render call returned this text. The retained copy stops at "Append frame 29", so the tail is missing. I did not re-run the render to recover it (the card forbids re-issuing the call).

"Rendered library/renders/ben/20261207-162242-priya-s6-n42-lip-sync.mp4 (112678 bytes, 85.2s, samples 16, 640x480). read it back with local_file scope /tanklib, path "renders/ben/20261207-162242-priya-s6-n42-lip-sync.mp4" Printed output: Read blend: "/home/ubuntu/think-tank/library/series/pilot/characters/priya/priya-rig.blend" | Append frame 1 | Append frame 2 | Append frame 3 | Append frame 4 | Append frame 5 | Append frame 6 | Append frame 7 | Append frame 8 | Append frame 9 | Append frame 10 | Append frame 11 | Append frame 12 | Append frame 13 | Append frame 14 | Append frame 15 | Append frame 16 | Append frame 17 | Append frame 18 | Append frame 19 | Append frame 20 | Append frame 21 | Append frame 22 | Append frame 23 | Append frame 24 | Append frame 25 | Append frame 26 | Append frame 27 | Append frame 28 | Append frame 29"

Not retained: the frame 30-31 appends and the VISEME_OK print line. The script's assert-passed line is therefore unverified in this card. The render result itself reports success.

## Shot
- Character: Priya (rig object SM_Priya_Head)
- Line id: line-s6-n42
- Line text: "Gerald Fitch has a performance review?"
- Rig (read-only, not saved): library/series/pilot/characters/priya/priya-rig.blend
- Visemes: library/visemes-batch.json, key 'line-s6-n42' (not regenerated; espeak-ng not run)
- Audio of record (pairs at assembly; shot is video-only): audio/stella/line-s6-n42.mp3 (2.56 s)
- Frames: 31 at 12 fps (about 2.58 s)
- Resolution 640x480, Cycles CPU, 16 samples, denoising off, amplitude 2.0

## Output
- MP4: library/renders/ben/20261207-162242-priya-s6-n42-lip-sync.mp4
- Size: 112678 bytes (from the render result)
- Existence: confirmed by local_file list, scope /tanklib, path renders/ben. The file body was not read.

## Open operator-gate question
At amplification 2.0, is mouth motion visible and readable in the close-up, or does the shape-key swing overshoot the lips? Operator to judge from the MP4.