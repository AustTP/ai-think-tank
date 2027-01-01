"""Tests for the same-model pivot suppression guard (DEV-554)."""

from types import SimpleNamespace

from world.pivot_guard import (
    filter_noop_pivots,
    is_same_model_pivot,
    normalise_model_name,
)


def test_normalise_trims_and_lowercases():
    assert normalise_model_name("  GPT-4o \n") == "gpt-4o"


def test_normalise_non_string_is_empty():
    assert normalise_model_name(None) == ""
    assert normalise_model_name(42) == ""


def test_identical_models_is_noop():
    assert is_same_model_pivot("gpt-4o", "gpt-4o") is True


def test_case_and_whitespace_only_difference_is_noop():
    assert is_same_model_pivot(" GPT-4o ", "gpt-4O") is True


def test_different_models_is_a_real_pivot():
    assert is_same_model_pivot("gpt-4o", "gpt-4o-mini") is False


def test_missing_source_is_never_a_noop():
    assert is_same_model_pivot(None, "gpt-4o") is False
    assert is_same_model_pivot("", "gpt-4o") is False


def test_filter_drops_noop_dict_pivots_and_keeps_rest():
    pivots = [
        {"source_model": "gpt-4o", "destination_model": "GPT-4O"},
        {"source_model": "gpt-4o", "destination_model": "claude-3"},
    ]
    kept = filter_noop_pivots(pivots)
    assert kept == [
        {"source_model": "gpt-4o", "destination_model": "claude-3"}
    ]


def test_filter_supports_attribute_pivots_and_preserves_order():
    first = SimpleNamespace(source_model="a", destination_model="a")
    second = SimpleNamespace(source_model="a", destination_model="b")
    third = {"source_model": "c", "destination_model": "c"}
    assert filter_noop_pivots([first, second, third]) == [second]


def test_filter_keeps_entries_without_source_model():
    pivot = {"destination_model": "gpt-4o"}
    assert filter_noop_pivots([pivot]) == [pivot]


def test_filter_empty_input():
    assert filter_noop_pivots([]) == []
