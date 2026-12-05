#!/usr/bin/env python3
"""Regenerate Dara's terminal-readable OBJ turnarounds and file manifest."""
from __future__ import annotations

import argparse
from hashlib import sha256
from math import isfinite
from pathlib import Path

WIDTH = 81
HEIGHT = 41
VIEWS = (
    ("front.txt", "Front", 1.0, 0.0),
    ("three-quarter.txt", "Three-quarter", 0.7071067812, 0.7071067812),
    ("side.txt", "Side", 0.0, 1.0),
)


def read_obj(path: Path) -> tuple[list[tuple[float, ...]], list[list[int]]]:
    """Read geometric vertices and polygon faces, including relative indices."""
    vertices: list[tuple[float, ...]] = []
    faces: list[list[int]] = []
    with path.open(encoding="utf-8") as source:
        for number, line in enumerate(source, 1):
            fields = line.partition("#")[0].split()
            if not fields:
                continue
            try:
                if fields[0] == "v":
                    point = tuple(float(value) for value in fields[1:4])
                    if len(point) != 3 or not all(map(isfinite, point)):
                        raise ValueError("expected three finite coordinates")
                    vertices.append(point)
                elif fields[0] == "f":
                    face = []
                    for field in fields[1:]:
                        index = int(field.split("/", 1)[0])
                        if index == 0 or index < -len(vertices):
                            raise ValueError("invalid vertex index")
                        face.append(index - 1 if index > 0
                                    else len(vertices) + index)
                    if len(face) < 3:
                        raise ValueError("face needs at least three vertices")
                    faces.append(face)
            except ValueError as error:
                raise ValueError(f"OBJ line {number}: {error}") from error
    if not vertices or not faces:
        raise ValueError("OBJ must contain vertices and faces")
    if any(index >= len(vertices) for face in faces for index in face):
        raise ValueError("face refers to a missing vertex")
    return vertices, faces


def wireframe(
    points: list[tuple[float, float]], faces: list[list[int]], scale: float,
) -> str:
    """Draw projected polygon edges on a fixed terminal grid."""
    left = min(x for x, _ in points)
    right = max(x for x, _ in points)
    top = max(y for _, y in points)
    bottom = min(y for _, y in points)
    mid_x = left + (right - left) / 2
    mid_y = bottom + (top - bottom) / 2
    pixels = [
        (round((WIDTH - 1) / 2 + (x - mid_x) * scale * 2),
         round((HEIGHT - 1) / 2 - (y - mid_y) * scale))
        for x, y in points
    ]
    grid = [[" "] * WIDTH for _ in range(HEIGHT)]
    for face in faces:
        for start, end in zip(face, face[1:] + face[:1]):
            x, y = pixels[start]
            end_x, end_y = pixels[end]
            dx, dy = end_x - x, end_y - y
            steps = max(1, abs(dx), abs(dy))
            for step in range(steps + 1):
                col = x + round(dx * step / steps)
                row = y + round(dy * step / steps)
                grid[row][col] = "#"
    border = "+" + "-" * WIDTH + "+"
    return "\n".join(
        [border, *("|" + "".join(row) + "|" for row in grid), border]
    )


def write_views(folder: Path, up: str) -> None:
    """Project one mesh at three angles using a common scale."""
    vertices, faces = read_obj(folder / "dara-okafor.obj")
    if up == "auto":
        spans = [max(axis) - min(axis) for axis in zip(*vertices)]
        up = "z" if spans[2] >= spans[1] else "y"
    vertical, depth = (2, 1) if up == "z" else (1, 2)
    projections = [
        [(v[0] * cosine + v[depth] * sine, v[vertical])
         for v in vertices]
        for _, _, cosine, sine in VIEWS
    ]
    height = max(v[vertical] for v in vertices) - min(
        v[vertical] for v in vertices
    )
    width = max(
        max(x for x, _ in points) - min(x for x, _ in points)
        for points in projections
    )
    scale = (HEIGHT - 3) / max(height, width, 1e-12)
    counts = f"Vertices: {len(vertices)} | Faces: {len(faces)}"
    for (name, label, _, _), points in zip(VIEWS, projections):
        text = (
            f"Dara Okafor — {label}\n{counts}\n"
            f"{up.upper()} up; orthographic polygon edges (no occlusion).\n"
            f"{wireframe(points, faces, scale)}\n"
        )
        (folder / name).write_bytes(text.encode("utf-8"))
    print(counts)


def write_index(folder: Path) -> None:
    """List each payload file by the size and digest of its exact bytes."""
    names = (
        "README.md", "dara-okafor.obj", "verify_blockout.py",
        *(view[0] for view in VIEWS),
    )
    rows = []
    for name in names:
        data = (folder / name).read_bytes()
        rows.append(
            f'<tr><th scope="row"><a href="{name}">{name}</a></th>'
            f"<td>{len(data)}</td><td><code>{sha256(data).hexdigest()}"
            "</code></td></tr>"
        )
    html = [
        "<!doctype html>",
        '<html lang="en"><meta charset="utf-8">',
        "<title>Dara Okafor — Pass 1 verification packet</title>",
        "<h1>Dara Okafor — Pass 1 verification packet</h1>",
        "<p>Open the text views directly or see README.md to regenerate.",
        "This manifest omits its own size and digest.</p>",
        "<table>",
        "<thead><tr><th scope=\"col\">File</th><th scope=\"col\">Bytes</th>"
        "<th scope=\"col\">SHA-256</th></tr></thead>",
        "<tbody>",
        *rows,
        "</tbody></table></html>",
    ]
    (folder / "index.html").write_bytes(("\n".join(html) + "\n").encode())


def main(argv: list[str] | None = None) -> int:
    """Run the verifier against a directory containing the packet inputs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packet", type=Path, default=Path(__file__).parent)
    parser.add_argument("--up", choices=("auto", "y", "z"), default="auto")
    args = parser.parse_args(argv)
    try:
        write_views(args.packet, args.up)
        write_index(args.packet)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Cannot verify packet: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
