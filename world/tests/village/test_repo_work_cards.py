"""Repo-targeted work cards (operator, 2026-12-30): a JIRA issue that names
its GitHub repo (githubRepo, allowlist-checked at filing) cards work on THAT
repo. At refinement resolve the repo rides issue -> backlog request ->
queue -> task, the card rides the SPIKE executor (the lane whose tool loop
offers github_repo), its deliverable contract becomes the pushed PR (note,
not a tank-sandbox artifact), and the instructions carry the repo-work
directive naming the tool actions and the approval chain."""
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402
import sim  # noqa: E402


class SimIsolation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='think-tank-repowork-cards-')
        self._cm = unittest.mock.patch.multiple(
            serve,
            DB_PATH=os.path.join(self.tmp, 'test.db'),
            THINK_TANK_DIR=self.tmp,
            AGENTS_DIR=os.path.join(self.tmp, 'agents'),
            LIBRARY_DIR=os.path.join(self.tmp, 'library'),
            PASSPORT_PATH=os.path.join(self.tmp, 'library', '.passport.json'),
        )
        self._cm.start()
        serve.init_db()
        self.governance = []
        self.digests = []
        self._gov = unittest.mock.patch.object(
            sim, '_log_governance',
            side_effect=lambda state, agent_id, action, details:
                self.governance.append((agent_id, action, details)))
        self._gov.start()
        self._digest = unittest.mock.patch.object(
            serve, 'log_refinement_digest',
            side_effect=lambda state, agents, groom:
                self.digests.append(groom))
        self._digest.start()
        self.addCleanup(self._gov.stop)
        self.addCleanup(self._digest.stop)

    def tearDown(self):
        self._cm.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _state(self, issue=None):
        return {
            'agentRoster': [
                {'id': 'd1', 'name': 'Dana', 'director': None},
                {'id': 'sm1', 'name': 'Sam', 'director': 'd1'},
                {'id': 'm1', 'name': 'Mia', 'director': 'd1'},
            ],
            'agents': {
                'd1': {'id': 'd1', 'busy': False, 'offDuty': False},
                'sm1': {'id': 'sm1', 'name': 'Sam', 'busy': False,
                        'offDuty': False},
                'm1': {'id': 'm1', 'busy': False, 'offDuty': False},
            },
            'teams': [{'id': 't1', 'directorId': 'd1'}],
            'backlogRequests': [],
            'issues': {'DEV-1': issue} if issue else {},
            'tasks': {},
            'workQueue': [],
        }

    def _pending(self, req_ids):
        return {'scrumMasterId': 'sm1', 'teamId': 't1',
                'reqIds': req_ids, 'people': {}}

    def _decider(self):
        def decider(instructions, criteria):
            return 'accept'
        return decider


class RepoWorkCardTests(SimIsolation):
    def _issue_with_repo(self, deliverable=None):
        return {
            'key': 'DEV-1', 'teamId': 't1', 'type': 'bug',
            'deliverable': deliverable,
            'summary': 'Fix the widget timeout',
            'title': 'Fix the widget timeout',
            'feature': 'widget', 'reporterId': 'm1',
            'status': 'open', 'githubRepo': 'owner/repo-x',
        }

    def _request(self, deliverable=None):
        return {
            'id': 'iss-DEV-1', 'status': 'pending', 'filedBy': 'm1',
            'title': 'Fix the widget timeout',
            'issueTitle': 'Fix the widget timeout',
            'room': 'pressoffice', 'reason': 'The widget times out.',
            'issueKey': 'DEV-1', 'teamId': 't1', 'issueType': 'bug',
            'deliverable': deliverable,
        }

    def test_the_repo_survives_the_queue_round_trip(self):
        state = self._state(issue=self._issue_with_repo())
        req = self._request()
        state['backlogRequests'].append(req)
        pending = self._pending(['iss-DEV-1'])
        sim._resolve_refinement(state, pending, 1_000_000,
                                decider=self._decider())
        items = state['workQueue']
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].get('githubRepo'), 'owner/repo-x')

    def test_a_repo_card_rides_the_spike_lane_with_a_note_contract(self):
        state = self._state(issue=self._issue_with_repo())
        req = self._request()
        state['backlogRequests'].append(req)
        pending = self._pending(['iss-DEV-1'])
        sim._resolve_refinement(state, pending, 1_000_000,
                                decider=self._decider())
        item = state['workQueue'][0]
        self.assertEqual(item.get('taskType'), 'spike')
        self.assertEqual(item.get('deliverable'), 'note')

    def test_the_repo_work_directive_names_the_tool_actions(self):
        state = self._state(issue=self._issue_with_repo())
        req = self._request()
        state['backlogRequests'].append(req)
        pending = self._pending(['iss-DEV-1'])
        sim._resolve_refinement(state, pending, 1_000_000,
                                decider=self._decider())
        instructions = state['workQueue'][0].get('instructions') or ''
        self.assertIn('REPO WORK MODE', instructions)
        self.assertIn('github.com/owner/repo-x', instructions)
        self.assertIn('action=work', instructions)
        self.assertIn('action=push', instructions)
        self.assertIn('validator director', instructions)

    def test_an_issue_without_a_repo_keeps_the_code_contract(self):
        issue = self._issue_with_repo()
        issue.pop('githubRepo')
        state = self._state(issue=issue)
        req = self._request()
        state['backlogRequests'].append(req)
        pending = self._pending(['iss-DEV-1'])
        sim._resolve_refinement(state, pending, 1_000_000,
                                decider=self._decider())
        item = state['workQueue'][0]
        self.assertIsNone(item.get('githubRepo'))
        self.assertNotIn('REPO WORK MODE', item.get('instructions') or '')

    def test_an_explicit_report_deliverable_stays_a_report(self):
        state = self._state(issue=self._issue_with_repo(deliverable='report'))
        req = self._request(deliverable='report')
        state['backlogRequests'].append(req)
        pending = self._pending(['iss-DEV-1'])
        sim._resolve_refinement(state, pending, 1_000_000,
                                decider=self._decider())
        item = state['workQueue'][0]
        self.assertEqual(item.get('deliverable'), 'report')


if __name__ == '__main__':
    unittest.main()
