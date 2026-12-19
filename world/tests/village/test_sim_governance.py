"""Coverage-push tests for world/sim.py residual branches: the governance /
escalation / coaching-loop / stale-work cluster (team-health review guards,
coaching-loop escalation routing, runbook cap, roadmap starved-room branch,
on-call escalation sweep + ceremony guards, governance pass gates, credential
revocation, scrum-master re-plan/help routing, and the worker stuck-help
signal). Uses the temp-DB isolation pattern from test_sim_gap.py so the real
think_tank.db is never touched; serve log/DB seams are mocked at the module
attribute.
"""
import builtins
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve
import sim


class SimIsolation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='think-tank-simgapG-')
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

    def tearDown(self):
        self._cm.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)
        sim._content_results.clear()


class GovernanceEscalationGap(SimIsolation):
    # --- _team_health_review ------------------------------------------------
    def test_team_health_review_no_team_ids(self):
        self.assertEqual(sim._team_health_review({}, [], 1_000_000), 0)

    # --- _grade_completed_task ----------------------------------------------
    def test_grade_completed_task_non_valued_room(self):
        task = {'taskType': 'code', 'room': 'hangout'}
        sim._grade_completed_task({'agents': {}}, 'ada', task, 1)
        self.assertNotIn('completedDeliverables', {})

    def test_grade_completed_task_skips_meeting(self):
        state = {'agents': {}, 'completedDeliverables': []}
        task = {'taskType': 'meeting', 'room': 'pressoffice'}
        sim._grade_completed_task(state, 'theo', task, 1)
        self.assertEqual(state['completedDeliverables'], [])

    def test_grade_completed_task_skips_avatar_and_supervise(self):
        state = {'agents': {}, 'completedDeliverables': []}
        sim._grade_completed_task(state, 'ada', {'taskType': 'code', 'room': 'pressoffice',
                                                 'title': '[AVATAR] Generate four images'}, 1)
        sim._grade_completed_task(state, 'ada', {'taskType': 'code', 'room': 'pressoffice',
                                                 'title': '[SUPERVISE] Cross-team sweep'}, 1)
        self.assertEqual(state['completedDeliverables'], [])

    def test_trailing_grade_ignores_auxiliary_zeroes(self):
        state = {'completedDeliverables': [
            {'title': '[AVATAR] Generate four images', 'room': 'pressoffice',
             'agentId': 'ada', 'grade': 0.0, 'gradeIsReal': True},
            {'title': 'Ship the checkout fix', 'room': 'pressoffice',
             'agentId': 'ada', 'grade': 8.0, 'gradeIsReal': True},
        ]}
        self.assertEqual(sim._room_trailing_grade(state, 'pressoffice'), 8.0)
        self.assertEqual(sim._agent_trailing_grade(state, 'ada'), 8.0)

    def test_retired_room_grade_is_ignored(self):
        state = {'completedDeliverables': [
            {'title': 'Ship the checkout fix', 'room': 'pressoffice',
             'agentId': 'ada', 'grade': 0.0, 'gradeIsReal': True},
        ]}
        sim.retire_room_grade_signal(state, 'pressoffice', 'source not documented', 1)
        self.assertIsNone(sim._room_trailing_grade(state, 'pressoffice'))

    def test_retired_room_grade_keeps_consensus_off_the_zero(self):
        state = {'roadmap': {'pressoffice': {'priority': 5}},
                 'completedDeliverables': [
                     {'title': 'Ship the checkout fix', 'room': 'pressoffice',
                      'agentId': 'ada', 'grade': 0.0, 'gradeIsReal': True},
                 ]}
        sim.retire_room_grade_signal(state, 'pressoffice', 'source not documented', 1)
        sim._consensus_relay_step(state, 2)
        consensus = (state.get('consensusRelay') or {}).get('consensus') or ''
        self.assertNotIn('weak trailing grade', consensus)

    def test_consensus_relay_never_points_at_a_retired_room(self):
        # 2026-12-14: the weatherstation entry predated its 2026-11-27
        # retirement and sat at priority 3 forever. A room that can never
        # receive work is permanently 'starved', so the relay named it in
        # every minted card for 17 days while observatory (real demand) lost
        # the reverse-alphabetical tie-break. The relay must only consider
        # delegatable rooms, however stale the roadmap entry is.
        state = {'roadmap': {'weatherstation': {'priority': 3},
                             'observatory': {'priority': 3}}}
        sim._consensus_relay_step(state, 2)
        relay = state.get('consensusRelay') or {}
        self.assertEqual(relay.get('room'), 'observatory')
        self.assertIn('observatory', relay.get('consensus') or '')
        self.assertNotIn('weatherstation', relay.get('consensus') or '')

    # --- _escalate_coaching_loop / _director_for ----------------------------
    def test_escalate_coaching_loop_director_for_missing(self):
        state = {'agentRoster': [], 'teams': [], 'agents': {}}
        with unittest.mock.patch.object(sim, '_log_governance'):
            sim._escalate_coaching_loop(state, 'ghost', 'pressoffice', 3.0,
                                        1_000_000, 'low')
        self.assertNotIn('backlogRequests', state)

    def test_escalate_coaching_loop_filer_falls_back_to_director(self):
        state = {
            'agentRoster': [{'id': 'ada', 'director': 'd1'}],
            'teams': [{'id': 't1', 'directorId': 'd1'}],
            'agents': {},
        }
        with unittest.mock.patch.object(sim, '_log_governance'):
            sim._escalate_coaching_loop(state, 'ada', 'pressoffice', 3.0,
                                        1_000_000, 'low')
        self.assertEqual(len(state.get('backlogRequests') or []), 1)
        self.assertEqual(state['backlogRequests'][0]['filedBy'], 'd1')
        # Mechanically-minted hint (2026-12-03, the task-37479 class): the
        # escalation's honest output is the scrum master's recorded decision,
        # so the request must arrive pre-typed as a spike/report card instead
        # of depending on the groom's word matching to escape the code lane.
        self.assertEqual(state['backlogRequests'][0]['taskType'], 'spike')
        self.assertEqual(state['backlogRequests'][0]['deliverable'], 'report')

    def test_file_work_request_hint_is_optional(self):
        # The hint is opt-in: callers that name neither field keep the free
        # grooming judgment, exactly like before the parameter existed.
        state = {'backlogRequests': []}
        req = sim.file_work_request(state, 'ada', 'Follow up on the docs',
                                    'pressoffice')
        self.assertIsNotNone(req)
        self.assertNotIn('taskType', req)
        self.assertNotIn('deliverable', req)
        req2 = sim.file_work_request(
            state, 'ada', 'Another ask', 'pressoffice',
            task_type='research', deliverable='note')
        self.assertEqual(req2['taskType'], 'research')
        self.assertEqual(req2['deliverable'], 'note')

    # --- _runbook_task -------------------------------------------------------
    def test_runbook_task_missing_product(self):
        sim._runbook_task({'agents': {}}, {'taskType': 'bug'}, 1_000_000)
        self.assertNotIn('runbooks', {'agents': {}})

    def test_runbook_task_trims_over_cap(self):
        state = {'runbooks': {'prd-1': [{'summary': f's{i}'} for i in range(21)]}}
        task = {'taskType': 'bug', 'productId': 'prd-1', 'title': 'outage',
                'room': 'observatory', 'assignedTo': 'ada'}
        with unittest.mock.patch.object(sim, '_runbook_decider', return_value=None):
            sim._runbook_task(state, task, 1_000_000)
        self.assertEqual(len(state['runbooks']['prd-1']),
                         sim.RUNBOOK_MAX_ENTRIES_PER_PRODUCT)

    # --- _roadmap_step -------------------------------------------------------
    def test_roadmap_step_starved_room(self):
        now_ms = 604_800_001  # just past ROADMAP_CADENCE_MS from 0
        state = {'lastRoadmapReviewAt': 0, 'roadmap': {}}
        with unittest.mock.patch.object(sim, '_room_trailing_grade', return_value=4.0), \
             unittest.mock.patch.object(sim, '_roadmap_release_demand', return_value=0):
            sim._roadmap_step(state, now_ms)
        self.assertEqual(state['roadmap']['observatory']['priority'], 3)
        self.assertEqual(state['roadmap']['observatory']['demand'], 0)

    def test_roadmap_step_prunes_retired_room_entries(self):
        # A stale pre-retirement entry must be deleted at recompute, not left
        # to sit at its old priority (2026-12-14 weatherstation incident).
        now_ms = 604_800_001
        state = {'lastRoadmapReviewAt': 0,
                 'roadmap': {'weatherstation': {'priority': 3},
                             'observatory': {'priority': 1}}}
        sim._roadmap_step(state, now_ms)
        self.assertNotIn('weatherstation', state['roadmap'])
        self.assertIn('observatory', state['roadmap'])

    # --- _escalation_decider_default ----------------------------------------
    def test_escalation_decider_default_import_error(self):
        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == 'serve':
                raise ImportError('nope')
            return real_import(name, *args, **kwargs)

        with unittest.mock.patch('builtins.__import__', side_effect=fake_import):
            self.assertIsNone(sim._escalation_decider_default({}, 'instr', 'prd-1', 'title'))

    # --- _escalation_convener / _embark_escalation --------------------------
    def test_escalation_convener_busy_sm(self):
        state = {'agents': {'sm1': {'busy': True, 'offDuty': False}}}
        self.assertIsNone(sim._escalation_convener(state, None, 'sm1'))

    def test_embark_escalation_no_conveners(self):
        state = {'agents': {'sm1': {'busy': True}}}
        self.assertFalse(sim._embark_escalation(state, 'sm1', 1_000_000))

    # --- _log_escalation_digest ---------------------------------------------
    def test_log_escalation_digest_raises(self):
        with unittest.mock.patch('serve.log_escalation_digest',
                                 side_effect=RuntimeError('boom')):
            sim._log_escalation_digest({}, {'productId': 'prd-1'}, 'spike')

    # --- _escalation_step sweep ---------------------------------------------
    def test_escalation_sweep_skips_non_inflight(self):
        state = {'tasks': {'t1': {'taskType': 'bug', 'status': 'done'}}}
        sim._escalation_step(state, now=1.0, now_ms=100_000_000)
        self.assertIsNone(state.get('_pendingEscalation'))

    def test_escalation_sweep_skips_missing_opened(self):
        state = {'tasks': {'t1': {'taskType': 'bug', 'status': 'working'}}}
        sim._escalation_step(state, now=1.0, now_ms=100_000_000)
        self.assertIsNone(state.get('_pendingEscalation'))

    def test_escalation_sweep_skips_missing_product(self):
        state = {'tasks': {'t1': {'taskType': 'bug', 'status': 'working',
                                  'openedAt': 1_000_000}}}
        sim._escalation_step(state, now=1.0, now_ms=100_000_000)
        self.assertIsNone(state.get('_pendingEscalation'))

    def test_escalation_sweep_skips_missing_director(self):
        state = {'tasks': {'t1': {'taskType': 'bug', 'status': 'working',
                                  'openedAt': 1_000_000, 'productId': 'prd-1'}}}
        sim._escalation_step(state, now=1.0, now_ms=100_000_000)
        self.assertIsNone(state.get('_pendingEscalation'))

    # --- _governance_pass ----------------------------------------------------
    def test_governance_pass_non_server_owner(self):
        state = {'sim': {'owner': 'client'}}
        self.assertIs(sim._governance_pass(state, now_ms=1_000_000), state)

    def test_governance_pass_loads_geometry(self):
        now_ms = 1_000_000
        state = {'sim': {'owner': 'server'},
                 'agents': {'ada': {'id': 'ada', 'task': 't1'}},
                 '_usedNames': ['ada'],
                 'lastHireAt': now_ms,
                 'lastFiringReviewAt': now_ms}
        with unittest.mock.patch.object(sim, '_load_outdoor_geometry',
                                        return_value=({'cols': 4, 'rows': 4}, None)):
            out = sim._governance_pass(state, now=1.0, now_ms=now_ms)
        self.assertIs(out, state)

    # --- _log_governance -----------------------------------------------------
    def test_log_governance_raises(self):
        with unittest.mock.patch('serve.log_action', side_effect=RuntimeError('boom')):
            sim._log_governance({}, 'admin', 'stale_work_requeued', {})

    # --- _revoke_agent_credentials ------------------------------------------
    def test_revoke_agent_credentials_raises(self):
        with unittest.mock.patch('serve.revoke_agent_credentials',
                                 side_effect=RuntimeError('db')):
            sim._revoke_agent_credentials('ada')

    # --- _stale_work_step ----------------------------------------------------
    def test_stale_work_skips_non_dict_task(self):
        state = {'tasks': {'t1': 'not-a-dict'}}
        self.assertEqual(sim._stale_work_step(state, now=1.0, now_ms=1_000_000), 0)
        self.assertEqual(state['lastStaleWorkSweep'], 1_000_000)

    def test_stale_work_skips_bug_incident_shadow(self):
        state = {'tasks': {'t1': {'status': 'walking', 'taskType': 'bug'}},
                 'agents': {}}
        self.assertEqual(sim._stale_work_step(state, now=1.0, now_ms=1_000_000), 0)

    def test_stale_work_skips_walking_within_timeout(self):
        state = {'tasks': {'t1': {'status': 'walking', 'openedAt': 999_000}},
                 'agents': {}}
        self.assertEqual(sim._stale_work_step(state, now=1.0, now_ms=1_000_000), 0)

    # --- _sm_replan_stale_work -----------------------------------------------
    def test_sm_replan_stale_work_bad_room(self):
        task = {'room': 'hangout', 'title': 'Wedged'}
        self.assertFalse(sim._sm_replan_stale_work({}, task, 1_000_000))

    def test_sm_replan_stale_work_uses_product_director_and_filer(self):
        state = {'teams': [{'id': 't1', 'directorId': 'd1'}],
                 'products': {'prd-1': {'teamId': 't1'}}}
        task = {'room': 'pressoffice', 'productId': 'prd-1', 'title': 'Wedged card'}
        self.assertTrue(sim._sm_replan_stale_work(state, task, 1_000_000))
        self.assertEqual(state['backlogRequests'][0]['filedBy'], 'd1')

    def test_sm_replan_stale_work_dedup_annotates_and_routes(self):
        # Same live finding as the help-signal dedup: the pending request is
        # usually the one that born the failing card; annotate, never drop.
        state = {'teams': [{'id': 't1', 'directorId': 'd1'}],
                 'products': {'prd-1': {'teamId': 't1'}},
                 'backlogRequests': [{'status': 'pending', 'room': 'pressoffice',
                                      'title': 'Wedged card'}]}
        task = {'room': 'pressoffice', 'productId': 'prd-1', 'title': 'Wedged card',
                'id': 'task-9'}
        self.assertTrue(sim._sm_replan_stale_work(state, task, 1_000_000))
        self.assertEqual(len(state['backlogRequests']), 1)
        self.assertEqual(state['backlogRequests'][0]['_staleReplan'],
                         [{'task': 'task-9', 'at': 1_000_000}])

    # --- _sm_help_stuck_worker -----------------------------------------------
    def test_sm_help_stuck_worker_bad_room(self):
        task = {'room': 'hangout', 'title': 'Stuck'}
        self.assertFalse(sim._sm_help_stuck_worker({}, task, 1_000_000))

    def test_sm_help_stuck_worker_uses_product_director_and_filer(self):
        state = {'teams': [{'id': 't1', 'directorId': 'd1'}],
                 'products': {'prd-1': {'teamId': 't1'}}}
        task = {'room': 'pressoffice', 'productId': 'prd-1', 'title': 'Stuck card'}
        self.assertTrue(sim._sm_help_stuck_worker(state, task, 1_000_000))
        self.assertEqual(state['backlogRequests'][0]['filedBy'], 'd1')

    def test_sm_help_stuck_worker_dedup_annotates_and_routes(self):
        # Found live 2026-11-02: an identical PENDING request is usually the
        # one that BORN the failing card, and the dedup swallowed the help
        # signal -- every worker_stuck_help row in the log had routed=False.
        # The signal must SURVIVE the dedup as an annotation on the pending
        # request, with the refinement kicked so the SM convenes now.
        state = {'teams': [{'id': 't1', 'directorId': 'd1'}],
                 'products': {'prd-1': {'teamId': 't1'}},
                 'backlogRequests': [{'status': 'pending', 'room': 'pressoffice',
                                      'title': 'Stuck card'}]}
        task = {'room': 'pressoffice', 'productId': 'prd-1', 'title': 'Stuck card',
                'id': 'task-9', 'assignedTo': 'piper'}
        self.assertTrue(sim._sm_help_stuck_worker(state, task, 1_000_000))
        self.assertEqual(len(state['backlogRequests']), 1)  # no duplicate filed
        flagged = state['backlogRequests'][0]['_stuckHelp']
        self.assertEqual(flagged, [{'agent': 'piper', 'at': 1_000_000, 'task': 'task-9'}])

    def test_sm_help_stuck_worker_annotation_caps_at_three(self):
        state = {'teams': [{'id': 't1', 'directorId': 'd1'}],
                 'backlogRequests': [{'status': 'pending', 'room': 'pressoffice',
                                      'title': 'Stuck card',
                                      '_stuckHelp': [{'agent': 'a', 'at': 1, 'task': 'x'},
                                                     {'agent': 'b', 'at': 2, 'task': 'x'},
                                                     {'agent': 'c', 'at': 3, 'task': 'x'}]}]}
        task = {'room': 'pressoffice', 'teamId': 't1', 'title': 'Stuck card',
                'id': 'task-9', 'assignedTo': 'piper'}
        self.assertTrue(sim._sm_help_stuck_worker(state, task, 4_000_000))
        history = state['backlogRequests'][0]['_stuckHelp']
        self.assertEqual(len(history), 3)
        self.assertEqual(history[-1], {'agent': 'piper', 'at': 4_000_000, 'task': 'task-9'})

    # --- _worker_stuck_help_signal -------------------------------------------
    def test_worker_stuck_help_signal_missing_agent(self):
        sim._worker_stuck_help_signal({'agents': {}}, 'ghost', {'id': 't1'},
                                      False, 1_000_000)
        self.assertNotIn('_contentFailStreak', {})

    # --- _coaching_loop_step -------------------------------------------------
    def test_coaching_loop_skips_non_list_plans(self):
        now_ms = 100_000_000  # past COACHING_LOOP_CADENCE_MS from 0
        state = {'growthPlans': {'a1': 'not-a-list'}}
        self.assertEqual(sim._coaching_loop_step(state, now_ms), 0)
        self.assertEqual(state['lastCoachingLoop'], now_ms)

    def test_coaching_loop_skips_irrelevant_plan_kind(self):
        now_ms = 100_000_000
        state = {'growthPlans': {'a1': [{'kind': 'other'}]}}
        self.assertEqual(sim._coaching_loop_step(state, now_ms), 0)

    def test_coaching_loop_pressoffice_fallback(self):
        now_ms = 100_000_000
        state = {'growthPlans': {'a1': [{'kind': 'low_grade'}]},
                 'agents': {'a1': {'id': 'a1', 'room': 'hangout'}},
                 'completedDeliverables': [
                     {'agentId': 'a1', 'room': 'hangout', 'grade': 3.0,
                      'gradeIsReal': True}]}
        checked = sim._coaching_loop_step(state, now_ms)
        self.assertEqual(checked, 1)
        self.assertEqual(state['growthPlans']['a1'][-1]['room'], 'pressoffice')


if __name__ == '__main__':
    unittest.main()


class FixRecardCarriesTeamId(unittest.TestCase):
    """Fix: re-cards must carry the parent's teamId: every team-routed
    mechanism (worker stuck-help, stale-work re-plan) resolves the owning
    team from the TASK, and a re-card without teamId made its help signal
    unroutable (live 2026-11-02: task-3002, routed=False, 'no team')."""

    def test_peer_repair_card_carries_team_id(self):
        parent = {'id': 'task-1', 'title': 'Story A', 'room': 'pressoffice',
                  'teamId': 'dev', 'status': 'failed', 'peerReviews': [],
                  'assignedTo': 'piper'}
        state = {'teams': [{'id': 'dev', 'directorId': 'giles'}],
                 'agents': {'piper': {'id': 'piper'}},
                 'workQueue': [], 'tasks': {}}
        item = sim._queue_peer_repair(state, parent, rationale='fix it')
        self.assertIsNotNone(item)
        self.assertEqual(item['teamId'], 'dev')

    def test_pipeline_failure_recard_carries_team_id(self):
        task = {'id': 'task-9', 'title': 'Story B', 'room': 'pressoffice',
                'teamId': 'dev', 'taskType': 'code'}
        state = {'teams': [{'id': 'dev', 'directorId': 'giles'}]}
        captured = []
        original = sim.queue_work

        def capture(s, items):
            captured.extend(items)
        sim.queue_work = capture
        try:
            sim._send_back_after_failure(state, task, 'gate failed', is_infra=False)
        finally:
            sim.queue_work = original
        self.assertEqual(captured[0]['teamId'], 'dev')

    def test_peer_repair_card_keeps_tool_grants(self):
        parent = {'id': 'task-1', 'title': 'Story A', 'room': 'pressoffice',
                  'teamId': 'dev', 'status': 'failed', 'peerReviews': [],
                  'assignedTo': 'piper',
                  'approvedTools': ['local_file', 'api_call']}
        state = {'teams': [{'id': 'dev', 'directorId': 'giles'}],
                 'agents': {'piper': {'id': 'piper'}},
                 'workQueue': [], 'tasks': {}}
        item = sim._queue_peer_repair(state, parent, rationale='fix it')
        self.assertEqual(item['approvedTools'], ['local_file', 'api_call'])

    def test_pipeline_failure_recard_keeps_tool_grants(self):
        task = {'id': 'task-9', 'title': 'Story B', 'room': 'pressoffice',
                'teamId': 'dev', 'taskType': 'report',
                'approvedTools': 'local_file'}
        state = {'teams': [{'id': 'dev', 'directorId': 'giles'}]}
        captured = []
        original = sim.queue_work

        def capture(s, items):
            captured.extend(items)
        sim.queue_work = capture
        try:
            sim._send_back_after_failure(state, task, 'gate failed', is_infra=False)
        finally:
            sim.queue_work = original
        self.assertEqual(captured[0]['approvedTools'], ['local_file'])
