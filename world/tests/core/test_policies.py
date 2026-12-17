import asyncio
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import core.policies as policies
import serve
import sim


class RouteTests(unittest.TestCase):
    def test_code_routes_to_coding(self):
        route = policies.choose_route('write a parser', task_type='code')
        self.assertEqual(route['band'], 'coding')
        self.assertEqual(route['best_of'], 1)

    def test_bounty_routes_bounty_band(self):
        for tt in ('bounty', 'bug-bounty'):
            route = policies.choose_route('triage the target report', task_type=tt)
            self.assertEqual(route['band'], 'bounty')
            self.assertEqual(route['best_of'], 1)
            self.assertEqual(route['confidence'], 'high')

    def test_latency_routes_low(self):
        route = policies.choose_route('pulse triage on the live monitor')
        self.assertEqual(route['band'], 'low')
        self.assertEqual(route['best_of'], 1)

    def test_best_effort_keeps_samples_but_leaves_band_to_jev(self):
        route = policies.choose_route('hard synthesis', allow_high=True,
                                      best_effort=True)
        self.assertEqual(route['band'], 'mid')
        self.assertEqual(route['best_of'], 3)

    def test_routine_routes_low(self):
        route = policies.choose_route('answer a routine question')
        self.assertEqual(route['band'], 'low')


class AssignmentTests(unittest.TestCase):
    def test_room_experience_wins(self):
        state = {'agents': {
            'ada': {'id': 'ada', 'busy': False, 'task': None,
                    'completedRooms': ['pressoffice']},
            'ben': {'id': 'ben', 'busy': False, 'task': None,
                    'completedRooms': []},
        }}
        ranked = policies.rank_assignees(
            state, {'room': 'pressoffice', 'taskType': 'code'}, ['ben', 'ada'])
        self.assertEqual(ranked[0]['agentId'], 'ada')
        self.assertIn('room_experience', ranked[0]['reasons'])

    def test_off_duty_is_penalized(self):
        state = {'agents': {
            'ada': {'id': 'ada', 'busy': False, 'task': None, 'offDuty': True},
            'ben': {'id': 'ben', 'busy': False, 'task': None, 'offDuty': False},
        }}
        ranked = policies.rank_assignees(
            state, {'room': 'pressoffice', 'taskType': 'code'}, ['ada', 'ben'])
        self.assertEqual(ranked[0]['agentId'], 'ben')


class RetryTests(unittest.TestCase):
    def test_first_failure_keeps_author(self):
        decision = policies.decide_retry(
            {'assignedTo': 'ben'}, {'cycleCount': 0}, 'bad output',
            alternatives=['ada'])
        self.assertEqual(decision['action'], 'queue_fix')
        self.assertEqual(decision['target'], 'ben')

    def test_repeated_failure_reassigns(self):
        decision = policies.decide_retry(
            {'assignedTo': 'ben'}, {'cycleCount': 2}, 'bad output',
            alternatives=['ada'])
        self.assertEqual(decision['action'], 'reassign')
        self.assertEqual(decision['target'], 'ada')

    def test_infra_failure_keeps_author(self):
        decision = policies.decide_retry(
            {'assignedTo': 'ben'}, {'cycleCount': 5}, 'timeout',
            is_infra=True, alternatives=['ada'])
        self.assertEqual(decision['action'], 'queue_fix')
        self.assertEqual(decision['target'], 'ben')


class ModeTests(unittest.TestCase):
    def tearDown(self):
        policies.clear_shadow()

    def test_default_mode_is_shadow(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(policies.policy_mode(), 'shadow')
            self.assertFalse(policies.apply_enabled())

    def test_apply_mode(self):
        with mock.patch.dict(os.environ, {'OPTIMIZATION_POLICY_MODE': 'apply'}):
            self.assertTrue(policies.apply_enabled())

    def test_shadow_snapshot_records(self):
        policies.clear_shadow()
        policies.record_shadow('routing', {'band': 'low'}, {'purpose': 'x'})
        snap = policies.snapshot()
        self.assertEqual(snap['counts'].get('routing'), 1)
        self.assertEqual(snap['recent'][0]['decision']['band'], 'low')


class _Req:
    cookies = {}


class EndpointTests(unittest.TestCase):
    def test_requires_player_session(self):
        with mock.patch.object(serve, '_require_player_session', return_value=None):
            resp = asyncio.run(serve.optimization_policies(_Req()))
        self.assertEqual(resp.status_code, 401)

    def test_returns_policy_snapshot(self):
        with mock.patch.object(serve, '_require_player_session',
                               return_value={'id': 's'}):
            resp = asyncio.run(serve.optimization_policies(_Req()))
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.body)
        self.assertIn('mode', data)
        self.assertIn('definitions', data)


class IntegrationTests(unittest.TestCase):
    def tearDown(self):
        policies.clear_shadow()

    def test_routing_apply_uses_policy_band(self):
        with mock.patch.dict(os.environ, {'OPTIMIZATION_POLICY_MODE': 'apply'}), \
                mock.patch.object(serve, '_coding_tier_slug',
                                  return_value='coding-model'):
            self.assertEqual(
                serve._resolve_model_tier('write code', task_type='code'),
                'coding-model')

    def test_routing_shadow_records_without_changing_result(self):
        policies.clear_shadow()
        with mock.patch.dict(os.environ, {'OPTIMIZATION_POLICY_MODE': 'shadow'}), \
                mock.patch.object(serve, '_low_tier_slug',
                                  return_value='low-model'):
            model = serve._resolve_model_tier(
                'routine question', decider=lambda *_: ('low', 1.0))
        self.assertEqual(model, 'low-model')
        self.assertGreaterEqual(policies.snapshot()['counts'].get('routing', 0), 1)

    def _assign_state(self):
        return {
            'sim': {'rr': {}},
            'agents': {
                'ben': {'id': 'ben', 'x': 0, 'y': 0, 'busy': False,
                        'task': None, 'offDuty': False},
                'ada': {'id': 'ada', 'x': 20, 'y': 0, 'busy': False,
                        'task': None, 'offDuty': False},
            },
            'workQueue': [],
        }

    def test_assignment_apply_uses_policy_pick(self):
        state = self._assign_state()
        pick = {'title': 'x', 'room': 'pressoffice', 'taskType': 'code',
                'instructions': 'do it', 'projectLabel': 'p'}
        with mock.patch.object(sim, '_eligible_candidates',
                               return_value=['ben', 'ada']), \
                mock.patch.object(sim.governance, 'may_work_code',
                                  return_value=True), \
                mock.patch.object(sim, '_sprint_worker_pool',
                                  return_value=None), \
                mock.patch.object(sim, '_one_off_routing_applies',
                                  return_value=False), \
                mock.patch.object(sim, '_agent_failure_score',
                                  return_value=0), \
                mock.patch.object(sim, '_feature_affinity',
                                  return_value=0), \
                mock.patch.object(sim, '_description_affinity',
                                  return_value=0), \
                mock.patch.object(sim, '_augment_task_instructions',
                                  return_value='do it'), \
                mock.patch.object(sim.policies, 'rank_assignees',
                                  return_value=[{'agentId': 'ada', 'score': 9,
                                                 'reasons': ['test']}]), \
                mock.patch.object(sim.policies, 'apply_enabled',
                                  return_value=True), \
                mock.patch.object(sim.policies, 'record_shadow'), \
                mock.patch.object(sim, 'assign_task',
                                  return_value={'id': 'task-1'}) as assign:
            task = sim._assign_due_item(
                state, pick, False, {'pressoffice': {'x': 0, 'y': 0, 'w': 1, 'h': 1}},
                {'cells': []}, 1000, task_id_holder=[1])
        self.assertEqual(task['id'], 'task-1')
        self.assertEqual(assign.call_args.args[1], 'ada')

    def test_assignment_shadow_keeps_round_robin(self):
        state = self._assign_state()
        pick = {'title': 'x', 'room': 'pressoffice', 'taskType': 'code',
                'instructions': 'do it', 'projectLabel': 'p'}
        with mock.patch.object(sim, '_eligible_candidates',
                               return_value=['ben', 'ada']), \
                mock.patch.object(sim.governance, 'may_work_code',
                                  return_value=True), \
                mock.patch.object(sim, '_sprint_worker_pool',
                                  return_value=None), \
                mock.patch.object(sim, '_one_off_routing_applies',
                                  return_value=False), \
                mock.patch.object(sim, '_agent_failure_score',
                                  return_value=0), \
                mock.patch.object(sim, '_feature_affinity',
                                  return_value=0), \
                mock.patch.object(sim, '_description_affinity',
                                  return_value=0), \
                mock.patch.object(sim, '_augment_task_instructions',
                                  return_value='do it'), \
                mock.patch.object(sim.policies, 'rank_assignees',
                                  return_value=[{'agentId': 'ada', 'score': 9,
                                                 'reasons': ['test']}]), \
                mock.patch.object(sim.policies, 'apply_enabled',
                                  return_value=False), \
                mock.patch.object(sim.policies, 'record_shadow'), \
                mock.patch.object(sim, 'assign_task',
                                  return_value={'id': 'task-1'}) as assign:
            sim._assign_due_item(
                state, pick, False, {'pressoffice': {'x': 0, 'y': 0, 'w': 1, 'h': 1}},
                {'cells': []}, 1000, task_id_holder=[1])
        self.assertEqual(assign.call_args.args[1], 'ben')

    def test_retry_apply_reassigns_after_repeated_cycles(self):
        state = {
            'agents': {
                'ben': {'id': 'ben', 'busy': False, 'task': None,
                        'pairWith': None, 'offDuty': False},
                'ada': {'id': 'ada', 'busy': False, 'task': None,
                        'pairWith': None, 'offDuty': False},
            },
            'workQueue': [],
        }
        task = {'id': 'task-1', 'title': 'Build', 'room': 'pressoffice',
                'taskType': 'code', 'assignedTo': 'ben', 'teamId': 'dev',
                'status': 'working',
                '_peerGate': {'cycleCount': 2, 'approvals': 0}}
        with mock.patch.object(sim, '_sim_direct_reports',
                               return_value=['ben', 'ada']), \
                mock.patch.object(sim.governance, 'may_work_code',
                                  return_value=True), \
                mock.patch.object(sim, '_sim_notify_author_failed'), \
                mock.patch.object(sim, '_write_growth_plan'), \
                mock.patch.object(sim, '_maybe_escalate_stuck_gate',
                                  return_value=False), \
                mock.patch.object(sim, '_log_quality_gate_reject'), \
                mock.patch.object(sim, '_log_governance'), \
                mock.patch.object(sim, '_open_fix_exists',
                                  return_value=False), \
                mock.patch.object(sim.policies, 'apply_enabled',
                                  return_value=True), \
                mock.patch.object(sim.policies, 'decide_retry',
                                  return_value={'action': 'reassign',
                                                'target': 'ada',
                                                'reason': 'test',
                                                'confidence': 'high'}), \
                mock.patch.object(sim.policies, 'record_shadow'):
            sim._send_back_after_failure(state, task, fail_note='bad output')
        self.assertEqual(state['workQueue'][0]['assignedTo'], 'ada')
        self.assertEqual(state['workQueue'][0]['reviewAuthorId'], 'ada')

    def test_retry_shadow_keeps_original_author(self):
        state = {
            'agents': {
                'ben': {'id': 'ben', 'busy': False, 'task': None,
                        'pairWith': None, 'offDuty': False},
                'ada': {'id': 'ada', 'busy': False, 'task': None,
                        'pairWith': None, 'offDuty': False},
            },
            'workQueue': [],
        }
        task = {'id': 'task-1', 'title': 'Build', 'room': 'pressoffice',
                'taskType': 'code', 'assignedTo': 'ben', 'teamId': 'dev',
                'status': 'working',
                '_peerGate': {'cycleCount': 2, 'approvals': 0}}
        with mock.patch.object(sim, '_sim_direct_reports',
                               return_value=['ben', 'ada']), \
                mock.patch.object(sim.governance, 'may_work_code',
                                  return_value=True), \
                mock.patch.object(sim, '_sim_notify_author_failed'), \
                mock.patch.object(sim, '_write_growth_plan'), \
                mock.patch.object(sim, '_maybe_escalate_stuck_gate',
                                  return_value=False), \
                mock.patch.object(sim, '_log_quality_gate_reject'), \
                mock.patch.object(sim, '_log_governance'), \
                mock.patch.object(sim, '_open_fix_exists',
                                  return_value=False), \
                mock.patch.object(sim.policies, 'apply_enabled',
                                  return_value=False), \
                mock.patch.object(sim.policies, 'decide_retry',
                                  return_value={'action': 'reassign',
                                                'target': 'ada',
                                                'reason': 'test',
                                                'confidence': 'high'}), \
                mock.patch.object(sim.policies, 'record_shadow'):
            sim._send_back_after_failure(state, task, fail_note='bad output')
        self.assertEqual(state['workQueue'][0]['assignedTo'], 'ben')


if __name__ == '__main__':
    unittest.main()


class BountyTierTests(unittest.TestCase):
    """task_type 'bounty' resolves like the coding lane: deterministic, no
    JEV, no scale-tier demotion, degrading through coding then mid then low."""

    def test_resolves_provider_pin(self):
        slug = serve._resolve_model_tier('triage a bounty target', 'bounty')
        # The operator pin resolves to the @provider handle; the concrete
        # model slug is chosen at call time from model_providers.json.
        self.assertEqual(slug, '@provider:bounty')

    def test_bug_bounty_alias(self):
        self.assertEqual(serve._resolve_model_tier('triage', 'bug-bounty'),
                         serve._resolve_model_tier('triage', 'bounty'))
        self.assertEqual(serve._resolve_model_tier('triage', 'bug-bounty'),
                         '@provider:bounty')

    def test_never_demoted_by_scale_tier(self):
        with mock.patch.object(serve, '_scale_tier_actor', return_value=True):
            slug = serve._resolve_model_tier('recon report', 'bounty')
            self.assertEqual(slug, '@provider:bounty')

    def test_slug_for_band_degrades_through_coding(self):
        with mock.patch.object(serve, '_model_tier_slug',
                               side_effect=lambda b: None if b == 'bounty' else '@x'):
            slug = serve._slug_for_band('bounty')
            self.assertEqual(slug, '@x')


class ReliabilityTests(unittest.TestCase):
    """Track-record term (a16z 2027 item 8: the hiring signal is in the edit
    history). Agents are priced by band; trailing REAL deliverable grades are
    the first per-agent reliability signal the ranker consumes."""

    def _state(self, grades_by_agent):
        deliverables = []
        for aid, grades in grades_by_agent.items():
            for g in grades:
                deliverables.append({'agentId': aid, 'grade': g,
                                     'gradeIsReal': True,
                                     'taskType': 'code', 'title': 'T'})
        return {'completedDeliverables': deliverables,
                'agents': {aid: {'id': aid, 'busy': False, 'task': None}
                           for aid in grades_by_agent}}

    def test_reliable_agent_outranks_weak_one(self):
        state = self._state({'ada': [9.0, 9.0, 9.0], 'ben': [2.0, 3.0, 2.5]})
        ranked = policies.rank_assignees(
            state, {'room': 'r', 'taskType': 'code'}, ['ben', 'ada'])
        self.assertEqual(ranked[0]['agentId'], 'ada')
        ada = next(r for r in ranked if r['agentId'] == 'ada')
        self.assertTrue(any(x.startswith('reliability_') for x in ada['reasons']))

    def test_new_agent_is_not_punished(self):
        state = self._state({'ada': [9.0, 9.0]})
        # ben has ONE grade: below RELIABILITY_MIN_GRADES, no term either way.
        state['completedDeliverables'].append(
            {'agentId': 'ben', 'grade': 1.0, 'gradeIsReal': True,
             'taskType': 'code', 'title': 'T'})
        ranked = policies.rank_assignees(
            state, {'room': 'r', 'taskType': 'code'}, ['ben', 'ada'])
        ben = next(r for r in ranked if r['agentId'] == 'ben')
        self.assertFalse(any(x.startswith('reliability_')
                             for x in ben['reasons']))
        self.assertTrue(any(x.startswith('reliability_')
                            for r in ranked if r['agentId'] == 'ada'
                            for x in r['reasons']))

    def test_fabricated_grades_are_ignored(self):
        state = self._state({'ada': []})
        state['completedDeliverables'].extend([
            {'agentId': 'ada', 'grade': 10.0, 'gradeIsReal': False,
             'taskType': 'code', 'title': 'T'},
            {'agentId': 'ada', 'grade': 10.0, 'gradeIsReal': True,
             'gradeSuspect': True, 'taskType': 'code', 'title': 'T'},
        ])
        self.assertIsNone(policies.trailing_reliability(state, 'ada'))

    def test_auxiliary_deliverables_are_ignored(self):
        state = self._state({'ada': []})
        state['completedDeliverables'].extend([
            {'agentId': 'ada', 'grade': 9.0, 'gradeIsReal': True,
             'taskType': 'meeting', 'title': 'Weekly meeting'},
            {'agentId': 'ada', 'grade': 9.0, 'gradeIsReal': True,
             'taskType': 'code', 'title': '[AUDIT] scan'},
        ])
        self.assertIsNone(policies.trailing_reliability(state, 'ada'))

    def test_weak_reliability_never_makes_rank_negative_enough_to_block(self):
        # A weak agent must still be RANKABLE (soft preference, never a lock):
        # her floor is the other terms, and room experience beats a bad mean.
        state = self._state({'ada': [1.0, 1.0, 1.0], 'ben': [6.0, 6.0, 6.0]})
        state['agents']['ben']['completedRooms'] = ['pressoffice']
        state['agents']['ada']['completedRooms'] = []
        ranked = policies.rank_assignees(
            state, {'room': 'pressoffice', 'taskType': 'code'}, ['ada', 'ben'])
        self.assertEqual(ranked[0]['agentId'], 'ben')
