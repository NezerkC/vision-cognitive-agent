"""Unit tests for confidence scorers (logprob, heuristic, and the default composite)."""

import math
from types import SimpleNamespace

import pytest

from core.adapters.confidence import (
    NEUTRAL_CONFIDENCE,
    DefaultConfidenceScorer,
    HeuristicConfidenceScorer,
    LogprobConfidenceScorer,
)


def response(content="Paris is the capital of France.", finish_reason="stop", logprobs=None):
    lp = None if logprobs is None else SimpleNamespace(content=[SimpleNamespace(logprob=v) for v in logprobs])
    choice = SimpleNamespace(message=SimpleNamespace(content=content), finish_reason=finish_reason, logprobs=lp)
    return SimpleNamespace(choices=[choice])


@pytest.mark.unit
def test_logprob_scorer_is_geometric_mean_probability():
    score = LogprobConfidenceScorer().score(response(logprobs=[math.log(0.5), math.log(0.5)]))

    assert score == pytest.approx(0.5)


@pytest.mark.unit
def test_logprob_scorer_accepts_dict_shaped_logprobs():
    raw = response()
    raw.choices[0].logprobs = {"content": [{"logprob": 0.0}, {"logprob": 0.0}]}

    assert LogprobConfidenceScorer().score(raw) == pytest.approx(1.0)


@pytest.mark.unit
@pytest.mark.parametrize("raw", [response(), response(logprobs=[]), SimpleNamespace(choices=[]), None])
def test_logprob_scorer_returns_none_without_logprobs(raw):
    assert LogprobConfidenceScorer().score(raw) is None


@pytest.mark.unit
@pytest.mark.parametrize(
    "raw",
    [
        response(content=""),
        response(content="   "),
        response(content=None),
        response(finish_reason="length"),
        response(content="I'm not sure, but maybe it is Lyon."),
        response(content="I cannot help with that request."),
        response(content="No estoy seguro de la respuesta."),
        response(content="Lo siento, no puedo ayudarte con eso."),
        None,
    ],
)
def test_heuristic_scorer_flags_low_confidence(raw):
    assert HeuristicConfidenceScorer().score(raw) < 0.5


@pytest.mark.unit
def test_heuristic_scorer_is_neutral_high_for_plain_answers():
    assert HeuristicConfidenceScorer().score(response()) == NEUTRAL_CONFIDENCE


@pytest.mark.unit
def test_default_scorer_prefers_logprobs_when_present():
    assert DefaultConfidenceScorer().score(response(logprobs=[math.log(0.3)])) == pytest.approx(0.3)


@pytest.mark.unit
def test_default_scorer_falls_back_to_heuristic_without_logprobs():
    assert DefaultConfidenceScorer().score(response()) == NEUTRAL_CONFIDENCE


@pytest.mark.unit
def test_default_scorer_red_flags_override_confident_logprobs():
    truncated = response(finish_reason="length", logprobs=[0.0, 0.0])

    assert DefaultConfidenceScorer().score(truncated) < 0.5
