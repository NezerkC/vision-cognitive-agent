"""Surprise-driven model cascade: pure decision policy, no I/O.

Rungs are ordered cheapest first. After each answer the caller reports an ``Attempt``; ``next_step``
decides whether to escalate (confidence below threshold), skip rungs homeostasis vetoes, or stop.
Escalations are bounded by ``Regulation.max_retries``; unknown confidence (``None``) never escalates.
A provider error is not low confidence: it passes to the next rung without consuming an escalation.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import StrEnum

from core.domain.homeostasis import Regulation, local_skip_reason


@dataclass(frozen=True)
class Rung:
    name: str
    local: bool = False
    memory_gb: float | None = None


class Outcome(StrEnum):
    ANSWERED = "answered"
    SKIPPED = "skipped"
    ERROR = "error"


@dataclass(frozen=True)
class Attempt:
    """What happened at one rung; the trail holds one attempt per rung visited, in rung order."""

    rung: str
    outcome: Outcome
    confidence: float | None = None
    model: str | None = None
    detail: str = ""


@dataclass(frozen=True)
class Step:
    run: int | None  # index of the rung to call next; None means stop
    skipped: tuple[Attempt, ...] = ()
    reason: str = ""  # why the cascade stops: confident | max_retries | exhausted


@dataclass(frozen=True)
class CascadeResult:
    answer: str | None
    rung: str | None
    model: str | None
    confidence: float | None
    trail: tuple[Attempt, ...]
    stop_reason: str

    def to_dict(self) -> dict:
        return {**asdict(self), "trail": [{**asdict(a), "outcome": a.outcome.value} for a in self.trail]}


def next_step(rungs: tuple[Rung, ...], trail: tuple[Attempt, ...], threshold: float, regulation: Regulation) -> Step:
    answers = [a for a in trail if a.outcome is Outcome.ANSWERED]
    if answers:
        last = answers[-1].confidence
        if last is None or last >= threshold:  # no surprise signal: nothing to escalate on
            return Step(None, reason="confident")
        if len(answers) - 1 >= regulation.max_retries and len(trail) < len(rungs):
            return Step(None, reason="max_retries")
    skipped: list[Attempt] = []
    for index in range(len(trail), len(rungs)):
        rung = rungs[index]
        veto = local_skip_reason(regulation, rung.memory_gb) if rung.local else None
        if veto is None:
            return Step(index, tuple(skipped))
        skipped.append(Attempt(rung.name, Outcome.SKIPPED, detail=veto))
    return Step(None, tuple(skipped), reason="exhausted")


def best_answer(trail: tuple[Attempt, ...]) -> int | None:
    """Index of the most confident answer; ties go to the later (larger) rung."""
    best = None
    for index, attempt in enumerate(trail):
        if attempt.outcome is Outcome.ANSWERED and (
            best is None or (attempt.confidence or 0.0) >= (trail[best].confidence or 0.0)
        ):
            best = index
    return best
