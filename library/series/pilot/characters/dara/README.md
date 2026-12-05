# Dara Okafor — Pass 1 blockout verification

The Last Three Badges. This packet checks the existing Pass 1 geometry; it
does not revise the mesh or claim palette, materials, or pose approval.
The included `dara-okafor.obj` is a byte-for-byte copy of the adjacent
original Pass 1 OBJ in the repository.

## Inspect and reproduce without a browser

Open `front.txt`, `three-quarter.txt`, and `side.txt` in a monospace text
viewer. `#` marks a projected polygon edge; hidden edges are not removed.
From a writable copy of the packet, run `python3 verify_blockout.py`.
It prints the vertex and polygon-face counts and overwrites the three text
views and `index.html`. To check reproducibility without overwriting your
reference copy, run the script in a second copy and compare the four
generated files byte-for-byte with the originals.

All three views share an orthographic scale. The verifier uses the OBJ X
axis for front-view horizontal and rotates through 45° to 90° toward the
depth axis. It chooses Y or Z as up by the larger span (Z on ties) and
prints the selected axis in every view. These are axis-based labels, not
a claim about camera metadata in the OBJ. Use the default axis selection
to reproduce the supplied views.

`index.html` lists the byte size and SHA-256 of each payload file. It
uses no JavaScript and excludes itself from its digest listing. Use
`wc -c FILE` and `sha256sum FILE` to check entries from a terminal.
No Blender, browser, or third-party Python package is needed.
