"""Basal ganglia: learned action selection with a Thompson-sampling bandit. Pure domain, no I/O.

Each (task type, arm) pair keeps a Beta(alpha, beta) posterior of how rewarding that arm is. To pick
an arm, homeostasis vetoes are applied first (an inadmissible arm is never sampled), then one value
is drawn from each admissible posterior and the highest draw wins. Rewards in [0, 1] update the
posterior fractionally; an optional discount pulls old evidence back towards the prior so the
bandit keeps adapting when conditions change (effective memory ~ 1 / (1 - decay) outcomes per arm).
"""

from __future__ import annotations

import math
import random
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields

from core.domain.cascade import Rung
from core.domain.homeostasis import Regulation, local_skip_reason

Arm = Rung  # an arm is a router entry: name plus the locality/memory that homeostasis may veto


@dataclass(frozen=True)
class Posterior:
    alpha: float
    beta: float
    pulls: int = 0

    @property
    def mean(self) -> float:
        return self.alpha / (self.alpha + self.beta)


def _prior_from(value) -> Posterior | None:
    try:
        alpha, beta = (float(v) for v in value)
    except (TypeError, ValueError):
        return None
    return Posterior(alpha, beta) if alpha > 0 and beta > 0 else None


@dataclass(frozen=True)
class BanditConfig:
    """Prior Beta(1, 1) is uniform. ``decay`` 0.98 remembers roughly the last 50 outcomes per arm."""

    prior: Posterior = field(default_factory=lambda: Posterior(1.0, 1.0))
    decay: float = 0.98

    @classmethod
    def from_mapping(cls, data: Mapping | None) -> BanditConfig:
        data = data or {}
        default = cls()
        prior = _prior_from(data.get("prior")) or default.prior
        try:
            decay = float(data.get("decay", default.decay))
        except (TypeError, ValueError):
            decay = default.decay
        return cls(prior=prior, decay=decay if 0.0 < decay <= 1.0 else default.decay)


@dataclass(frozen=True)
class RewardWeights:
    """Success is necessary; latency (vs the SLO) and confidence grade it. Weights are renormalized."""

    latency_slo_s: float = 15.0
    w_success: float = 0.2
    w_latency: float = 0.3
    w_confidence: float = 0.5

    @classmethod
    def from_mapping(cls, data: Mapping | None) -> RewardWeights:
        values = {}
        for f in fields(cls):
            if data and f.name in data:
                try:
                    value = float(data[f.name])
                except (TypeError, ValueError):
                    continue
                if math.isfinite(value) and value >= 0 and (f.name != "latency_slo_s" or value > 0):
                    values[f.name] = value
        return cls(**values)


def update(posterior: Posterior, reward_value: float, config: BanditConfig) -> Posterior:
    """Discount old evidence towards the prior, then add a fractional Beta update."""
    r = min(max(reward_value, 0.0), 1.0) if math.isfinite(reward_value) else 0.0
    p, d = config.prior, config.decay
    return Posterior(
        alpha=p.alpha + d * (posterior.alpha - p.alpha) + r,
        beta=p.beta + d * (posterior.beta - p.beta) + (1.0 - r),
        pulls=posterior.pulls + 1,
    )


def admissible(arms: Sequence[Arm], regulation: Regulation) -> tuple[Arm, ...]:
    """Arms homeostasis allows right now, in their original order."""
    return tuple(a for a in arms if not a.local or local_skip_reason(regulation, a.memory_gb) is None)


def choose(
    arms: Sequence[Arm],
    posteriors: Mapping[str, Posterior],
    rng: random.Random,
    regulation: Regulation,
    prior: Posterior | None = None,
) -> Arm | None:
    """Thompson sampling over admissible arms; ties go to the earlier (cheaper) arm. ``None`` if none."""
    prior = prior or BanditConfig().prior
    best, best_draw = None, -1.0
    for arm in admissible(arms, regulation):
        p = posteriors.get(arm.name, prior)
        draw = rng.betavariate(p.alpha, p.beta)
        if draw > best_draw:
            best, best_draw = arm, draw
    return best


def reward(
    success: bool,
    latency_s: float | None = None,
    confidence: float | None = None,
    weights: RewardWeights | None = None,
) -> float:
    """Failure is 0. Otherwise a weighted mean of success (1), latency score and confidence.

    Latency score is 1 within the SLO and ``slo / latency`` beyond it. Unknown signals drop out.
    """
    if not success:
        return 0.0
    w = weights or RewardWeights()
    parts = [(w.w_success, 1.0)]
    if latency_s is not None and latency_s >= 0:
        parts.append((w.w_latency, 1.0 if latency_s <= w.latency_slo_s else w.latency_slo_s / latency_s))
    if confidence is not None and math.isfinite(confidence):
        parts.append((w.w_confidence, min(max(confidence, 0.0), 1.0)))
    total = sum(weight for weight, _ in parts)
    return 1.0 if total <= 0 else sum(weight * value for weight, value in parts) / total


_CODE_MARKERS = re.compile(
    r"```|Traceback \(most recent|\bdef \w+\(|\bclass \w+[:(]|\bimport \w+|\bfunction\s*\w*\(|=>"
)
_LONG_CHARS = 2000


def classify_task(effort: str, prompt: str | Sequence[Mapping]) -> str:
    """Coarse task type ``<effort>:<chat|code|long>`` from cheap heuristics (no LLM call)."""
    if isinstance(prompt, str):
        text = prompt
    else:
        users = [str(m.get("content", "")) for m in prompt if m.get("role") == "user"]
        text = users[-1] if users else ""
    kind = "code" if _CODE_MARKERS.search(text) else "long" if len(text) > _LONG_CHARS else "chat"
    return f"{effort}:{kind}"


Table = dict[str, dict[str, Posterior]]


def summarize(table: Mapping[str, Mapping[str, Posterior]]) -> dict:
    """Compact readout: posterior mean and pull count per task type and arm."""
    return {
        task: {arm: {"mean": round(p.mean, 3), "pulls": p.pulls} for arm, p in arms.items()}
        for task, arms in table.items()
    }
