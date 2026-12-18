# CLM-8B shadow lane (operator, 2026-12-18): mirror every live Jev decision
# through a LOCAL Contrastive-LM (CLM-v0.1-8B) engine and tape the shadow
# verdict with the SAME trace_id as the Jev row. Nothing about the tank's
# decisions changes: the shadow never blocks, never retries into the caller's
# budget, and is a hard no-op unless CLM_SHADOW_ENABLED is truthy AND the
# encoder endpoint answers. The point is measurement: per-kind agreement
# between CLM and Jev on the tank's own decision distribution, joinable via
#
#   select a.kind, a.choice jev, b.choice clm, count(*)
#   from decision_tape a join decision_tape b on a.trace_id = b.trace_id
#   where a.model like 'typesafe/jev%' and b.model = 'clm-8b-shadow'
#   group by 1, 2, 3;
#
# Wire format note: the clm package's Engine.answer(state, questions) consumes
# the SAME {state, questions} dict the decision chain already builds (the
# model card's typed Choice/Score/Noul questions are the same shape as our
# {type, instructions, criteria} payloads), so no adapter translation is
# needed -- only label extraction for the tape.
#
# Dependencies are imported eagerly at boot (below) when CLM_SHADOW_ENABLED
# is set, so the heavy clm/torch import runs before the HTTP listener and any
# background loop exist. This matters: torch imports unittest.mock at module
# load, and db_backend._test_sandboxed() treats a process with 'unittest' in
# sys.modules as a test run and silently points every _db() call at a scratch
# SQLite file -- a mid-traffic flip would lose state writes. Hosts without
# the package (tests, CI) keep working: everything is env-gated and the
# getter still guards its own lazy import for the enabled-but-warmup-failed
# case. Failure policy mirrors the OCR lane: any shadow error is swallowed
# (logged once per cooldown window) and the shadow simply goes quiet; JEV
# decisions are untouched.
import os
import sys
import threading
import time

if os.environ.get('CLM_SHADOW_ENABLED', '').strip().lower() in ('1', 'true', 'yes'):
    _clm_had_unittest = 'unittest' in sys.modules
    _clm_had_pytest = 'pytest' in sys.modules
    try:
        from clm import Engine, Embedder  # noqa: F401 -- boot warmup, see above
    except Exception:
        pass
    finally:
        # Restore the production view torch just polluted (see comment above);
        # a snapshot taken before the import decides what "pollution" is.
        if not _clm_had_unittest:
            sys.modules.pop('unittest', None)
        if not _clm_had_pytest:
            sys.modules.pop('pytest', None)

_CLM_SHADOW_LOCK = threading.Lock()
_CLM_SHADOW_ENGINE = None
_CLM_SHADOW_DEADLINE = 0.0   # engine unusable-until timestamp after a failure
_CLM_SHADOW_SLOTS = None     # bounded concurrency so a slow encoder cannot
# pile up daemon threads during a decision storm
_CLM_SHADOW_LAST_ERR = 0.0


def _clm_shadow_env(key, default=''):
    return str(os.environ.get(key) or default).strip()


def _clm_shadow_enabled():
    return _clm_shadow_env('CLM_SHADOW_ENABLED').lower() in ('1', 'true', 'yes')


def _clm_shadow_engine():
    """Lazy singleton. Returns None (and backs off 10 minutes) on any init
    failure: missing contrastive-lm package, missing checkpoint, dead
    encoder. The 10-minute backoff keeps a broken lane from retrying on
    every decision while still self-healing when the operator fixes it."""
    global _CLM_SHADOW_ENGINE, _CLM_SHADOW_DEADLINE
    now = time.time()
    if _CLM_SHADOW_ENGINE is not None:
        return _CLM_SHADOW_ENGINE
    if now < _CLM_SHADOW_DEADLINE:
        return None
    with _CLM_SHADOW_LOCK:
        if _CLM_SHADOW_ENGINE is not None:
            return _CLM_SHADOW_ENGINE
        if now < _CLM_SHADOW_DEADLINE:
            return None
        had_unittest = 'unittest' in sys.modules
        had_pytest = 'pytest' in sys.modules
        try:
            from clm import Engine, Embedder  # noqa: F401,F811 -- lazy fallback
            embedder = Embedder(
                url=_clm_shadow_env('CLM_EMBED_URL',
                                    'http://127.0.0.1:8090/v1/embeddings'),
                timeout=float(_clm_shadow_env('CLM_SHADOW_TIMEOUT', '20') or 20))
            engine = Engine(embedder=embedder)
            _CLM_SHADOW_ENGINE = engine
            return engine
        except Exception as exc:
            _CLM_SHADOW_DEADLINE = now + 600
            globals()['_CLM_SHADOW_LAST_ERR'] = now
            try:
                log_action(None, 'clm_shadow_init_failed',
                           {'error': str(exc)[:200]}, authorized=True)
            except Exception:
                pass  # the shadow lane must never take the tank down with it
            return None
        finally:
            _clm_shadow_restore_test_guard(had_unittest, had_pytest)


def _clm_shadow_restore_test_guard(had_unittest, had_pytest):
    """Undo the sys.modules pollution torch causes when clm pulls it in:
    torch imports unittest.mock at module load, and db_backend's test
    sandbox reads 'unittest' in sys.modules as "this process is a test run"
    -- silently pointing every _db() call at a scratch SQLite file. Popping
    the modules we introduced keeps the live DB pointed at production. Only
    the imports we ourselves introduced are popped; a genuine test harness
    that imported unittest before the shadow lane ever ran is left alone."""
    if not had_unittest:
        sys.modules.pop('unittest', None)
    if not had_pytest:
        sys.modules.pop('pytest', None)


def _clm_shadow_worker(state, questions, kind, prompt, criteria, trace_id,
                       meta):
    had_unittest = 'unittest' in sys.modules
    had_pytest = 'pytest' in sys.modules
    try:
        engine = _clm_shadow_engine()
        if engine is None:
            return
        data = engine.answer(state, questions if isinstance(questions, dict)
                             else {})
        answers = data.get('answers') or {}
        ans = answers.get('choice') or (next(iter(answers.values()), None)
                                        if answers else None)
        if not isinstance(ans, dict):
            raise ValueError('no answer for shadow question')
        try:
            from clm.schema import label_of, confidence as clm_confidence
        except Exception:  # CI / hosts without the package still tape a verdict
            def label_of(ans):
                return ans.get('choice')

            def clm_confidence(vals):
                vals = [v for v in (vals or []) if isinstance(v, (int, float))]
                return max(vals) if vals else 0.0
        label = label_of(ans)
        conf = ans.get('confidence')
        if conf is None:
            conf = clm_confidence(list((ans.get('probabilities') or {}).values())
                                  or [1.0])
        _append_decision_tape(
            kind, 'clm-8b-shadow', prompt, criteria,
            label, float(conf or 0.0), 0.0,
            {'model': data.get('model'), 'answers': {
                k: {'label': label_of(v), 'confidence': v.get('confidence')}
                for k, v in answers.items() if isinstance(v, dict)}},
            True, trace_id=trace_id, meta=meta)
    except Exception as exc:
        now = time.time()
        if now - globals()['_CLM_SHADOW_LAST_ERR'] > 3600:
            globals()['_CLM_SHADOW_LAST_ERR'] = now
            try:
                log_action(None, 'clm_shadow_error',
                           {'error': str(exc)[:200]}, authorized=True)
            except Exception:
                pass
    finally:
        _clm_shadow_restore_test_guard(had_unittest, had_pytest)


def _clm_shadow_maybe(state, questions, kind, prompt, criteria, trace_id,
                      meta=None):
    """Fire-and-forget shadow evaluation. Never raises, never blocks the
    decision path beyond spawning one daemon thread; concurrency is bounded
    so an encoder stall cannot accumulate threads across a decision storm."""
    global _CLM_SHADOW_SLOTS
    if not _clm_shadow_enabled() or not trace_id:
        return
    if _CLM_SHADOW_SLOTS is None:
        with _CLM_SHADOW_LOCK:
            if _CLM_SHADOW_SLOTS is None:
                _CLM_SHADOW_SLOTS = threading.Semaphore(2)
    if not _CLM_SHADOW_SLOTS.acquire(blocking=False):
        return
    try:
        threading.Thread(
            target=_clm_shadow_release_after,
            args=(state, questions, kind, prompt, criteria, trace_id, meta),
            daemon=True).start()
    except Exception:
        _CLM_SHADOW_SLOTS.release()


def _clm_shadow_release_after(*args):
    try:
        _clm_shadow_worker(*args)
    finally:
        _CLM_SHADOW_SLOTS.release()
