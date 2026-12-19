import json

from tools import generate_schematic_village as gsv


def test_generate_writes_grid_and_doors(tmp_path):
    out = str(tmp_path)
    grid_path, doors_path, reachable = gsv.generate('testville', out)
    assert reachable > 0
    payload = json.load(open(grid_path))
    assert payload['cols'] == gsv.COLS and payload['rows'] == gsv.ROWS
    assert payload['cell'] == gsv.CELL
    assert len(payload['grid']) == gsv.ROWS
    doors = json.load(open(doors_path))
    assert set(doors) == {b[0] for b in gsv.BUILDINGS}


def test_grid_borders_walls_buildings_and_gate():
    grid = gsv.build_grid()
    # Border is wall except the north gate columns.
    assert all(grid[0][c] == 1 for c in range(gsv.COLS)
               if not (gsv.GATE['x'] // gsv.CELL <= c
                       <= (gsv.GATE['x'] + gsv.GATE['w'] - 1) // gsv.CELL))
    assert all(grid[gsv.ROWS - 1][c] == 1 for c in range(gsv.COLS))
    assert all(grid[r][0] == 1 and grid[r][gsv.COLS - 1] == 1
               for r in range(gsv.ROWS))
    # Building footprints are solid; door-gap cells on the faced wall are open.
    for _name, c0, c1, r0, r1, face, (gc0, gc1) in gsv.BUILDINGS:
        interior = grid[(r0 + r1) // 2][c0 + 1]
        assert interior == 1
        if face == 'S':
            assert all(grid[r1][c] == 0 for c in range(gc0, gc1 + 1))
        elif face == 'N':
            assert all(grid[r0][c] == 0 for c in range(gc0, gc1 + 1))
        else:
            assert all(grid[r][c0] == 0 for r in range(gc0, gc1 + 1))


def test_every_trigger_open_and_reachable():
    grid = gsv.build_grid()
    doors = gsv.triggers()
    # verify raises SystemExit listing problems when a trigger is blocked.
    assert gsv.verify(grid, doors) > 0


def test_render_ascii_marks_gate_spawn_and_buildings():
    grid = gsv.build_grid()
    doors = gsv.triggers()
    text = gsv.render_ascii(grid, doors)
    lines = text.split('\n')
    assert 'G' in lines[2]
    body = '\n'.join(lines[2:])
    assert 'S' in body  # spawn marker
    assert 'P' in body  # pressoffice trigger
