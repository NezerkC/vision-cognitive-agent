"""Unit tests for the pure context budget (trim oldest non-system messages to fit)."""

import pytest

from core.domain.context_budget import estimate_tokens, fit_messages


def msg(role, chars):
    return {"role": role, "content": "x" * chars}


@pytest.mark.unit
@pytest.mark.parametrize(("text", "tokens"), [("", 0), ("abcd", 1), ("abcde", 2), ("x" * 400, 100)])
def test_estimate_tokens_is_chars_over_four_rounded_up(text, tokens):
    assert estimate_tokens(text) == tokens


@pytest.mark.unit
def test_messages_within_budget_are_untouched():
    messages = [msg("system", 40), msg("user", 40)]

    kept, dropped = fit_messages(messages, budget=100)

    assert kept == messages
    assert dropped == 0


@pytest.mark.unit
def test_oldest_non_system_messages_are_dropped_first():
    system, old, mid, last = msg("system", 40), msg("user", 400), msg("assistant", 40), msg("user", 40)

    kept, dropped = fit_messages([system, old, mid, last], budget=40)

    assert kept == [system, mid, last]
    assert dropped == 1


@pytest.mark.unit
def test_system_and_latest_message_are_always_kept():
    system, old, last = msg("system", 400), msg("user", 40), msg("user", 400)

    kept, dropped = fit_messages([system, old, last], budget=10)

    assert kept == [system, last]
    assert dropped == 1


@pytest.mark.unit
def test_list_content_parts_are_estimated_by_their_text():
    parts = {"role": "user", "content": [{"type": "text", "text": "x" * 400}, {"type": "image_url"}]}
    last = msg("user", 4)

    kept, dropped = fit_messages([parts, last], budget=10)

    assert kept == [last]
    assert dropped == 1


@pytest.mark.unit
def test_estimator_is_swappable():
    messages = [msg("user", 4), msg("user", 4)]

    kept, _ = fit_messages(messages, budget=1, estimate=lambda text: 1)

    assert kept == [messages[-1]]


@pytest.mark.unit
def test_input_list_is_not_mutated():
    messages = [msg("user", 400), msg("user", 4)]

    fit_messages(messages, budget=5)

    assert len(messages) == 2
