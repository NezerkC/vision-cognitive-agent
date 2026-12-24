"""Basal ganglia service: wires the pure bandit policy to a posterior store and an RNG."""

from __future__ import annotations

import logging
import random
import threading
from collections.abc import Mapping, Sequence

from core.domain.basal_ganglia import (
    Arm,
    BanditConfig,
    RewardWeights,
    Table,
    choose,
    reward,
    summarize,
    update,
)
from core.domain.homeostasis import Regulation
from core.ports.basal_ganglia import PosteriorStorePort

logger = logging.getLogger("BasalGanglia")

_DEFAULT_PERSIST_EVERY = 5


class BasalGanglia:
    """Lazy: the store is read on first use and written every ``persist_every`` updates.

    Up to ``persist_every - 1`` outcomes can be lost on a crash; that only slows learning.
    """

    def __init__(
        self,
        store: PosteriorStorePort,
        config: BanditConfig | None = None,
        weights: RewardWeights | None = None,
        rng: random.Random | None = None,
        persist_every: int = _DEFAULT_PERSIST_EVERY,
    ):
        self.store = store
        self.config = config or BanditConfig()
        self.weights = weights or RewardWeights()
        self.rng = rng or random.Random()
        self.persist_every = max(1, persist_every)
        self._table: Table | None = None
        self._pending = 0
        self._lock = threading.Lock()

    @classmethod
    def from_config(cls, cfg: Mapping, store: PosteriorStorePort | None = None) -> BasalGanglia:
        if store is None:
            from core.adapters.posterior_store import JsonPosteriorStore

            store = JsonPosteriorStore()
        try:
            persist_every = int(cfg.get("persist_every", _DEFAULT_PERSIST_EVERY))
        except (TypeError, ValueError):
            persist_every = _DEFAULT_PERSIST_EVERY
        return cls(
            store,
            BanditConfig.from_mapping(cfg),
            RewardWeights.from_mapping(cfg.get("reward")),
            persist_every=persist_every,
        )

    def _loaded(self) -> Table:
        if self._table is None:
            self._table = self.store.load()
        return self._table

    def choose(self, task_type: str, arms: Sequence[Arm], regulation: Regulation) -> Arm | None:
        with self._lock:
            posteriors = dict(self._loaded().get(task_type, {}))
            return choose(arms, posteriors, self.rng, regulation, self.config.prior)

    def observe(
        self, task_type: str, arm: str, success: bool, latency_s: float | None = None, confidence: float | None = None
    ) -> float:
        """Turn one call outcome into a reward, update the arm, persist when due. Returns the reward."""
        value = reward(success, latency_s, confidence, self.weights)
        with self._lock:
            arms = self._loaded().setdefault(task_type, {})
            arms[arm] = update(arms.get(arm, self.config.prior), value, self.config)
            self._pending += 1
            due = self._pending >= self.persist_every
        if due:
            self.flush()
        return value

    def flush(self) -> None:
        with self._lock:
            if self._table is None or not self._pending:
                return
            snapshot = {task: dict(arms) for task, arms in self._table.items()}
            self._pending = 0
        self.store.save(snapshot)

    def summary(self) -> dict:
        with self._lock:
            return summarize(self._loaded())
