from hashlib import sha256
from pathlib import Path
W = 81
H = 41
VIEWS = (('front.txt', 'Front', 1.0, 0.0),
         ('three-quarter.txt', 'Three-quarter', 0.7071067812, 0.7071067812),
         ('side.txt', 'Side', 0.0, 1.0))


def read_obj(path):
    vs = []
    fs = []
    for line in open(path):
        f = line.partition('#')[0].split()
        if not f:
            continue
        if f[0] == 'v':
            vs.append(tuple(float(x) for x in f[1:4]))
        elif f[0] == 'f':
            fs.append([int(t.split('/', 1)[0]) - 1 for t in f[1:]])
    if not vs or not fs:
        raise ValueError('OBJ must contain vertices and faces')
    return vs, fs


def views(vs):
    vert, dep = 1, 2
    projs = [[(v[0] * co + v[dep] * si, v[vert]) for v in vs]
             for _, _, co, si in VIEWS]
    hspan = max(v[vert] for v in vs) - min(v[vert] for v in vs)
    wspan = max(max(x for x, _ in p) - min(x for x, _ in p) for p in projs)
    scale = (H - 3) / max(hspan, wspan, 1e-12)
    return projs, scale


def wireframe(pts, fs, scale):
    lox = min(x for x, _ in pts)
    hix = max(x for x, _ in pts)
    loy = min(y for _, y in pts)
    hiy = max(y for _, y in pts)
    px = [(round((W - 1) / 2 + (x - (lox + hix) / 2) * scale * 2),
           round((H - 1) / 2 - (y - (loy + hiy) / 2) * scale))
          for x, y in pts]
    grid = [[' '] * W for _ in range(H)]
    for face in fs:
        for a, b in zip(face, face[1:] + face[:1]):
            x0, y0 = px[a]
            x1, y1 = px[b]
            steps = max(1, abs(x1 - x0), abs(y1 - y0))
            for s in range(steps + 1):
                grid[y0 + round((y1 - y0) * s / steps)][
                    x0 + round((x1 - x0) * s / steps)] = '#'
    return grid


def main():
    here = Path(__file__).resolve().parent
    vs, fs = read_obj(here / 'priya-raman.obj')
    projs, scale = views(vs)
    counts = 'Vertices: %d | Faces: %d' % (len(vs), len(fs))
    for (name, label, _, _), pts in zip(VIEWS, projs):
        grid = wireframe(pts, fs, scale)
        lines = ['Priya Raman - %s' % label, counts,
                 'Y up; orthographic polygon edges (no occlusion).',
                 '+' + '-' * W + '+']
        lines += ['|' + ''.join(row) + '|' for row in grid]
        lines.append('+' + '-' * W + '+')
        (here / name).write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print(counts)


if __name__ == '__main__':
    main()
