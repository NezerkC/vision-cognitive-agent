"""Cascade runner: application service looping the pure cascade policy over an injected LLM call."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from core.domain.cascade import Attempt, CascadeResult, Outcome, Rung, best_answer, next_step
from core.domain.homeostasis import Regulation

logger = logging.getLogger("Cascade")

# ask(rung) -> (answer_text, model_used, raw_response); score(raw_response) -> confidence in [0, 1] or None
AskFn = Callable[[Rung], Awaitable[tuple[str, str, Any]]]
ScoreFn = Callable[[Any], float | None]


async def run_cascade(
    rungs: tuple[Rung, ...], threshold: float, regulation: Regulation, ask: AskFn, score: ScoreFn
) -> CascadeResult:
    """Climb the rungs until an answer is confident, escalations run out, or rungs run out.

    Raises the last provider error when no rung produced an answer.
    """
    trail: list[Attempt] = []
    answers: dict[int, str] = {}
    last_error: Exception | None = None
    while True:
        step = next_step(rungs, tuple(trail), threshold, regulation)
        trail.extend(step.skipped)
        if step.run is None:
            break
        rung = rungs[step.run]
        try:
            text, model, response = await ask(rung)
        except Exception as e:
            last_error = e
            trail.append(Attempt(rung.name, Outcome.ERROR, detail=str(e)))
            continue
        answers[len(trail)] = text
        trail.append(Attempt(rung.name, Outcome.ANSWERED, confidence=score(response), model=model))

    final = tuple(trail)
    best = best_answer(final)
    if best is None:
        raise last_error or RuntimeError("Cascade has no admissible rung: " + "; ".join(a.detail for a in final))
    chosen = final[best]
    return CascadeResult(answers[best], chosen.rung, chosen.model, chosen.confidence, final, step.reason)
