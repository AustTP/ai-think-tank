#!/usr/bin/env python3
"""Phoneme-to-viseme timeline for the series lip-sync lane.

Reads espeak-ng IPA phonemes (or text, shelling out to espeak-ng itself)
and emits Rhubarb-compatible mouthCues JSON with A-X shape values, scaled
to the real audio duration. The mapping is the Hanna-Barbera six-plus-
three approximation documented in library/skills/series-lip-sync-lane.md;
tune it against render QA, not theory.

    python3 phonemes_to_visemes.py --duration 4.12 \
        --phonemes "$(espeak-ng -x 'Hello there.' 2>/dev/null)" --out v.json
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys

# IPA-ish first glyphs espeak-ng emits -> Rhubarb mouth shape.
# B = slightly open/teeth near (sibilants + f/v), C = open/teeth together,
# D = open/teeth apart (plain vowels), E/F = rounded (E slightly, F full).
_MAP = {
    "m": "A", "b": "A", "p": "A",                                  # lips together
    "s": "B", "z": "B", "S": "B", "Z": "B", "t": "B", "d": "B",
    "f": "B", "v": "B", "T": "B", "D": "B", "tS": "B", "dZ": "B", "k": "B", "g": "B",
    "a": "D", "A": "D", "e": "D", "E": "D", "i": "D", "I": "D", "y": "D",
    "@": "C", "3": "C", "V": "C", "2": "C", "9": "C",
    "o": "F", "O": "F", "u": "F", "U": "F", "w": "F", "W": "F",
}
_PAUSES = {"_", "|", "||", ".!?"}


def _token_shape(tok: str) -> str:
    for glyph in sorted(_MAP, key=len, reverse=True):
        if tok.startswith(glyph):
            return _MAP[glyph]
    return "C"


def _text_to_phonemes(text: str) -> str:
    out = subprocess.run(["espeak-ng", "-x", text], capture_output=True,
                         text=True, timeout=30)
    return out.stdout.strip()


def build(phonemes: str, duration: float) -> dict:
    toks = [t for t in phonemes.split() if t]
    if not toks:
        return {"metadata": {"duration": duration}, "mouthCues": []}
    # Equal share of the duration per phoneme token; two rests per word
    # gap so closed-mouth cues land between words.
    slots = len(toks) + max(0, phonemes.count("  ") + len(toks) - 1)
    step = duration / max(1, slots)
    cues, t = [], 0.0
    prev = "X"
    for tok in toks:
        shape = "X" if tok in _PAUSES else _token_shape(tok)
        cues.append({"start": round(t, 3), "end": round(t + step, 3), "value": shape})
        t += step
        prev = shape
    # Tail: any unassigned remainder relaxes to the idle shape so a line
    # always ends with the mouth at rest -- the 2026-12-05 live finding was
    # that the previous tail held the last spoken shape open for the whole
    # remainder (stemming looks idle ≠ mouth idle).
    if t < duration:
        cues.append({"start": round(t, 3), "end": round(duration, 3), "value": "X"})
    return {"metadata": {"duration": duration}, "mouthCues": cues}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phonemes", help="espeak-ng -x output; overrides --text")
    ap.add_argument("--text", help="line text; converted via espeak-ng -x")
    ap.add_argument("--duration", type=float, required=True,
                    help="real audio duration in seconds (ffprobe)")
    ap.add_argument("--out", required=True, help="output visemes JSON path")
    args = ap.parse_args()
    phon = args.phonemes if args.phonemes else (
        _text_to_phonemes(args.text) if args.text else "")
    if not phon:
        print("no phonemes available", file=sys.stderr)
        return 2
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(build(phon, args.duration), f, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
