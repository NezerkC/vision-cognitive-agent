"""Basal ganglia: Thompson-sampling selection of models (pure policy, service and JSON store)."""

import json
import math
import random

import pytest

from core.adapters.posterior_store import JsonPosteriorStore
from core.basal_ganglia import BasalGanglia
from core.domain.basal_ganglia import (
    Arm,
    BanditConfig,
    Posterior,
    RewardWeights,
    admissible,
    choose,
    classify_task,
    reward,
    summarize,
    update,
)
from core.domain.homeostasis import AffectiveState, Regulation

PRIOR = Posterior(1.0, 1.0)


def regulation(allow_local=True, max_local_model_gb=math.inf) -> Regulation:
    return Regulation(
        allow_local=allow_local,
        max_local_model_gb=max_local_model_gb,
        context_tokens=8192,
        max_retries=2,
        state=AffectiveState.CALM if allow_local else AffectiveState.EXHAUSTED,
        intensity=0.0,
    )


class _MemoryStore:
    def __init__(self, table=None):
        self.table = table or {}
        self.loads = 0
        self.saves = []

    def load(self):
        self.loads += 1
        return {task: dict(arms) for task, arms in self.table.items()}

    def save(self, table):
        self.saves.append({task: dict(arms) for task, arms in table.items()})


# ---------------------------------------------------------------------------
# Posterior update
# ---------------------------------------------------------------------------
@pytest.mark.unit
@pytest.mark.parametrize(
    ("value", "expected"),
    [(1.0, (2.0, 1.0)), (0.0, (1.0, 2.0)), (0.25, (1.25, 1.75)), (7.0, (2.0, 1.0)), (-3.0, (1.0, 2.0))],
)
def test_update_adds_fractional_reward_clamped_to_unit_interval(value, expected):
    posterior = update(PRIOR, value, BanditConfig(decay=1.0))

    assert (posterior.alpha, posterior.beta) == pytest.approx(expected)
    assert posterior.pulls == 1


@pytest.mark.unit
def test_update_treats_nan_reward_as_failure():
    posterior = update(PRIOR, float("nan"), BanditConfig(decay=1.0))

    assert (posterior.alpha, posterior.beta) == (1.0, 2.0)


@pytest.mark.unit
def test_decay_pulls_old_evidence_back_towards_the_prior():
    old = Posterior(101.0, 1.0, pulls=100)

    posterior = update(old, 0.0, BanditConfig(decay=0.5))

    assert posterior.alpha == pytest.approx(1.0 + 0.5 * 100.0)
    assert posterior.beta == pytest.approx(1.0 + 0.0 + 1.0)


@pytest.mark.unit
def test_bandit_config_from_mapping_ignores_invalid_values():
    config = BanditConfig.from_mapping({"prior": [2, 3], "decay": "bad", "unknown": 1})

    assert config.prior == Posterior(2.0, 3.0)
    assert config.decay == BanditConfig().decay


@pytest.mark.unit
@pytest.mark.parametrize("decay", [0.0, 1.5, -1])
def test_bandit_config_rejects_out_of_range_decay(decay):
    assert BanditConfig.from_mapping({"decay": decay}).decay == BanditConfig().decay


# ---------------------------------------------------------------------------
# Choice and admissibility
# ---------------------------------------------------------------------------
@pytest.mark.unit
def test_choose_is_deterministic_with_a_seeded_rng():
    arms = (Arm("a"), Arm("b"), Arm("c"))
    posteriors = {"a": Posterior(2, 5), "b": Posterior(5, 2), "c": Posterior(3, 3)}

    first = [choose(arms, posteriors, random.Random(7), regulation()) for _ in range(5)]
    second = [choose(arms, posteriors, random.Random(7), regulation()) for _ in range(5)]

    assert first == second


@pytest.mark.unit
def test_vetoed_arm_is_never_chosen_even_with_the_best_posterior():
    arms = (Arm("big-local", local=True, memory_gb=9.0), Arm("cloud"))
    posteriors = {"big-local": Posterior(1000.0, 1.0), "cloud": Posterior(1.0, 1000.0)}
    rng = random.Random(0)

    choices = {choose(arms, posteriors, rng, regulation(max_local_model_gb=4.0)).name for _ in range(200)}

    assert choices == {"cloud"}


@pytest.mark.unit
def test_choose_returns_none_when_no_arm_is_admissible():
    arms = (Arm("local", local=True),)

    assert choose(arms, {}, random.Random(0), regulation(allow_local=False)) is None


@pytest.mark.unit
def test_admissible_keeps_cloud_and_fitting_local_arms_in_order():
    arms = (Arm("small", local=True, memory_gb=2.0), Arm("big", local=True, memory_gb=9.0), Arm("cloud"))

    assert [a.name for a in admissible(arms, regulation(max_local_model_gb=4.0))] == ["small", "cloud"]


@pytest.mark.unit
def test_seeded_simulation_converges_on_the_better_arm():
    """True success rates 0.8 vs 0.3: Thompson sampling must exploit the better arm."""
    arms = (Arm("weak"), Arm("strong"))
    truth = {"weak": 0.3, "strong": 0.8}
    config = BanditConfig()
    posteriors: dict[str, Posterior] = {}
    policy_rng, world_rng = random.Random(42), random.Random(1234)
    picks = []
    for _ in range(500):
        arm = choose(arms, posteriors, policy_rng, regulation(), config.prior)
        outcome = 1.0 if world_rng.random() < truth[arm.name] else 0.0
        posteriors[arm.name] = update(posteriors.get(arm.name, config.prior), outcome, config)
        picks.append(arm.name)

    assert picks.count("strong") / len(picks) >= 0.85
    assert picks[-200:].count("strong") / 200 >= 0.9
    regret_first = sum(truth["strong"] - truth[p] for p in picks[:100])
    regret_last = sum(truth["strong"] - truth[p] for p in picks[-100:])
    assert regret_last < regret_first


# ---------------------------------------------------------------------------
# Reward
# ---------------------------------------------------------------------------
@pytest.mark.unit
def test_failure_rewards_zero():
    assert reward(False, latency_s=0.1, confidence=1.0) == 0.0


@pytest.mark.unit
def test_fast_confident_success_rewards_one():
    assert reward(True, latency_s=1.0, confidence=1.0) == pytest.approx(1.0)


@pytest.mark.unit
def test_slow_answers_earn_less_than_fast_ones():
    weights = RewardWeights(latency_slo_s=10.0)

    fast = reward(True, latency_s=5.0, confidence=0.8, weights=weights)
    slow = reward(True, latency_s=40.0, confidence=0.8, weights=weights)

    assert 0.0 < slow < fast <= 1.0


@pytest.mark.unit
def test_low_confidence_earns_less_than_high_confidence():
    assert reward(True, 1.0, 0.2) < reward(True, 1.0, 0.9)


@pytest.mark.unit
def test_unknown_confidence_and_latency_drop_out_of_the_weighting():
    assert reward(True, latency_s=None, confidence=None) == pytest.approx(1.0)


@pytest.mark.unit
def test_reward_weights_from_mapping_ignore_invalid_values():
    weights = RewardWeights.from_mapping({"latency_slo_s": 5, "w_confidence": "x", "w_success": -1})

    assert weights.latency_slo_s == 5.0
    assert weights.w_confidence == RewardWeights().w_confidence
    assert weights.w_success == RewardWeights().w_success


# ---------------------------------------------------------------------------
# Task typing
# ---------------------------------------------------------------------------
@pytest.mark.unit
@pytest.mark.parametrize(
    ("prompt", "kind"),
    [
        ("capital of France?", "chat"),
        ("fix this:\n```python\nprint(1)\n```", "code"),
        ("Traceback (most recent call last):\n  File x", "code"),
        ("def foo(): pass  why does this fail", "code"),
        ("x" * 3000, "long"),
    ],
)
def test_classify_task_combines_effort_and_kind(prompt, kind):
    assert classify_task("esfuerzo_medio", prompt) == f"esfuerzo_medio:{kind}"


@pytest.mark.unit
def test_classify_task_accepts_message_histories():
    history = [{"role": "system", "content": "be brief"}, {"role": "user", "content": "import os"}]

    assert classify_task("esfuerzo_bajo", history) == "esfuerzo_bajo:code"


@pytest.mark.unit
def test_summarize_reports_mean_and_pulls():
    table = {"t": {"a": Posterior(3.0, 1.0, pulls=2)}}

    assert summarize(table) == {"t": {"a": {"mean": 0.75, "pulls": 2}}}


# ---------------------------------------------------------------------------
# Application service
# ---------------------------------------------------------------------------
@pytest.mark.unit
def test_service_loads_lazily_and_persists_every_n_updates():
    store = _MemoryStore()
    bg = BasalGanglia(store, rng=random.Random(0), persist_every=2)
    assert store.loads == 0  # no I/O at construction

    bg.observe("t", "a", success=True, latency_s=1.0, confidence=1.0)
    assert store.loads == 1
    assert store.saves == []
    bg.observe("t", "a", success=False)

    assert len(store.saves) == 1
    assert store.saves[0]["t"]["a"].pulls == 2


@pytest.mark.unit
def test_service_choose_uses_stored_posteriors_and_vetoes():
    store = _MemoryStore({"t": {"cloud": Posterior(50.0, 1.0), "local": Posterior(1.0, 50.0)}})
    bg = BasalGanglia(store, rng=random.Random(3))
    arms = (Arm("local", local=True), Arm("cloud"))

    assert bg.choose("t", arms, regulation()).name == "cloud"
    assert bg.choose("t", arms, regulation(allow_local=False)).name == "cloud"


@pytest.mark.unit
def test_service_flush_writes_pending_updates_and_summary_is_cheap():
    store = _MemoryStore()
    bg = BasalGanglia(store, rng=random.Random(0), persist_every=10)
    bg.observe("t", "a", success=True)

    bg.flush()

    assert len(store.saves) == 1
    assert bg.summary()["t"]["a"]["pulls"] == 1


@pytest.mark.unit
def test_service_from_config_reads_prior_decay_and_reward(tmp_path):
    cfg = {
        "enabled": True,
        "prior": [2, 2],
        "decay": 0.9,
        "persist_every": 3,
        "reward": {"latency_slo_s": 4},
    }

    bg = BasalGanglia.from_config(cfg, store=JsonPosteriorStore(tmp_path / "bg.json"))

    assert bg.config == BanditConfig(prior=Posterior(2.0, 2.0), decay=0.9)
    assert bg.weights.latency_slo_s == 4.0
    assert bg.persist_every == 3


# ---------------------------------------------------------------------------
# JSON persistence adapter
# ---------------------------------------------------------------------------
@pytest.mark.unit
def test_missing_file_loads_fresh_posteriors(tmp_path):
    assert JsonPosteriorStore(tmp_path / "absent.json").load() == {}


@pytest.mark.unit
@pytest.mark.parametrize("content", ["{not json", "[1, 2]", '{"arms": {"t": {"a": {"alpha": -1, "beta": 1}}}}'])
def test_corrupt_file_loads_fresh_posteriors_without_raising(tmp_path, content):
    path = tmp_path / "bg.json"
    path.write_text(content, encoding="utf-8")

    assert JsonPosteriorStore(path).load() == {}


@pytest.mark.unit
def test_store_round_trips_atomically_and_creates_the_directory(tmp_path):
    path = tmp_path / "nested" / "bg.json"
    store = JsonPosteriorStore(path)
    table = {"t": {"a": Posterior(2.5, 1.5, pulls=3)}}

    store.save(table)

    assert store.load() == table
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == 1
    assert [p.name for p in path.parent.iterdir()] == ["bg.json"]  # no temp file left behind


@pytest.mark.unit
def test_store_save_never_raises(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")

    JsonPosteriorStore(blocker / "bg.json").save({"t": {"a": Posterior(1.0, 1.0)}})


@pytest.mark.unit
def test_default_store_path_is_resolved_lazily_under_the_data_dir(tmp_path, monkeypatch):
    store = JsonPosteriorStore()
    monkeypatch.setenv("VISION_DATA_DIR", str(tmp_path))

    store.save({"t": {"a": Posterior(1.0, 1.0)}})

    assert (tmp_path / "basal_ganglia.json").exists()
