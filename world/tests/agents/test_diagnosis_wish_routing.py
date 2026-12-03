"""A diagnosis finding must file a spike/report card, never a bug/code card.

A "Diagnose X" finding's remedy is a saved diagnosis document. Filed as
bug/code it demanded the coding lane's evidence from a task whose workers
could only write a diagnosis note -- the completion gate refused every honest
attempt and one family churned 83 copies / 131 ledger failures in 24h
(live 2026-12-03, MAYA-43: "[BUG] Felix ([DELEGATE] Diagnose blocked audit
spike report contract)"). The signal triage now routes diagnosis-class
findings to the report lane; a genuine code defect still files bug/code.

Hermetic: the Jev decision call is stubbed, no network or DB touched.
"""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import content  # noqa: E402
import serve  # noqa: E402


def _jev_reply(choice='file_bug', confidence=0.9):
    return {'answers': {'choice': {'choice': choice,
                                   'confidence': confidence}},
            'usage': {'cost': 0.0}}


def _wish_for(finding):
    task = {'id': 'task-1', 'teamId': 'maya', 'room': 'pressoffice',
            'projectLabel': 'pressoffice', 'productId': 'pressoffice'}
    with unittest.mock.patch('serve._call_openrouter_decision_sync',
                             return_value=_jev_reply()), \
         unittest.mock.patch('serve._effective_safety_confidence',
                             return_value=0.5), \
         unittest.mock.patch('serve._agent_rules_table', return_value=()):
        return content._spike_file_issue_wish(
            finding, task, 'felix', 'Diagnose blocked audit spike report contract')


class DiagnosisWishRouting(unittest.TestCase):
    def test_diagnosis_finding_files_spike_report(self):
        # The live family headline: a diagnosis request whose workers can only
        # write a note. It must mint spike/report so the completion gate has a
        # contract the report lane can satisfy.
        wish = _wish_for(
            'Blocked audit spike: task-37412 report contract. The spike '
            'failed to produce its report because the report contract '
            'refused completed runs. Diagnose why the contract rejects '
            'finished work and record the diagnosis.')
        self.assertIsNotNone(wish)
        self.assertEqual(wish['issueType'], 'spike')
        self.assertEqual(wish['deliverable'], 'report')

    def test_root_cause_finding_files_spike_report(self):
        wish = _wish_for(
            'The dispatch loop keeps re-picking the same card and the '
            'queued item is missing every cycle; the root cause of the '
            'repeats is unclear. Diagnose the repeat loop.')
        self.assertIsNotNone(wish)
        self.assertEqual(wish['issueType'], 'spike')
        self.assertEqual(wish['deliverable'], 'report')

    def test_real_code_defect_still_files_bug(self):
        # A concrete code defect keeps the bug/code contract: the lane CAN
        # publish a change for it.
        wish = _wish_for(
            'save_note crashes with TypeError when the note body is None; '
            'the crash regressed in the last refactor.')
        self.assertIsNotNone(wish)
        self.assertEqual(wish['issueType'], 'bug')
        self.assertEqual(wish['deliverable'], 'code')

    def test_diagnosis_signal_lives_on_the_floor_list(self):
        # The pre-filter and the routing split must both know the
        # diagnosis vocabulary so the verdict never silently reroutes.
        self.assertIn('diagnos', content._SPIKE_REPORT_DELIVERABLE_SIGNALS)
        self.assertIn('root cause', content._SPIKE_REPORT_DELIVERABLE_SIGNALS)


if __name__ == '__main__':
    unittest.main()
