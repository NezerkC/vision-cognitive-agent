"""Unit tests for the surprise-driven model cascade (pure decision + application loop)."""

import math

import pytest

from core.cascade import run_cascade
from core.domain.cascade import Attempt, Outcome, Rung, next_step
from core.domain.homeostasis import AffectiveState, Regulation

THRESHOLD = 0.6
RUNGS = (Rung("small"), Rung("medium"), Rung("large"))


def regulation(max_retries=2, allow_local=True, max_local_model_gb=math.inf) -> Regulation:
    return Regulation(
        allow_local=allow_local,
        max_local_model_gb=max_local_model_gb,
        context_tokens=8192,
        max_retries=max_retries,
        state=AffectiveState.CALM if allow_local else AffectiveState.EXHAUSTED,
        intensity=0.0,
        reasons=() if allow_local else ("free commit 1.0 GB (exhausted)",),
    )


def answered(rung, confidence):
    return Attempt(rung=rung, outcome=Outcome.ANSWERED, confidence=confidence)


# ---------------------------------------------------------------------------
# Pure decision
# ---------------------------------------------------------------------------
@pytest.mark.unit
def test_first_step_runs_the_cheapest_rung():
    step = next_step(RUNGS, (), THRESHOLD, regulation())

    assert step.run == 0
    assert step.skipped == ()


@pytest.mark.unit
def test_confident_answer_stops():
    step = next_step(RUNGS, (answered("small", 0.9),), THRESHOLD, regulation())

    assert step.run is None
    assert step.reason == "confident"


@pytest.mark.unit
def test_low_confidence_escalates_to_the_next_rung():
    step = next_step(RUNGS, (answered("small", 0.2),), THRESHOLD, regulation())

    assert step.run == 1


@pytest.mark.unit
def test_confidence_equal_to_threshold_is_confident():
    step = next_step(RUNGS, (answered("small", THRESHOLD),), THRESHOLD, regulation())

    assert step.run is None


@pytest.mark.unit
@pytest.mark.parametrize(("max_retries", "answers"), [(0, 1), (1, 2), (2, 3)])
def test_escalations_never_exceed_max_retries(max_retries, answers):
    trail = tuple(answered(r.name, 0.1) for r in RUNGS[:answers])

    step = next_step(RUNGS, trail, THRESHOLD, regulation(max_retries=max_retries))

    assert step.run is None
    assert step.reason in {"max_retries", "exhausted"}


@pytest.mark.unit
def test_last_rung_low_confidence_stops_exhausted():
    trail = tuple(answered(r.name, 0.1) for r in RUNGS)

    step = next_step(RUNGS, trail, THRESHOLD, regulation(max_retries=5))

    assert step.run is None
    assert step.reason == "exhausted"


@pytest.mark.unit
def test_vetoed_local_rungs_are_skipped_with_reason():
    rungs = (Rung("local-small", local=True, memory_gb=2.0), Rung("cloud"))

    step = next_step(rungs, (), THRESHOLD, regulation(allow_local=False))

    assert step.run == 1
    assert [a.rung for a in step.skipped] == ["local-small"]
    assert step.skipped[0].outcome is Outcome.SKIPPED
    assert "local models disabled" in step.skipped[0].detail


@pytest.mark.unit
def test_local_rung_larger_than_budget_is_skipped():
    rungs = (Rung("local-big", local=True, memory_gb=9.0), Rung("cloud"))

    step = next_step(rungs, (), THRESHOLD, regulation(max_local_model_gb=4.0))

    assert step.run == 1
    assert "needs 9.0 GB" in step.skipped[0].detail


@pytest.mark.unit
def test_error_is_not_low_confidence_and_does_not_consume_escalations():
    trail = (Attempt(rung="small", outcome=Outcome.ERROR, detail="boom"),)

    step = next_step(RUNGS, trail, THRESHOLD, regulation(max_retries=0))

    assert step.run == 1


# ---------------------------------------------------------------------------
# Application loop with a fake LLM
# ---------------------------------------------------------------------------
class _FakeLadder:
    """Answers per rung with a fixed confidence (encoded in the reply) or raises."""

    def __init__(self, confidences, failing=()):
        self.confidences = confidences
        self.failing = set(failing)
        self.calls = []

    async def ask(self, rung):
        self.calls.append(rung.name)
        if rung.name in self.failing:
            raise RuntimeError(f"{rung.name} down")
        return f"answer from {rung.name}", f"model/{rung.name}", self.confidences[rung.name]

    @staticmethod
    def score(response):
        return response


async def _run(ladder, rungs=RUNGS, reg=None):
    return await run_cascade(rungs, THRESHOLD, reg or regulation(), ladder.ask, ladder.score)


@pytest.mark.unit
async def test_high_confidence_stops_at_rung_one():
    ladder = _FakeLadder({"small": 0.9, "medium": 0.9, "large": 0.9})

    result = await _run(ladder)

    assert ladder.calls == ["small"]
    assert result.answer == "answer from small"
    assert result.rung == "small"
    assert result.model == "model/small"
    assert result.confidence == 0.9
    assert result.stop_reason == "confident"


@pytest.mark.unit
async def test_low_confidence_escalates_exactly_once_per_rung():
    ladder = _FakeLadder({"small": 0.1, "medium": 0.2, "large": 0.9})

    result = await _run(ladder)

    assert ladder.calls == ["small", "medium", "large"]
    assert result.rung == "large"
    assert [a.rung for a in result.trail] == ["small", "medium", "large"]
    assert [a.confidence for a in result.trail] == [0.1, 0.2, 0.9]


@pytest.mark.unit
async def test_max_retries_zero_is_single_shot():
    ladder = _FakeLadder({"small": 0.1, "medium": 0.9, "large": 0.9})

    result = await _run(ladder, reg=regulation(max_retries=0))

    assert ladder.calls == ["small"]
    assert result.answer == "answer from small"
    assert result.stop_reason == "max_retries"


@pytest.mark.unit
async def test_when_no_rung_is_confident_the_best_answer_wins():
    ladder = _FakeLadder({"small": 0.1, "medium": 0.4, "large": 0.3})

    result = await _run(ladder)

    assert result.rung == "medium"
    assert result.stop_reason == "exhausted"


@pytest.mark.unit
async def test_vetoed_rungs_are_never_called():
    rungs = (Rung("small", local=True, memory_gb=2.0), Rung("medium"), Rung("large"))
    ladder = _FakeLadder({"small": 0.9, "medium": 0.9, "large": 0.9})

    result = await _run(ladder, rungs=rungs, reg=regulation(allow_local=False))

    assert ladder.calls == ["medium"]
    assert [(a.rung, a.outcome) for a in result.trail] == [("small", Outcome.SKIPPED), ("medium", Outcome.ANSWERED)]


@pytest.mark.unit
async def test_errored_rung_passes_to_the_next_without_escalation_cost():
    ladder = _FakeLadder({"small": 0.9, "medium": 0.9, "large": 0.9}, failing={"small"})

    result = await _run(ladder, reg=regulation(max_retries=0))

    assert ladder.calls == ["small", "medium"]
    assert result.rung == "medium"
    assert result.trail[0].outcome is Outcome.ERROR


@pytest.mark.unit
async def test_all_rungs_failing_raises_the_last_error():
    ladder = _FakeLadder({}, failing={"small", "medium", "large"})

    with pytest.raises(RuntimeError, match="large down"):
        await _run(ladder)


@pytest.mark.unit
async def test_result_is_serializable_for_inspection():
    ladder = _FakeLadder({"small": 0.1, "medium": 0.9, "large": 0.9})

    data = (await _run(ladder)).to_dict()

    assert data["rung"] == "medium"
    assert data["trail"][0] == {
        "rung": "small",
        "outcome": "answered",
        "confidence": 0.1,
        "model": "model/small",
        "detail": "",
    }
