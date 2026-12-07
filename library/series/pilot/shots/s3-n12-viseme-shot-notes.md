# s3-n12 viseme shot notes (Milo, close-up)

## Status
Render completed and the MP4 exists. The script's VISEME_OK line did not appear in the printed output, so the script's final assertion-pass message is unconfirmed. Treat the shot as unverified until the operator checks it.

## Verbatim blender_render result (truncated by the tool output compressor, as returned)
Rendered library/renders/lydia/20261207-062707-milo-s3-n12-lip-sync.mp4 (324924 bytes, 402.8s, samples 16, 640x480). read it back with local_file scope /tanklib, path "renders/lydia/20261207-062707-milo-s3-n12-lip-sync.mp4" Printed output: Read blend: "/home/ubuntu/think-tank/library/series/pilot/characters/milo/milo-rig.blend" | Append frame 1 | Append frame 2 | Append frame 3 | Append frame 4 | Append frame 5 | Append frame 6 | Append frame 7 | Append frame 8 | Append frame 9 | Append frame 10 | Append frame 11 | Append frame 12 | Append frame 13 | Append frame 14 | Append frame 15 | Append

The printed output shows "Append" lines through frame 29 in the returned text. Later lines, including VISEME_OK, were compressed out of the result I received.

## Character and line
- Character: milo
- Line id: line-s3-n12
- Line text: "Before we start: I want it on the record that I still don't believe this office exists. You send me photos. Photos can be generated. Dara, is the fridge real?"

## Inputs
- Rig: library/series/pilot/characters/milo/milo-rig.blend (opened read-only; the script does not save it)
- Visemes: library/visemes-batch.json, key line-s3-n12 (30 cues, not regenerated)
- Audio: audio/maya/line-s3-n12.mp3 (9.95 s). Video only; audio pairs at assembly.

## Output
- MP4: library/renders/lydia/20261207-062707-milo-s3-n12-lip-sync.mp4 (324924 bytes)
- Frames: 120 at 12 fps (1 to 120), 640x480, 16 samples, Cycles CPU, denoising off
- Amplification: 2.0

## Open operator-gate question
At amplification 2.0, is mouth motion visible in the close-up? Confirm by watching the MP4 before the shot goes to assembly.