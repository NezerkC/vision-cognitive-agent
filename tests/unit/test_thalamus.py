import logging
import math
import random

import pytest

from core.domain.homeostasis import AffectiveState, Regulation
from core.domain.thalamus import (
    ContextItem,
    SalienceWeights,
    SourceKind,
    ThalamusConfig,
    context_budget,
    pack,
    salience,
)
from core.thalamus import Thalamus


def chars(text: str) -> int:
    """Fixed test estimator: one token per character."""
    return len(text)


def item(id_, text="x" * 10, **kwargs):
    return ContextItem(id=id_, text=text, **kwargs)


# --- salience ---------------------------------------------------------------------------------------------


def test_salience_is_a_weighted_mean_of_known_signals():
    weights = SalienceWeights(w_similarity=0.6, w_recency=0.2, w_emotion=0.2, half_life_s=100.0)
    full = item("a", similarity=1.0, age_s=100.0, emotional_weight=0.0)

    assert salience(full, weights) == pytest.approx(0.6 * 1.0 + 0.2 * 0.5 + 0.2 * 0.0)


def test_salience_renormalizes_over_known_signals_only():
    weights = SalienceWeights(w_similarity=0.6, w_recency=0.2, w_emotion=0.2)

    assert salience(item("a", similarity=0.8), weights) == pytest.approx(0.8)


def test_salience_without_signals_is_neutral():
    weights = SalienceWeights(neutral=0.5)

    assert salience(item("a"), weights) == pytest.approx(0.5)


def test_recency_decays_with_half_life():
    weights = SalienceWeights(w_similarity=0.0, w_recency=1.0, w_emotion=0.0, half_life_s=60.0)

    assert salience(item("a", age_s=0.0), weights) == pytest.approx(1.0)
    assert salience(item("a", age_s=120.0), weights) == pytest.approx(0.25)


def test_pinned_items_get_a_bonus_and_out_of_range_signals_are_clamped():
    weights = SalienceWeights(pinned_bonus=1.0)

    assert salience(item("a", similarity=0.5, pinned=True), weights) == pytest.approx(1.5)
    assert salience(item("a", similarity=7.0), weights) == pytest.approx(1.0)
    assert salience(item("a", similarity=float("nan")), weights) == pytest.approx(weights.neutral)


# --- pack -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(25))
@pytest.mark.parametrize("allow_truncate", [False, True])
def test_packing_never_exceeds_the_budget(seed, allow_truncate):
    rng = random.Random(seed)
    items = [
        item(
            str(i),
            text="y" * rng.randint(0, 300),
            similarity=rng.choice([None, rng.random()]),
            age_s=rng.choice([None, rng.uniform(0, 1e6)]),
            emotional_weight=rng.choice([None, rng.random()]),
            pinned=rng.random() < 0.2,
        )
        for i in range(rng.randint(0, 30))
    ]
    budget = rng.randint(0, 2000)

    result = pack(items, budget, chars, allow_truncate=allow_truncate, min_truncated_tokens=5)

    assert result.used_tokens <= budget
    assert result.used_tokens == sum(chars(p.text) for p in result.kept)
    assert len(result.kept) + len(result.dropped) == len(items)
    assert {p.item.id for p in result.kept} | {d.item.id for d in result.dropped} == {i.id for i in items}


def test_higher_salience_items_win():
    items = [item("low", similarity=0.1), item("high", similarity=0.9), item("mid", similarity=0.5)]

    result = pack(items, 20, chars)

    assert [p.item.id for p in result.kept] == ["high", "mid"]
    assert [(d.item.id, d.reason) for d in result.dropped] == [("low", "over_budget")]


def test_pinned_items_are_kept_first_when_they_fit():
    items = [item("best", similarity=1.0), item("pin", similarity=0.0, pinned=True)]

    result = pack(items, 10, chars)

    assert [p.item.id for p in result.kept] == ["pin"]
    assert result.dropped[0].item.id == "best"


def test_pinned_item_that_does_not_fit_is_skipped_not_forced():
    items = [item("pin", text="p" * 50, pinned=True), item("small", text="s" * 5)]

    result = pack(items, 10, chars)

    assert [p.item.id for p in result.kept] == ["small"]
    assert result.dropped[0].item.id == "pin"


def test_ties_prefer_shorter_then_stable_order():
    items = [item("long", text="l" * 8), item("short-a", text="a" * 4), item("short-b", text="b" * 4)]

    first = pack(items, 8, chars)
    second = pack(list(items), 8, chars)

    assert [p.item.id for p in first.kept] == ["short-a", "short-b"]
    assert [p.item.id for p in second.kept] == [p.item.id for p in first.kept]


def test_item_that_does_not_fit_is_truncated_only_when_allowed():
    items = [item("big", text="z" * 100)]

    skipped = pack(items, 40, chars)
    truncated = pack(items, 40, chars, allow_truncate=True, min_truncated_tokens=10)

    assert skipped.kept == () and skipped.dropped[0].reason == "over_budget"
    assert truncated.kept[0].truncated is True
    assert chars(truncated.kept[0].text) <= 40
    assert truncated.kept[0].text.startswith("zzz")


def test_truncation_needs_a_minimum_remaining_budget():
    result = pack([item("big", text="z" * 100)], 4, chars, allow_truncate=True, min_truncated_tokens=10)

    assert result.kept == ()
    assert result.dropped[0].reason == "over_budget"


def test_pack_summary_counts_tokens_and_reasons():
    result = pack([item("a", text="a" * 6), item("b", text="b" * 6)], 10, chars)

    assert result.summary() == {
        "kept": 1,
        "dropped": 1,
        "used_tokens": 6,
        "budget_tokens": 10,
        "truncated": 0,
        "dropped_reasons": {"over_budget": 1},
    }


def test_context_budget_reserves_room_for_fixed_prompt():
    assert context_budget(8192, 0.5, fixed_tokens=100) == 4096
    assert context_budget(2048, 0.5, fixed_tokens=1900) == 148
    assert context_budget(2048, 0.5, fixed_tokens=5000) == 0


def test_config_from_mapping_ignores_invalid_values():
    cfg = ThalamusConfig.from_mapping(
        {"context_share": "bad", "candidate_top_n": 12, "allow_truncate": True, "weights": {"half_life_s": -1}}
    )

    assert cfg.context_share == ThalamusConfig().context_share
    assert cfg.candidate_top_n == 12
    assert cfg.allow_truncate is True
    assert cfg.weights.half_life_s == SalienceWeights().half_life_s
    assert ThalamusConfig.from_mapping({"context_share": 1.5}).context_share == ThalamusConfig().context_share
    assert ThalamusConfig.from_mapping(None).enabled is True
    assert ThalamusConfig.from_mapping({"enabled": False}).enabled is False


def test_source_kind_values():
    assert {k.value for k in SourceKind} == {"memory", "tool", "notebook", "system"}


# --- Thalamus service -------------------------------------------------------------------------------------


def _regulation(state: AffectiveState, context_tokens: int) -> Regulation:
    return Regulation(
        allow_local=True,
        max_local_model_gb=math.inf,
        context_tokens=context_tokens,
        max_retries=1,
        state=state,
        intensity=0.0,
    )


def test_thalamus_packs_into_a_share_of_the_regulated_budget(caplog):
    thalamus = Thalamus(lambda: _regulation(AffectiveState.CALM, 100), ThalamusConfig(context_share=0.5), chars)
    items = [item(str(i), text="t" * 20, similarity=i / 10) for i in range(5)]

    with caplog.at_level(logging.INFO, logger="Thalamus"):
        result = thalamus.gate(items, fixed_tokens=0)

    assert result.budget_tokens == 50
    assert len(result.kept) == 2
    assert thalamus.last_pack["kept"] == 2
    assert thalamus.last_pack["state"] == "calm"
    assert sum("Thalamus" in r.getMessage() for r in caplog.records) == 1


def test_thalamus_without_regulation_returns_none():
    def broken():
        raise RuntimeError("no sensor")

    assert Thalamus(broken).gate([item("a")]) is None


def test_thalamus_is_available_only_when_enabled_and_regulated():
    def broken():
        raise RuntimeError("no sensor")

    regulated = lambda: _regulation(AffectiveState.CALM, 100)  # noqa: E731

    assert Thalamus(regulated).available() is True
    assert Thalamus(broken).available() is False
    assert Thalamus(regulated, ThalamusConfig(enabled=False)).available() is False
