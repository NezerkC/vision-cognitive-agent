"""Confidence scorers over OpenAI-compatible chat-completion responses (SDK objects or dicts).

- ``LogprobConfidenceScorer``: geometric-mean token probability, ``exp(mean(logprob))``, when the
  provider returned ``choices[0].logprobs.content[*].logprob``; otherwise ``None``.
- ``HeuristicConfidenceScorer``: no extra LLM call. Empty answer, ``finish_reason == "length"`` or an
  explicit uncertainty/refusal marker near the start of the answer -> low; else neutral-high.
- ``DefaultConfidenceScorer``: heuristic red flags win, then logprobs, then the heuristic value.

TODO: a verifier or self-consistency scorer (extra LLM calls) for providers without logprobs.
"""

from __future__ import annotations

import math
import re
from typing import Any

NEUTRAL_CONFIDENCE = 0.8
_EMPTY, _TRUNCATED, _UNCERTAIN = 0.0, 0.2, 0.3
_MARKER_WINDOW = 300  # refusals and hedges show up early; long answers quoting them later stay neutral
_MARKERS = re.compile(
    r"\b(i'?m not sure|i am not sure|i don'?t know|i do not know|i can'?t|i cannot|i'?m unable|i am unable"
    r"|as an ai|no estoy segur[oa]|no lo s[eé]|no s[eé]\b|no puedo|lo siento)",
    re.IGNORECASE,
)


def _get(obj: Any, key: str) -> Any:
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


def _first_choice(response: Any) -> Any:
    choices = _get(response, "choices") if response is not None else None
    return choices[0] if choices else None


class LogprobConfidenceScorer:
    def score(self, response: Any) -> float | None:
        try:
            tokens = _get(_get(_first_choice(response), "logprobs"), "content") or []
            values = [float(_get(t, "logprob")) for t in tokens if _get(t, "logprob") is not None]
        except (TypeError, ValueError):
            return None
        if not values:
            return None
        return min(max(math.exp(sum(values) / len(values)), 0.0), 1.0)


class HeuristicConfidenceScorer:
    def score(self, response: Any) -> float:
        choice = _first_choice(response)
        content = _get(_get(choice, "message"), "content") if choice is not None else None
        text = (content or "").strip().replace("\u2019", "'")
        if not text:
            return _EMPTY
        if _get(choice, "finish_reason") == "length":
            return _TRUNCATED
        if _MARKERS.search(text[:_MARKER_WINDOW]):
            return _UNCERTAIN
        return NEUTRAL_CONFIDENCE


class DefaultConfidenceScorer:
    def __init__(
        self, logprob: LogprobConfidenceScorer | None = None, heuristic: HeuristicConfidenceScorer | None = None
    ):
        self._logprob = logprob or LogprobConfidenceScorer()
        self._heuristic = heuristic or HeuristicConfidenceScorer()

    def score(self, response: Any) -> float:
        heuristic = self._heuristic.score(response)
        if heuristic < NEUTRAL_CONFIDENCE:
            return heuristic
        logprob = self._logprob.score(response)
        return heuristic if logprob is None else logprob
