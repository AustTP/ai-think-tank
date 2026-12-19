"""Typed contracts: one field whitelist per work-object stage boundary."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from core import work_contract  # noqa: E402


class WorkContract(unittest.TestCase):
    def test_all_contracts_have_required_fields_inside_known_fields(self):
        for kind, spec in work_contract.WORK_CONTRACTS.items():
            self.assertTrue(spec['required'], kind)
            self.assertFalse(spec['required'] & spec['optional'], kind)
            self.assertEqual(spec['collection'], {
                'backlog_request': 'backlogRequests',
                'work_card': 'workQueue',
                'team': 'teams',
            }[kind])

    def test_fields_is_stable_and_required_first(self):
        first = work_contract.fields('backlog_request')
        self.assertEqual(first, work_contract.fields('backlog_request'))
        self.assertEqual(list(first[:5]),
                         sorted(work_contract.WORK_CONTRACTS['backlog_request']['required']))
        self.assertEqual(len(first), 5 + len(
            work_contract.WORK_CONTRACTS['backlog_request']['optional']))

    def test_known_and_unknown_kind(self):
        self.assertTrue(work_contract.known('work_card', 'phaseIndex'))
        self.assertFalse(work_contract.known('work_card', 'typo'))
        with self.assertRaises(KeyError):
            work_contract.fields('nope')

    def test_validate_reports_missing_and_unknown_without_mutating(self):
        obj = {'id': 'wrq-1', 'filedBy': 'cairo', 'title': 'plan',
               'filedAt': 1, 'status': 'pending', 'typo': 1}
        problems = work_contract.validate('backlog_request', obj)
        self.assertEqual(problems['missing'], [])
        self.assertEqual(problems['unknown'], ['typo'])
        self.assertEqual(work_contract.validate('backlog_request', {})['missing'],
                         ['filedAt', 'filedBy', 'id', 'status', 'title'])
        self.assertEqual(obj['typo'], 1)

    def test_project_whitelists_and_keeps_values(self):
        raw = {'title': 'plan', 'room': None, 'instructions': 'do it',
               'priority': 2, 'taskType': 'research', 'phase': 'plan',
               'phaseIndex': 1, 'typo': 'drop me'}
        out = work_contract.project('work_card', raw)
        self.assertNotIn('typo', out)
        self.assertEqual(set(out) - {'typo'}, set(raw) - {'typo'})
        self.assertEqual(out['phase'], 'plan')
        self.assertEqual(out['phaseIndex'], 1)
        self.assertEqual(out['taskType'], 'research')
        self.assertEqual(work_contract.project('work_card', {}), {})


if __name__ == '__main__':
    unittest.main()
