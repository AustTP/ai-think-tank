"""Supervisor budget autopilot tests (serve_parts/452_supervisor_budget_
autopilot.py): candidate selection, prompts, parsers, the clamp window,
the two-phase step/apply choreography with decide/consult/grant injected,
and the fresh-read pass."""
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-supbudg-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
        COLAB_STANDBY_ENABLED=False,
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


def _exhausted(task_id='t1', **over):
    t = {'id': task_id, 'title': 'Ship the thing', 'status': 'failed',
         'budgetExhausted': True, '_budgetExhaustedNotified': True,
         'budgetUsd': 2.0, 'room': 'pressoffice',
         'taskType': 'report', 'assignedTo': 'julian',
         'failNote': 'out of budget', 'createdAt': 100}
    t.update(over)
    return t


def _state(task):
    return {'tasks': {task['id']: task}}


class Candidates(unittest.TestCase):
    def test_filters_and_orders(self):
        state = {'tasks': {
            'ok': _exhausted('ok'),                       # eligible
            'notified': _exhausted('notified',
                                   _budgetExhaustedNotified=False),  # skip
            'decided': _exhausted('decided',
                                  _supervisorBudgetDecision={'x': 1}),  # skip
            'granted': _exhausted('granted',
                                  budgetGrants=[{'usd': 1}]),  # skip
            'open': _exhausted('open', status='failed',
                               budgetExhausted=False),    # not exhausted
            'nondict': 'x',
        }}
        out = serve._supervisor_budget_candidates(state)
        self.assertEqual([t['id'] for t in out], ['ok'])

    def test_oldest_first_and_pass_cap(self):
        tasks = {}
        for i in range(5):
            t = _exhausted(f't{i}', budgetExhaustedAtMs=i * 100)
            tasks[f't{i}'] = t
        out = serve._supervisor_budget_candidates({'tasks': tasks})
        self.assertEqual([t['id'] for t in out],
                         ['t0', 't1', 't2'])   # cap 3, oldest first


class ContextAndParsers(unittest.TestCase):
    def test_context_shapes_with_worker(self):
        task = _exhausted()
        text = serve._supervisor_budget_context(
            {'tasks': {}}, task, 1.5, 12,
            worker={'completed': 'draft done', 'whyOver': 'too many rounds',
                    'moreBudgetUsd': 2.5})
        self.assertIn('"Ship the thing"', text)
        self.assertIn('draft done', text)
        self.assertIn('$2.50', text)
        self.assertIn('"grant" or "close"', text)

    def test_context_without_worker_says_record_only(self):
        text = serve._supervisor_budget_context({'tasks': {}},
                                                _exhausted(), 1.5, 12)
        self.assertIn('could not be consulted', text)

    def test_worker_prompt_with_followup(self):
        base = serve._supervisor_budget_worker_prompt(_exhausted(), 1.0, 3)
        self.assertIn('You are julian', base)
        with_q = serve._supervisor_budget_worker_prompt(
            _exhausted(), 1.0, 3, question='what is missing?')
        self.assertIn('follow-up', with_q)

    def test_parse_worker_report(self):
        good = serve._parse_worker_report(
            'noise {"completed": "a", "whyOver": "b", "moreBudgetUsd": 3.5,'
            ' "reason": "r"} tail')
        self.assertEqual(good['moreBudgetUsd'], 3.5)
        self.assertEqual(good['completed'], 'a')
        self.assertIsNone(serve._parse_worker_report('{"more": }'))
        self.assertIsNone(serve._parse_worker_report('[1,2]'))
        self.assertIsNone(serve._parse_worker_report(None))
        neg = serve._parse_worker_report(
            '{"completed": "a", "moreBudgetUsd": -1}')
        self.assertIsNone(neg['moreBudgetUsd'])

    def test_parse_supervisor_decision(self):
        d = serve._parse_supervisor_decision(
            'x {"decision": "grant", "budgetUsd": 4.5, "reason": "real work"}')
        self.assertEqual(d['decision'], 'grant')
        self.assertEqual(d['budgetUsd'], 4.5)
        self.assertEqual(serve._parse_supervisor_decision('{"decision":'
                                                          ' "ask"}'),
                         None)
        ask = serve._parse_supervisor_decision(
            '{"action": "ask", "question": "what shipped?"}',
            allow_ask=True)
        self.assertEqual(ask, {'action': 'ask', 'question': 'what shipped?'})
        self.assertIsNone(serve._parse_supervisor_decision(
            '{"action": "ask", "question": "  "}', allow_ask=True))
        self.assertIsNone(serve._parse_supervisor_decision(None))

    def test_clamped_grant_amount(self):
        task = _exhausted(budgetUsd=2.0)
        spent = 1.0
        # Director named too little: floored just above spend.
        self.assertEqual(serve._clamped_grant_amount(
            task, spent, 0.01), 1.05)
        # Director named too much: hard cap 5.
        self.assertEqual(serve._clamped_grant_amount(
            task, spent, 99.0), 5.0)
        # Director named none: default = max(2x spend, 1.5x ceiling, low,
        # spend + worker ask).
        # default = max(2x spend, 1.5x ceiling, low, spend + worker ask);
        # 1.5x the ceiling wins at 3.0.
        self.assertEqual(serve._clamped_grant_amount(
            task, spent, None, worker_more=1.2), 3.0)
        self.assertEqual(serve._clamped_grant_amount(
            task, spent, None), 3.0)


class StepPhase1(unittest.TestCase):
    def test_no_candidates_returns_zero(self):
        self.assertEqual(serve._supervisor_budget_step({'tasks': {}}), 0)

    def test_cooldown_blocks(self):
        state = _state(_exhausted())
        task = state['tasks']['t1']
        task['_supervisorBudgetLlm'] = {
            'attempts': 0, 'lastAtMs': int(serve.time.time() * 1000)}
        with unittest.mock.patch.object(serve, '_task_budget_spent',
                                        return_value=(1.0, 4)) as spent:
            self.assertEqual(serve._supervisor_budget_step(state), 0)
        spent.assert_not_called()

    def test_attempt_budget_defers_to_human(self):
        state = _state(_exhausted())
        task = state['tasks']['t1']
        task['_supervisorBudgetLlm'] = {
            'attempts': serve.SUPERVISOR_BUDGET_MAX_LLM_ATTEMPTS,
            'lastAtMs': 0}
        saved = []
        logs = []
        with unittest.mock.patch.object(serve, 'log_action',
                                        side_effect=lambda *a, **k:
                                        logs.append(a)), \
                unittest.mock.patch.object(
                    serve, '_task_budget_spent',
                    side_effect=AssertionError('must not call')):
            out = serve._supervisor_budget_step(
                state, decide=lambda *a: (_ for _ in ()).throw(
                    AssertionError('no model')),
                save=lambda s: saved.append(s))
        self.assertEqual(out, 1)
        self.assertEqual(task['_supervisorBudgetDecision']['decision'],
                         'deferred')
        self.assertEqual(len(saved), 1)
        self.assertEqual(logs[0][1],
                         'supervisor_budget_autopilot_deferred')

    def test_decide_failure_records_retry(self):
        state = _state(_exhausted())
        task = state['tasks']['t1']
        with unittest.mock.patch.object(serve, '_task_budget_spent',
                                        return_value=(1.0, 4)):
            out = serve._supervisor_budget_step(
                state, decide=lambda *a, **k: None,
                consult=lambda *a, **k: None)
        self.assertEqual(out, 0)
        self.assertEqual(task['_supervisorBudgetLlm']['attempts'], 1)
        self.assertNotIn('_supervisorBudgetDecision', task)
        self.assertNotIn('_supervisorBudgetNegotiationDraft', task)

    def test_close_decision_stamps(self):
        state = _state(_exhausted())
        task = state['tasks']['t1']
        saved = []
        logs = []
        with unittest.mock.patch.object(serve, 'log_action',
                                        side_effect=lambda *a, **k:
                                        logs.append(a)), \
                unittest.mock.patch.object(serve, '_task_budget_spent',
                                           return_value=(1.0, 4)):
            out = serve._supervisor_budget_step(
                state,
                decide=lambda *a: {'decision': 'close',
                                   'reason': 'wrong direction'},
                consult=lambda *a, **k: None,
                save=lambda s: saved.append(s))
        self.assertEqual(out, 1)
        d = task['_supervisorBudgetDecision']
        self.assertEqual(d['decision'], 'close')
        self.assertIsNone(d['budgetUsd'])
        self.assertFalse(d['applied'])
        self.assertEqual(len(saved), 1)
        self.assertEqual(logs[0][1],
                         'supervisor_budget_autopilot_decided')

    def test_grant_clamps_named_amount(self):
        state = _state(_exhausted(budgetUsd=2.0))
        task = state['tasks']['t1']
        with unittest.mock.patch.object(serve, '_task_budget_spent',
                                        return_value=(1.0, 4)), \
                unittest.mock.patch.object(serve, 'log_action'):
            out = serve._supervisor_budget_step(
                state,
                decide=lambda *a: {'decision': 'grant',
                                   'budgetUsd': 50.0,
                                   'reason': 'real progress'},
                consult=lambda *a, **k: {
                    'completed': 'half', 'whyOver': 'long',
                    'moreBudgetUsd': 2.0, 'reason': 'need two more'})
        d = task['_supervisorBudgetDecision']
        self.assertEqual(d['decision'], 'grant')
        self.assertEqual(d['budgetUsd'], 5.0)
        self.assertEqual(d['workerEstimateUsd'], 2.0)

    def test_ask_round_concludes(self):
        state = _state(_exhausted())
        task = state['tasks']['t1']
        decisions = [
            {'action': 'ask', 'question': 'what shipped?'},
            {'decision': 'grant', 'budgetUsd': 3.0, 'reason': 'go'},
        ]
        consults = [
            {'completed': 'c1', 'whyOver': 'w1', 'moreBudgetUsd': 1.0,
             'reason': 'first report'},
            {'completed': 'c2', 'whyOver': 'w2', 'moreBudgetUsd': 1.5,
             'reason': 'reply to director'},
        ]
        with unittest.mock.patch.object(serve, '_task_budget_spent',
                                        return_value=(1.0, 4)), \
                unittest.mock.patch.object(serve, 'log_action'):
            out = serve._supervisor_budget_step(
                state,
                decide=lambda *a, **k: decisions.pop(0),
                consult=lambda *a, **k: consults.pop(0))
        self.assertEqual(out, 1)
        d = task['_supervisorBudgetDecision']
        self.assertEqual(d['decision'], 'grant')
        self.assertEqual(d['workerCompleted'], 'c2')
        sides = [r['side'] for r in d['negotiation']]
        self.assertEqual(sides, ['worker', 'director', 'worker'])


class ApplyPhase2(unittest.TestCase):
    def _decided(self, decision):
        task = _exhausted()
        task['_supervisorBudgetDecision'] = dict(decision, applied=False)
        return {'tasks': {'t1': task}}

    def test_no_decisions_returns_zero(self):
        self.assertEqual(serve._supervisor_budget_apply({'tasks': {}}), 0)

    def test_human_grant_racing_in_is_respected(self):
        task = _exhausted()
        task['budgetGrants'] = [{'usd': 2.0}]
        task['_supervisorBudgetDecision'] = {'decision': 'grant',
                                             'budgetUsd': 5.0,
                                             'applied': False}
        state = {'tasks': {'t1': task}}
        saved = []
        with unittest.mock.patch.object(
                serve, 'supervisor_grant_budget',
                side_effect=AssertionError('must not grant')) as grant:
            out = serve._supervisor_budget_apply(
                state, save=lambda s: saved.append(s))
        self.assertEqual(out, 1)
        grant.assert_not_called()
        self.assertTrue(task['_supervisorBudgetDecision']['applied'])
        self.assertTrue(
            task['_supervisorBudgetDecision']['humanGrantObserved'])

    def test_close_stamps_failnote(self):
        task = _exhausted()
        task['_supervisorBudgetDecision'] = {'decision': 'close',
                                             'reason': 'unneeded',
                                             'applied': False}
        state = {'tasks': {'t1': task}}
        saved = []
        with unittest.mock.patch.object(serve, 'supervisor_grant_budget'):
            out = serve._supervisor_budget_apply(
                state, save=lambda s: saved.append(s))
        self.assertEqual(out, 1)
        self.assertIn('Supervisor closed it: unneeded', task['failNote'])
        self.assertTrue(task['_supervisorBudgetDecision']['applied'])
        self.assertEqual(len(saved), 1)

    def _with_director(self):
        import sim
        return unittest.mock.patch.object(
            sim, '_task_owner_director', return_value='alice')

    def test_grant_goes_through_desk_tool(self):
        task = _exhausted(budgetUsd=2.0)
        task['_supervisorBudgetDecision'] = {
            'decision': 'grant', 'budgetUsd': 5.0, 'applied': False,
            'reason': 'real progress', 'workerEstimateUsd': 1.5,
            'workerCompleted': 'draft shipped'}
        state = {'tasks': {'t1': task}}
        with self._with_director(), \
                unittest.mock.patch.object(
                    serve, 'supervisor_grant_budget',
                    return_value=(True, 'granted')) as grant, \
                unittest.mock.patch.object(serve, 'log_action'):
            out = serve._supervisor_budget_apply(state)
        self.assertEqual(out, 1)
        self.assertTrue(task['_supervisorBudgetDecision']['applied'])
        self.assertTrue(task['_supervisorBudgetDecision']['grantOk'])
        self.assertEqual(grant.call_args[0][1], 't1')
        self.assertEqual(grant.call_args[0][2], 5.0)
        self.assertIn('ceiling $5.00', grant.call_args[0][3])
        self.assertIn('draft shipped', grant.call_args[0][3])

    def test_desk_refusal_recorded(self):
        task = _exhausted(budgetUsd=2.0)
        task['_supervisorBudgetDecision'] = {
            'decision': 'grant', 'budgetUsd': 5.0, 'applied': False,
            'reason': 'real progress'}
        state = {'tasks': {'t1': task}}
        with self._with_director(), \
                unittest.mock.patch.object(
                    serve, 'supervisor_grant_budget',
                    return_value=(False, 'team not found')):
            out = serve._supervisor_budget_apply(state)
        d = task['_supervisorBudgetDecision']
        self.assertTrue(d['applied'])
        self.assertFalse(d['grantOk'])
        self.assertIn('desk tool refused: team not found', d['reason'])


class FreshReadPass(unittest.TestCase):
    def test_pass_runs_two_fresh_reads(self):
        reads = []

        def fake_state():
            reads.append(1)
            return {'tasks': {}}
        with unittest.mock.patch.object(serve, 'get_state_from_db',
                                        side_effect=fake_state), \
                unittest.mock.patch.object(serve, 'save_state_to_db'), \
                unittest.mock.patch.object(
                    serve, '_supervisor_budget_step', return_value=0), \
                unittest.mock.patch.object(
                    serve, '_supervisor_budget_apply', return_value=0):
            self.assertEqual(serve._supervisor_budget_autopilot_pass(), 0)
        self.assertEqual(len(reads), 2)


class ModelIntegration(unittest.TestCase):
    def test_decide_uses_mid_tier_and_parses(self):
        state = _state(_exhausted())
        task = state['tasks']['t1']
        with unittest.mock.patch.object(serve, '_task_budget_spent',
                                        return_value=(1.0, 4)), \
                unittest.mock.patch.object(
                    serve, '_mid_tier_slug', return_value='mid-model'), \
                unittest.mock.patch.object(
                    serve, '_low_tier_slug', return_value='low-model') as low, \
                unittest.mock.patch.object(
                    serve, '_call_openrouter_sync',
                    return_value={'choices': [{'message': {'content':
                        '{"decision": "close", "reason": "no value"}'}}]}) as call:
            out = serve._supervisor_budget_decide(state, task)
        low.assert_not_called()
        self.assertEqual(call.call_args[0][0], 'mid-model')
        self.assertEqual(out['decision'], 'close')

    def test_worker_consult_uses_low_tier(self):
        state = _state(_exhausted())
        task = state['tasks']['t1']
        with unittest.mock.patch.object(serve, '_task_budget_spent',
                                        return_value=(1.0, 4)), \
                unittest.mock.patch.object(
                    serve, '_low_tier_slug', return_value='low-model'), \
                unittest.mock.patch.object(
                    serve, '_call_openrouter_sync',
                    return_value={'choices': [{'message': {'content':
                        '{"completed": "draft", "whyOver": "long",'
                        ' "moreBudgetUsd": 2, "reason": "r"}'}}]}):
            out = serve._supervisor_budget_worker_consult(state, task, 1.0, 4)
        self.assertEqual(out['moreBudgetUsd'], 2.0)

    def test_no_model_returns_none(self):
        with unittest.mock.patch.object(serve, '_low_tier_slug',
                                        return_value=None), \
                unittest.mock.patch.object(serve, '_mid_tier_slug',
                                           return_value=None):
            self.assertIsNone(serve._supervisor_budget_decide(
                {'tasks': {}}, _exhausted()))
            self.assertIsNone(serve._supervisor_budget_worker_consult(
                {'tasks': {}}, _exhausted(), 1.0, 4))
