"""Sleep consolidation: pure domain, no I/O.

While the system is calm and idle, similar episodes are grouped and distilled into facts that cite them.
Consolidation is additive: nothing here describes a change to an existing episode.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, fields
from operator import mul

from core.domain.homeostasis import AffectiveState, Regulation


@dataclass(frozen=True)
class Episode:
    id: str
    text: str
    vector: tuple[float, ...] | None = None
    created_at: float | None = None
    tags: tuple[str, ...] = ()
    emotional_weight: float = 1.0  # 0..1


@dataclass(frozen=True)
class Fact:
    id: str
    text: str
    source_episode_ids: tuple[str, ...]
    created_at: float
    emotional_weight: float = 1.0  # mean of its sources, so it ranks like them


@dataclass(frozen=True)
class ConsolidationConfig:
    enabled: bool = False
    interval_s: float = 300.0  # time between gate checks
    idle_seconds: float = 600.0
    min_pending: int = 6
    max_episodes: int = 200  # newest pending episodes considered per run (clustering is quadratic)
    similarity_threshold: float = 0.75
    min_cluster_size: int = 3
    max_cluster_size: int = 8
    max_clusters_per_run: int = 3  # upper bound of LLM requests per run
    max_facts: int = 3  # per cluster
    max_attempts: int = 3  # failed reflections before a batch is given up
    retry_backoff_s: float = 21600.0  # wait between attempts, so an overnight outage does not use them all
    effort: str = "esfuerzo_bajo"

    @classmethod
    def from_mapping(cls, data: Mapping | None) -> ConsolidationConfig:
        """Build from config; unknown keys and invalid values fall back to the defaults."""
        data = data if isinstance(data, Mapping) else {}
        values: dict = {}
        for f in fields(cls):
            raw, default = data.get(f.name), f.default
            if isinstance(default, (bool, str)):
                if type(raw) is type(default) and raw != "":
                    values[f.name] = raw
            elif isinstance(raw, (int, float)) and not isinstance(raw, bool) and math.isfinite(raw):
                number = type(default)(raw)
                if number > 0 and (f.name != "similarity_threshold" or number <= 1):
                    values[f.name] = number
        config = cls(**values)
        if config.min_cluster_size > config.max_cluster_size:
            sizes = {"min_cluster_size": cls.min_cluster_size, "max_cluster_size": cls.max_cluster_size}
            config = cls(**{**values, **sizes})
        return config


@dataclass(frozen=True)
class SleepDecision:
    allowed: bool
    reason: str = ""  # why not, when not allowed


def should_sleep(
    regulation: Regulation | None, idle_seconds: float, pending: int | None, config: ConsolidationConfig
) -> SleepDecision:
    """``pending=None`` means not counted yet: only the conditions that need no memory read are checked."""
    if not config.enabled:
        return SleepDecision(False, "disabled")
    if regulation is None or regulation.state is not AffectiveState.CALM:
        return SleepDecision(False, f"not calm: {regulation.state.value if regulation else 'unknown'}")
    if not idle_seconds >= config.idle_seconds:
        return SleepDecision(False, f"not idle: {idle_seconds:.0f}s < {config.idle_seconds:.0f}s")
    if pending is not None and pending < config.min_pending:
        return SleepDecision(False, f"too few pending episodes: {pending} < {config.min_pending}")
    return SleepDecision(True)


def _unit(vector: Sequence[float] | None) -> tuple[float, ...] | None:
    norm = math.sqrt(sum(map(mul, vector, vector))) if vector else 0.0
    return tuple(x / norm for x in vector) if math.isfinite(norm) and norm > 0 else None


def cluster(episodes: Iterable[Episode], threshold: float, min_size: int, max_size: int) -> list[list[Episode]]:
    """Group episodes around the densest seeds by cosine similarity.

    The seed is the unassigned episode with most unassigned neighbors (ties: smallest id); it takes its
    ``max_size - 1`` closest ones. Every member is therefore within ``threshold`` of the seed (no chaining), and
    the result does not depend on input order. Episodes without a usable vector are never grouped.
    """
    by_id = {e.id: e for e in episodes}
    units = {i: u for i in sorted(by_id) if (u := _unit(by_id[i].vector)) is not None}
    ids = list(units)
    near: dict[str, dict[str, float]] = {i: {} for i in ids}
    for n, a in enumerate(ids):
        for b in ids[n + 1 :]:
            if len(units[a]) == len(units[b]):
                similarity = sum(map(mul, units[a], units[b]))
                if similarity >= threshold:
                    near[a][b] = near[b][a] = similarity
    clusters, free = [], set(ids)
    while free:
        seed = min(free, key=lambda i: (-len(near[i].keys() & free), i))
        closest = sorted(near[seed].keys() & free, key=lambda i: (-near[seed][i], i))
        members = [seed, *closest[: max_size - 1]]
        if len(members) < min_size:
            break  # the densest seed is too small, so every other one is too
        clusters.append([by_id[i] for i in sorted(members)])
        free.difference_update(members)
    return clusters


def _digest(parts: Iterable[str]) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8", "surrogatepass")).hexdigest()[:16]


def episode_id(text: str, metadata: str) -> str:
    """Memory rows have no id column, so identity is their content (identical rows are one episode)."""
    return f"ep-{_digest((text, metadata))}"


def batch_key(episode_ids: Iterable[str]) -> str:
    return _digest(sorted(set(episode_ids)))


def build_facts(texts: Sequence[str], episodes: Sequence[Episode], created_at: float) -> list[Fact]:
    """Fact ids derive from the batch, so writing the same batch again is detectable."""
    sources = tuple(sorted({e.id for e in episodes}))
    weight = round(sum(e.emotional_weight for e in episodes) / len(episodes), 4)
    return [Fact(f"fact-{batch_key(sources)}-{i}", t, sources, created_at, weight) for i, t in enumerate(texts)]


@dataclass(frozen=True)
class Failure:
    attempts: int
    last_at: float


@dataclass
class JournalState:
    done: dict[str, tuple[str, ...]] = field(default_factory=dict)  # batch key -> episode ids
    failures: dict[str, Failure] = field(default_factory=dict)

    def consumed(self) -> set[str]:
        return {i for ids in self.done.values() for i in ids}

    def mark_done(self, key: str, episode_ids: Sequence[str]) -> None:
        self.done[key] = tuple(episode_ids)
        self.failures.pop(key, None)

    def mark_failed(self, key: str, now: float) -> None:
        previous = self.failures.get(key)
        self.failures[key] = Failure(previous.attempts + 1 if previous else 1, now)

    def may_try(self, key: str, now: float, config: ConsolidationConfig) -> bool:
        if key in self.done:
            return False
        failure = self.failures.get(key)
        return failure is None or (
            failure.attempts < config.max_attempts and now - failure.last_at >= config.retry_backoff_s
        )
