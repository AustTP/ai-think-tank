"""Tests for the same-model pivot suppression filter (DEV-554)."""
import pytest

from world.pivot_filter import normalize_model_name, should_emit_pivot


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("gpt-4", "gpt-4"),
        ("GPT-4", "gpt-4"),
        ("  gpt-4  ", "gpt-4"),
        ("openai/gpt-4", "gpt-4"),
        ("OpenAI/GPT-4", "gpt-4"),
        (None, ""),
        ("", ""),
    ],
)
def test_normalize_model_name(raw, expected):
    assert normalize_model_name(raw) == expected


def test_equal_models_are_suppressed():
    assert should_emit_pivot("gpt-4", "gpt-4") is False


def test_provider_qualified_vs_bare_equal_is_suppressed():
    assert should_emit_pivot("openai/gpt-4", "GPT-4") is False


def test_case_and_whitespace_only_difference_is_suppressed():
    assert should_emit_pivot(" GPT-4 ", "gpt-4") is False


def test_different_models_still_pivot():
    assert should_emit_pivot("gpt-4", "claude-3") is True


def test_same_provider_different_model_still_pivots():
    assert should_emit_pivot("openai/gpt-4", "openai/gpt-4o") is True


def test_missing_destination_is_explicitly_not_a_pivot():
    assert should_emit_pivot("gpt-4", None) is False


def test_missing_source_is_explicitly_not_a_pivot():
    assert should_emit_pivot(None, "gpt-4") is False


def test_unknown_empty_models_are_not_a_pivot():
    assert should_emit_pivot("", "") is False
