"""The single task-type table is the one source of truth for task taxonomy."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from core import work_types  # noqa: E402


class WorkTypes(unittest.TestCase):
    def test_every_subset_member_is_a_known_type(self):
        for name, members in work_types.SUBSETS.items():
            self.assertTrue(members, name)
            self.assertTrue(members <= work_types.TASK_TYPES.keys(), name)

    def test_legacy_sets_are_unchanged(self):
        self.assertEqual(work_types.subset('code_like'), {'code', 'bug', 'qa'})
        self.assertEqual(work_types.subset('deliverable'),
                         {'code', 'bug', 'research', 'spike', 'report'})
        self.assertEqual(work_types.subset('non_gated'),
                         {'spike', 'bug', 'research', 'meeting', 'forum',
                          'supervise', 'report'})

    def test_normalize_and_is_known(self):
        self.assertEqual(work_types.normalize('  CODE '), 'code')
        self.assertEqual(work_types.normalize('nonsense'), 'code')
        self.assertEqual(work_types.normalize('nonsense', default='task'), 'task')
        self.assertEqual(work_types.normalize(None), 'code')
        self.assertTrue(work_types.is_known(' Spike '))
        self.assertFalse(work_types.is_known('nonsense'))
        self.assertFalse(work_types.is_known(None))

    def test_allowed_and_choices(self):
        self.assertTrue(work_types.allowed('Spike', 'breakdown_allowed'))
        self.assertFalse(work_types.allowed('report', 'breakdown_allowed'))
        self.assertEqual(work_types.choices('issue_allowed'),
                         '"bug", "spike", "story", "task"')

    def test_unknown_subset_is_explicit(self):
        with self.assertRaises(KeyError):
            work_types.subset('nope')


if __name__ == '__main__':
    unittest.main()
