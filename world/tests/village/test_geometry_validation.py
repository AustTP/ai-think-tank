"""Geometry cross-validation (panel finding 2026-12-10): collision_grid.json
and door_triggers.json load independently, and a door rect that lands entirely
on blocked cells silently strands every agent routed to that room. These tests
pin sim._validate_geometry: clean geometry passes, an all-walled door and a
malformed/missing rect are reported, and the main village's real geometry is
clean at test time.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import sim  # noqa: E402


def _grid(rows_of_strings, cell=8):
    """rows_of_strings: '1' = blocked, '0' = walkable."""
    return {
        'cols': len(rows_of_strings[0]),
        'rows': len(rows_of_strings),
        'cell': cell,
        'grid': [[1 if ch == '1' else 0 for ch in row]
                 for row in rows_of_strings],
    }


def _door(x, y, w, h):
    # Scaled rect, exactly what _load_outdoor_geometry hands the validator
    # (door_triggers.json stores native rects; the loader applies SCALE).
    return {'x': x * sim.SCALE, 'y': y * sim.SCALE,
            'w': w * sim.SCALE, 'h': h * sim.SCALE}


class ValidateGeometry(unittest.TestCase):
    def test_clean_geometry_reports_nothing(self):
        grid = _grid(['0000', '0000', '0000'])
        problems = sim._validate_geometry(
            grid, {'pressoffice': _door(4, 0, 8, 8)})
        self.assertEqual(problems, [])

    def test_all_walled_door_is_reported(self):
        # A wall column across the whole map: the door rect sits fully on 1s.
        grid = _grid(['1111', '1111', '1111'])
        problems = sim._validate_geometry(
            grid, {'bank': _door(4, 0, 8, 8)})
        self.assertEqual(len(problems), 1)
        self.assertIn('bank', problems[0])
        self.assertIn('blocked', problems[0])

    def test_partially_walkable_door_passes(self):
        # Left half wall, right half open: the approach exists.
        grid = _grid(['1100', '1100', '1100'])
        problems = sim._validate_geometry(
            grid, {'media': _door(0, 0, 16, 8)})
        self.assertEqual(problems, [])

    def test_rect_outside_the_grid_is_reported(self):
        grid = _grid(['0000', '0000'])
        problems = sim._validate_geometry(
            grid, {'library': _door(1000, 1000, 8, 8)})
        self.assertEqual(len(problems), 1)
        self.assertIn('outside', problems[0])

    def test_malformed_rect_is_reported(self):
        grid = _grid(['0000'])
        problems = sim._validate_geometry(
            grid, {'postoffice': {'x': 1, 'y': 2}})
        self.assertEqual(len(problems), 1)
        self.assertIn('malformed', problems[0])

    def test_missing_doors_or_grid_is_reported(self):
        grid = _grid(['0000'])
        self.assertEqual(sim._validate_geometry(grid, None),
                         ['door triggers missing entirely (doors=None)'])
        self.assertEqual(sim._validate_geometry(None, {}),
                         ['collision grid missing or malformed'])

    def test_main_village_geometry_is_clean(self):
        grid, doors = sim._load_outdoor_geometry('main')
        self.assertEqual(sim._validate_geometry(grid, doors), [])


if __name__ == '__main__':
    unittest.main()
