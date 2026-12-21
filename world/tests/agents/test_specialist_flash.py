"""Specialist-team flash routing (operator, 2026-12-21).

Specialist teams get the configured model tiers; every other team dials
GLM 5.3 Flash for the spend bands (sublow exempt). A task that trips an
escalation trigger rides the configured tiers to completion. Unstamped
calls (operator console, JEV quorum, health loops) always keep the tiers.
"""
import json
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402


def _reset_specialist_state():
    serve._specialist_escalated.clear()
    serve._specialist_review_strikes.clear()
    with serve._specialist_lock:
        serve._specialist_cfg_cache.update(at=0.0, mtime=None, cfg=None)
        serve._specialist_seeded['at'] = 0.0
        serve._specialist_servable_cache.update(at=0.0, slug=None, ok=False)


class SpecialistFlashRouting(unittest.TestCase):
    def setUp(self):
        _reset_specialist_state()

    def tearDown(self):
        _reset_specialist_state()
        for name in ('_FREE_POOL_ACTOR_TEAM', '_FREE_POOL_ACTOR_TASK'):
            getattr(serve, name).set(None)

    def _config(self, tmp, teams=None, flash='z-ai/glm-5.3-flash',
                escalate=None, deescalate=None, raw=None):
        path = os.path.join(tmp, 'specialist_teams.json')
        if raw is None:
            raw = {'enabled': True,
                   'specialist_teams': teams if teams is not None
                   else ['theo', 'layla', 'lydia', 'cairo', 'harold', 'maya', 'eli'],
                   'flash_model': flash,
                   'escalate_tasks': escalate or [],
                   'deescalate_tasks': deescalate or []}
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump(raw, fh)
        serve._SPECIALIST_CONFIG_PATH = path
        _reset_specialist_state()
        return path

    def test_flash_only_team_gets_flash(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._config(tmp)
            serve._FREE_POOL_ACTOR_TEAM.set('june')
            serve._FREE_POOL_ACTOR_TASK.set('task-1')
            with unittest.mock.patch.object(serve, '_specialist_servable',
                                            return_value=True):
                self.assertEqual(serve._low_tier_slug(), 'z-ai/glm-5.3-flash')
                self.assertEqual(serve._mid_tier_slug(), 'z-ai/glm-5.3-flash')
                self.assertEqual(serve._high_tier_slug(), 'z-ai/glm-5.3-flash')
                self.assertEqual(serve._coding_tier_slug(), 'z-ai/glm-5.3-flash')

    def test_specialist_team_keeps_tiers(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._config(tmp)
            serve._FREE_POOL_ACTOR_TEAM.set('theo')
            serve._FREE_POOL_ACTOR_TASK.set('task-2')
            with unittest.mock.patch.object(serve, '_specialist_servable',
                                            return_value=True), \
                 unittest.mock.patch.object(serve, '_freepool_route_for_band',
                                            return_value=None), \
                 unittest.mock.patch.object(serve, '_model_tier_slug',
                                            return_value='tier-slug'):
                self.assertEqual(serve._mid_tier_slug(), 'tier-slug')
                self.assertEqual(serve._high_tier_slug(), 'tier-slug')

    def test_unstamped_call_fails_open_to_tiers(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._config(tmp)
            with unittest.mock.patch.object(serve, '_specialist_servable',
                                            return_value=True), \
                 unittest.mock.patch.object(serve, '_freepool_route_for_band',
                                            return_value=None), \
                 unittest.mock.patch.object(serve, '_model_tier_slug',
                                            return_value='tier-slug'):
                self.assertEqual(serve._low_tier_slug(), 'tier-slug')

    def test_escalated_task_rides_tiers_to_completion(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._config(tmp)
            serve._FREE_POOL_ACTOR_TEAM.set('june')
            serve._FREE_POOL_ACTOR_TASK.set('task-3')
            with unittest.mock.patch.object(serve, 'log_action'), \
                 unittest.mock.patch.object(serve, '_specialist_seed_from_action_log'):
                serve._specialist_escalate('task-3', 'quality_gate_reject', 'test')
            self.assertIn('task-3', serve._specialist_escalated)
            with unittest.mock.patch.object(serve, '_specialist_servable',
                                            return_value=True), \
                 unittest.mock.patch.object(serve, '_freepool_route_for_band',
                                            return_value=None), \
                 unittest.mock.patch.object(serve, '_model_tier_slug',
                                            return_value='tier-slug'):
                self.assertEqual(serve._mid_tier_slug(), 'tier-slug')
            # The SAME team's other task stays on flash.
            serve._FREE_POOL_ACTOR_TASK.set('task-4')
            with unittest.mock.patch.object(serve, '_specialist_servable',
                                            return_value=True), \
                 unittest.mock.patch.object(serve, '_freepool_route_for_band',
                                            return_value=None), \
                 unittest.mock.patch.object(serve, '_model_tier_slug',
                                            return_value='tier-slug'):
                self.assertEqual(serve._mid_tier_slug(), 'z-ai/glm-5.3-flash')

    def test_sublow_never_spends(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._config(tmp)
            serve._FREE_POOL_ACTOR_TEAM.set('june')
            self.assertIsNone(serve._specialist_flash_pick('sublow'))
            with unittest.mock.patch.object(serve, '_freepool_route_for_band',
                                            return_value=None):
                self.assertIsNone(serve._sublow_tier_slug())

    def test_two_review_strikes_escalate_one_does_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._config(tmp)
            serve._FREE_POOL_ACTOR_TEAM.set('june')
            with unittest.mock.patch.object(serve, 'log_action'), \
                 unittest.mock.patch.object(
                     serve, '_specialist_seed_from_action_log'):
                serve._specialist_observe_action(
                    None, 'task_review_requeued',
                    {'taskId': 'task-5', 'title': 'x'})
                self.assertNotIn('task-5', serve._specialist_escalated)
                serve._specialist_observe_action(
                    None, 'task_review_requeued',
                    {'taskId': 'task-5', 'title': 'x'})
            self.assertIn('task-5', serve._specialist_escalated)

    def test_one_strike_triggers_escalate_immediately(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._config(tmp)
            for action in ('quality_gate_reject', 'work_item_abandoned',
                           'task_parked_gate_refused', 'task_completion_refused',
                           'failed_work_requeued', 'content_run_abandoned'):
                _reset_specialist_state()
                with unittest.mock.patch.object(serve, 'log_action'), \
                     unittest.mock.patch.object(
                         serve, '_specialist_seed_from_action_log'):
                    serve._specialist_observe_action(
                        None, action, {'taskId': f'task-{action}'})
                self.assertIn(f'task-{action}', serve._specialist_escalated)

    def test_operator_escalate_and_deescalate_lists(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._config(tmp, escalate=['task-9'])
            with unittest.mock.patch.object(serve, 'log_action'), \
                 unittest.mock.patch.object(
                     serve, '_specialist_seed_from_action_log'):
                serve._specialist_apply_operator_lists()
            self.assertIn('task-9', serve._specialist_escalated)
            self._config(tmp, escalate=[], deescalate=['task-9'])
            with unittest.mock.patch.object(serve, 'log_action'), \
                 unittest.mock.patch.object(
                     serve, '_specialist_seed_from_action_log'):
                serve._specialist_apply_operator_lists()
            self.assertNotIn('task-9', serve._specialist_escalated)

    def test_malformed_config_disables_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._config(tmp, raw={'not': 'valid shape'})
            serve._FREE_POOL_ACTOR_TEAM.set('june')
            self.assertIsNone(serve._specialist_flash_pick('low'))
            self._config(tmp, raw=None)
            with open(serve._SPECIALIST_CONFIG_PATH, 'w', encoding='utf-8') as fh:
                fh.write('{not json')
            _reset_specialist_state()
            self.assertIsNone(serve._specialist_flash_pick('low'))

    def test_missing_flash_model_disables_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._config(tmp, flash='')
            serve._FREE_POOL_ACTOR_TEAM.set('june')
            self.assertIsNone(serve._specialist_flash_pick('low'))

    def test_task_id_key_spellings(self):
        for key in ('taskId', 'task', 'task_id'):
            self.assertEqual(serve._specialist_task_id_from_json(
                json.dumps({key: 'task-77'})), 'task-77')
        self.assertIsNone(serve._specialist_task_id_from_json(
            json.dumps({'title': 'x'})))
        self.assertIsNone(serve._specialist_task_id_from_json('not json'))


if __name__ == '__main__':
    unittest.main()
