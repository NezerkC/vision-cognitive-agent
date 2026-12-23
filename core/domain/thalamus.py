"""Thalamus: salience-based context gating. Pure, no I/O.

Candidate context items (memory hits, tool outputs, notes) are scored by salience and packed greedily into a
token budget. Pinned items go first; nothing is ever packed past the budget.

    salience = sum(w_k * s_k) / sum(w_k)  over the known signals k in {similarity, recency, emotion}
               (neutral when none is known) + pinned_bonus if pinned
    recency  = 0.5 ** (age_s / half_life_s)
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields
from enum import StrEnum

from core.domain.context_budget import Estimator, estimate_tokens

OVER_BUDGET = "over_budget"
_ELLIPSIS = "…"


class SourceKind(StrEnum):
    MEMORY = "memory"
    TOOL = "tool"
    NOTEBOOK = "notebook"
    SYSTEM = "system"


@dataclass(frozen=True)
class ContextItem:
    id: str
    text: str
    source: SourceKind = SourceKind.MEMORY
    similarity: float | None = None  # 0..1, relative to the query
    age_s: float | None = None
    pinned: bool = False  # explicitly requested: packed before everything else
    emotional_weight: float | None = None  # 0..1


@dataclass(frozen=True)
class SalienceWeights:
    w_similarity: float = 0.6
    w_recency: float = 0.2
    w_emotion: float = 0.2
    half_life_s: float = 86400.0
    pinned_bonus: float = 1.0
    neutral: float = 0.5

    @classmethod
    def from_mapping(cls, data: Mapping | None) -> SalienceWeights:
        values = {}
        for f in fields(cls):
            if data and f.name in data:
                try:
                    value = float(data[f.name])
                except (TypeError, ValueError):
                    continue
                if math.isfinite(value) and value >= 0 and (f.name != "half_life_s" or value > 0):
                    values[f.name] = value
        return cls(**values)


def _unit(value: float | None) -> float | None:
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return min(max(value, 0.0), 1.0) if math.isfinite(value) else None


def salience(item: ContextItem, weights: SalienceWeights = SalienceWeights()) -> float:
    recency = None
    if item.age_s is not None and math.isfinite(item.age_s):
        recency = 0.5 ** (max(item.age_s, 0.0) / weights.half_life_s)
    signals = (
        (weights.w_similarity, _unit(item.similarity)),
        (weights.w_recency, recency),
        (weights.w_emotion, _unit(item.emotional_weight)),
    )
    known = [(w, s) for w, s in signals if s is not None and w > 0]
    total = sum(w for w, _ in known)
    score = sum(w * s for w, s in known) / total if total > 0 else weights.neutral
    return score + (weights.pinned_bonus if item.pinned else 0.0)


@dataclass(frozen=True)
class PackedItem:
    item: ContextItem
    salience: float
    tokens: int
    text: str  # what to render: the item text, or a prefix of it when truncated
    truncated: bool = False


@dataclass(frozen=True)
class DroppedItem:
    item: ContextItem
    salience: float
    tokens: int
    reason: str


@dataclass(frozen=True)
class PackResult:
    kept: tuple[PackedItem, ...]
    dropped: tuple[DroppedItem, ...]
    used_tokens: int
    budget_tokens: int

    def summary(self) -> dict:
        reasons: dict[str, int] = {}
        for d in self.dropped:
            reasons[d.reason] = reasons.get(d.reason, 0) + 1
        return {
            "kept": len(self.kept),
            "dropped": len(self.dropped),
            "used_tokens": self.used_tokens,
            "budget_tokens": self.budget_tokens,
            "truncated": sum(p.truncated for p in self.kept),
            "dropped_reasons": reasons,
        }


def _truncate(text: str, room: int, estimator: Estimator) -> str | None:
    """Longest prefix (+ ellipsis) whose estimate fits ``room``; assumes a monotonic estimator."""
    lo, hi, best = 1, len(text) - 1, None
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = text[:mid] + _ELLIPSIS
        if estimator(candidate) <= room:
            best, lo = candidate, mid + 1
        else:
            hi = mid - 1
    return best


def pack(
    items: Sequence[ContextItem],
    budget_tokens: int,
    estimator: Estimator = estimate_tokens,
    weights: SalienceWeights = SalienceWeights(),
    allow_truncate: bool = False,
    min_truncated_tokens: int = 32,
) -> PackResult:
    """Greedy by salience: pinned first, then higher salience, then shorter, then input order."""
    budget = max(int(budget_tokens), 0)
    scored = [(item, salience(item, weights), estimator(item.text), i) for i, item in enumerate(items)]
    scored.sort(key=lambda s: (not s[0].pinned, -s[1], s[2], s[3]))
    kept, dropped, used = [], [], 0
    for item, score, tokens, _ in scored:
        room = budget - used
        if tokens <= room:
            kept.append(PackedItem(item, score, tokens, item.text))
            used += tokens
            continue
        text = _truncate(item.text, room, estimator) if allow_truncate and room >= min_truncated_tokens else None
        if text is not None:
            size = estimator(text)
            kept.append(PackedItem(item, score, size, text, truncated=True))
            used += size
        else:
            dropped.append(DroppedItem(item, score, tokens, OVER_BUDGET))
    return PackResult(tuple(kept), tuple(dropped), used, budget)


def context_budget(context_tokens: int, share: float, fixed_tokens: int = 0) -> int:
    """Tokens for gated context: a share of the regulated window, never eating the fixed prompt."""
    return max(0, min(math.floor(context_tokens * share), context_tokens - fixed_tokens))


@dataclass(frozen=True)
class ThalamusConfig:
    enabled: bool = True
    context_share: float = 0.5  # of Regulation.context_tokens; the rest is the fixed prompt and the answer
    candidate_top_n: int = 8  # memory hits retrieved when the packer is active (legacy retrieval: 3)
    allow_truncate: bool = False
    min_truncated_tokens: int = 32
    weights: SalienceWeights = field(default_factory=SalienceWeights)

    @classmethod
    def from_mapping(cls, data: Mapping | None) -> ThalamusConfig:
        data = data or {}
        default = cls()
        values: dict = {"weights": SalienceWeights.from_mapping(data.get("weights"))}
        if isinstance(data.get("enabled"), bool):
            values["enabled"] = data["enabled"]
        if isinstance(data.get("allow_truncate"), bool):
            values["allow_truncate"] = data["allow_truncate"]
        try:
            share = float(data.get("context_share", default.context_share))
            values["context_share"] = share if 0.0 < share <= 1.0 else default.context_share
        except (TypeError, ValueError):
            pass
        for name in ("candidate_top_n", "min_truncated_tokens"):
            try:
                number = int(data.get(name, getattr(default, name)))
                if number > 0:
                    values[name] = number
            except (TypeError, ValueError):
                pass
        return cls(**values)
