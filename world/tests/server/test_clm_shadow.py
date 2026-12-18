"""CLM-8B shadow lane (operator, 2026-12-18): every live Jev decision is
mirrored through a LOCAL Contrastive-LM engine and taped under the SAME
trace_id, so per-kind agreement against Jev is one SQL join. The shadow must
be a strict no-op unless CLM_SHADOW_ENABLED is set, must never block or break
the decision path, and must degrade silently when the encoder/package is
missing. These tests pin that contract.
"""
import os
import sys
import threading
import types
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve  # noqa: E402

STATE = {'text': 'Customer charged twice, nobody answers the phone'}
QUESTIONS = {'choice': {'type': 'choice',
                        'instructions': 'Route this complaint.',
                        'criteria': {'billing': 'Charges, refunds',
                                     'technical': 'Bugs and outages'}}}


def _reset():
    serve._CLM_SHADOW_ENGINE = None
    serve._CLM_SHADOW_DEADLINE = 0.0
    serve._CLM_SHADOW_SLOTS = None
    serve._CLM_SHADOW_LAST_ERR = 0.0


def _fake_engine(choice='billing', conf=0.77):
    eng = unittest.mock.MagicMock()
    eng.answer.return_value = {
        'model': 'clm-8b',
        'answers': {'choice': {'type': 'choice', 'choice': choice,
                               'confidence': conf,
                               'probabilities': {choice: 0.9,
                                                 'other': 0.1}}}}
    return eng


class ClmShadowGate(unittest.TestCase):
    def setUp(self):
        _reset()
        self.addCleanup(_reset)

    def test_off_by_default_is_a_hard_noop(self):
        os.environ.pop('CLM_SHADOW_ENABLED', None)
        with unittest.mock.patch.object(serve, '_append_decision_tape') as tape:
            serve._clm_shadow_maybe(STATE, QUESTIONS, 'groom',
                                    'Route this complaint.', {}, 'trace-1')
        tape.assert_not_called()

    def test_worker_tapes_shadow_row_with_shared_trace_id(self):
        captured = {}

        def fake_tape(kind, model, prompt, criteria, choice, confidence,
                      cost, raw, ok, trace_id=None, meta=None):
            captured.update(kind=kind, model=model, choice=choice,
                            confidence=confidence, cost=cost, ok=ok,
                            trace_id=trace_id, meta=meta)

        with unittest.mock.patch.object(serve, '_append_decision_tape',
                                        fake_tape), \
                unittest.mock.patch.object(serve, '_CLM_SHADOW_ENGINE',
                                           _fake_engine(), create=True):
            serve._clm_shadow_worker(STATE, QUESTIONS, 'groom',
                                     'Route this complaint.',
                                     {'billing': 'x'}, 'trace-9', None)
        self.assertEqual(captured.get('model'), 'clm-8b-shadow')
        self.assertEqual(captured.get('choice'), 'billing')
        self.assertAlmostEqual(captured.get('confidence'), 0.77, places=6)
        self.assertEqual(captured.get('cost'), 0.0)
        self.assertTrue(captured.get('ok'))
        self.assertEqual(captured.get('trace_id'), 'trace-9')
        self.assertEqual(captured.get('kind'), 'groom')


class ClmShadowFailure(unittest.TestCase):
    def setUp(self):
        _reset()
        self.addCleanup(_reset)

    def test_worker_swallows_engine_errors(self):
        bad = _fake_engine()
        bad.answer.side_effect = RuntimeError('embedder unreachable')
        with unittest.mock.patch.object(serve, '_append_decision_tape') as tape, \
                unittest.mock.patch.object(serve, '_CLM_SHADOW_ENGINE', bad,
                                           create=True):
            serve._clm_shadow_worker(STATE, QUESTIONS, 'grade', 'i', {},
                                     'trace-2', None)
        tape.assert_not_called()

    def test_init_failure_sets_backoff_and_returns_none(self):
        hit = {'boom': False}

        def boom(*a, **k):
            hit['boom'] = True
            raise ImportError('encoder down')

        stub = types.ModuleType('clm')
        stub.Engine = boom
        stub.Embedder = boom
        sys.modules['clm'] = stub
        try:
            out = serve._clm_shadow_engine()
        finally:
            sys.modules.pop('clm', None)
        self.assertTrue(hit['boom'])
        self.assertIsNone(out)
        self.assertGreater(serve._CLM_SHADOW_DEADLINE, 0)

    def test_backoff_window_blocks_engine_reinit(self):
        serve._CLM_SHADOW_DEADLINE = serve.time.time() + 600
        self.assertIsNone(serve._clm_shadow_engine())


class ClmShadowConcurrency(unittest.TestCase):
    def setUp(self):
        _reset()
        self.addCleanup(_reset)

    def test_slots_cap_spawned_threads(self):
        os.environ['CLM_SHADOW_ENABLED'] = '1'
        serve._CLM_SHADOW_SLOTS = threading.Semaphore(1)
        release = threading.Event()
        worker = unittest.mock.MagicMock(
            side_effect=lambda *a: release.wait(timeout=5))
        with unittest.mock.patch.object(serve, '_clm_shadow_worker', worker):
            serve._clm_shadow_maybe(STATE, QUESTIONS, 'grade', 'i', {}, 't1')
            serve._clm_shadow_maybe(STATE, QUESTIONS, 'grade', 'i', {}, 't2')
            release.set()
            # Let the first worker's thread finish and release its slot.
            for _ in range(50):
                if worker.call_count and serve._CLM_SHADOW_SLOTS._value:
                    break
                serve.time.sleep(0.05)
            serve._clm_shadow_maybe(STATE, QUESTIONS, 'grade', 'i', {}, 't3')
        self.assertEqual(worker.call_count, 2)


class ClmShadowEnvDefaults(unittest.TestCase):
    def setUp(self):
        os.environ.pop('CLM_EMBED_URL', None)
        os.environ.pop('CLM_SHADOW_TIMEOUT', None)

    def test_unset_keys_get_their_documented_defaults(self):
        # The 2026-12-18 live smoke caught _clm_shadow_env ignoring its
        # default: the Embedder booted with url='' and every shadow decision
        # died on "Invalid URL ''". Pin the default behavior.
        self.assertEqual(serve._clm_shadow_env('CLM_EMBED_URL',
                        'http://127.0.0.1:8090/v1/embeddings'),
                        'http://127.0.0.1:8090/v1/embeddings')
        self.assertEqual(serve._clm_shadow_env('CLM_SHADOW_TIMEOUT', '20'), '20')
        os.environ['CLM_EMBED_URL'] = 'http://x/y'
        self.assertEqual(serve._clm_shadow_env('CLM_EMBED_URL', 'z'), 'http://x/y')
        os.environ['CLM_EMBED_URL'] = ''
        self.assertEqual(serve._clm_shadow_env('CLM_EMBED_URL', 'z'), 'z')


class ClmShadowTestGuard(unittest.TestCase):
    """torch (pulled in by clm) imports unittest at module load; db_backend
    reads that as "this is a test process" and silently points every _db()
    at a scratch SQLite file. The shadow lane must undo imports it caused
    and must not touch ones a real harness made first."""

    def setUp(self):
        _reset()
        self.addCleanup(_reset)

    def test_guard_pops_only_what_the_lane_introduced(self):
        # Under pytest itself 'unittest' is legitimately in sys.modules, so
        # pin the pop policy straight on the guard function: had=False pops,
        # had=True preserves (a real harness owns that entry). Whatever the
        # process had before the test is put back exactly as found --
        # yanking the real module mid-run breaks later `import unittest`.
        saved = sys.modules.get('unittest')
        try:
            sys.modules['unittest'] = types.ModuleType('fake-unittest')
            serve._clm_shadow_restore_test_guard(had_unittest=False,
                                                 had_pytest=True)
            self.assertNotIn('unittest', sys.modules)
            sys.modules['unittest'] = types.ModuleType('fake-unittest')
            serve._clm_shadow_restore_test_guard(had_unittest=False,
                                                 had_pytest=False)
            self.assertNotIn('unittest', sys.modules)
        finally:
            if saved is not None:
                sys.modules['unittest'] = saved
            else:
                sys.modules.pop('unittest', None)

    def test_guard_keeps_preexisting_imports(self):
        saved = sys.modules.get('unittest')
        try:
            sentinel = types.ModuleType('unittest')
            sys.modules['unittest'] = sentinel
            serve._clm_shadow_restore_test_guard(had_unittest=True,
                                                 had_pytest=True)
            self.assertIs(sys.modules.get('unittest'), sentinel)
        finally:
            if saved is not None:
                sys.modules['unittest'] = saved
            else:
                sys.modules.pop('unittest', None)
