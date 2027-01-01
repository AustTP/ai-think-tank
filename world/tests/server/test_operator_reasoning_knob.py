"""The operator's reasoning knob (2027-01-01): OPERATOR_REASONING=on lets
the non-tier models use hidden reasoning; the default 'off' keeps it
disabled. Either way the half-budget cap holds, so the cost ceiling does
not move -- 'on' buys depth, not tokens.
"""
import os
import sys
import unittest.mock as mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402


def _capture(body):
    return {'choices': [{'message': {'content': 'ok'}}],
            'usage': {'cost': 0.0}}


def _call():
    captured = []

    def _post(body, provider=None):
        captured.append(body)
        return _capture(body)

    with mock.patch.object(serve, '_model_provider_for', return_value=None), \
            mock.patch.object(serve, '_leg_pivot_provider', return_value=None), \
            mock.patch.object(serve, '_credits_free_floor_reached',
                              return_value=False), \
            mock.patch.object(serve, '_think_tank_spend_cap_exceeded',
                              return_value=False), \
            mock.patch.object(serve, '_api_key_is_broken',
                              return_value=False), \
            mock.patch.object(serve, '_low_paid_blocked', return_value=None), \
            mock.patch.object(serve, 'is_model_circuit_broken',
                              return_value=False), \
            mock.patch.object(serve, '_reasoning_band_slugs',
                              return_value=set()), \
            mock.patch.object(serve, 'record_model_result',
                              lambda *a, **k: None), \
            mock.patch.object(serve, '_accrue_spend', lambda *a, **k: None), \
            mock.patch.object(serve, '_accrue_task_spend',
                              lambda *a, **k: None), \
            mock.patch.object(serve, '_openrouter_chat_post',
                              side_effect=_post):
        serve._call_openrouter_once_sync(
            'some-non-tier-model',
            [{'role': 'user', 'content': 'q'}], 100)
    return captured[0]


def test_default_off_requests_reasoning_disabled_with_the_cap():
    body = _call()
    assert body['reasoning'] == {'enabled': False, 'max_tokens': 50}


def test_on_lets_the_model_reason_within_the_same_cap():
    with mock.patch.dict(os.environ, {'OPERATOR_REASONING': 'on'}):
        body = _call()
    assert body['reasoning'] == {'max_tokens': 50}, \
        'enabled reasoning, but the half-budget cap still bounds the cost'


def test_any_other_value_reads_as_off():
    for value in ('off', '', '0', 'no'):
        with mock.patch.dict(os.environ, {'OPERATOR_REASONING': value}):
            assert serve._operator_reasoning_on() is False, value


def test_helper_is_case_insensitive_and_trims():
    with mock.patch.dict(os.environ, {'OPERATOR_REASONING': 'ON '}):
        assert serve._operator_reasoning_on() is True


def test_helper_accepts_common_truthy_spellings():
    with mock.patch.dict(os.environ, {'OPERATOR_REASONING': 'True'}):
        assert serve._operator_reasoning_on() is True
    with mock.patch.dict(os.environ, {'OPERATOR_REASONING': 'yes'}):
        assert serve._operator_reasoning_on() is True
