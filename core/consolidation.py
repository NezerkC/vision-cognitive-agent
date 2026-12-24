"""Hippocampus sleep: application service that distills similar episodes into facts while calm and idle."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from core.domain.consolidation import (
    ConsolidationConfig,
    Episode,
    JournalState,
    SleepDecision,
    batch_key,
    build_facts,
    cluster,
    should_sleep,
)
from core.domain.homeostasis import Regulation
from core.ports.consolidation import ConsolidationJournalPort, EpisodeSourcePort, FactStorePort, ReflectorPort

logger = logging.getLogger("Consolidation")


@dataclass
class RunSummary:
    reason: str = "completed"  # or why the run did not start / stopped early
    pending: int = 0
    clusters: int = 0  # reflected on, successfully or not
    facts: int = 0
    failed: int = 0


class Consolidator:
    """Additive only: existing episodes are read, never changed. Storage and clustering run in worker threads."""

    def __init__(
        self,
        source: EpisodeSourcePort,
        facts: FactStorePort,
        journal: ConsolidationJournalPort,
        reflector: ReflectorPort,
        regulate: Callable[[], Regulation],
        idle_seconds: Callable[[], float],
        config: ConsolidationConfig,
        clock: Callable[[], float] = time.time,
    ):
        self.source = source
        self.facts = facts
        self.journal = journal
        self.reflector = reflector
        self.regulate = regulate
        self.idle_seconds = idle_seconds
        self.config = config
        self.clock = clock
        self._state: JournalState | None = None  # read once; kept so attempts stay bounded if saving fails

    async def run_forever(self) -> None:
        """Check the gate every ``interval_s`` until cancelled. Returns at once when disabled."""
        while self.config.enabled:
            await asyncio.sleep(self.config.interval_s)
            await self.run_once()

    async def run_once(self) -> RunSummary:
        """One bounded pass. Never raises (cancellation aside)."""
        summary = RunSummary()
        try:
            gate = self._gate()
            if not gate.allowed:
                summary.reason = gate.reason
                logger.debug(f"Consolidation skipped: {gate.reason}")
                return summary
            await self._consolidate(summary)
        except Exception as e:
            summary.reason = f"error: {e}"
            logger.error(f"Consolidation run failed: {e}")
        logger.info(
            f"Consolidation: {summary.facts} facts from {summary.clusters} clusters ({summary.failed} failed), "
            f"{summary.pending} episodes pending at start; {summary.reason}"
        )
        return summary

    def _gate(self, pending: int | None = None) -> SleepDecision:
        if not self.config.enabled:
            return SleepDecision(False, "disabled")
        return should_sleep(self.regulate(), self.idle_seconds(), pending, self.config)

    async def _consolidate(self, summary: RunSummary) -> None:
        cfg = self.config
        if self._state is None:
            self._state = await asyncio.to_thread(self.journal.load)
        # Stored facts name their sources, so a lost journal cannot cause duplicates.
        cited = await asyncio.to_thread(self.facts.cited_episode_ids)
        if cited is None:
            summary.reason = "fact store unreadable"
            return
        exclude = self._state.consumed() | cited
        pending = await asyncio.to_thread(self.source.recent, exclude, cfg.max_episodes)
        summary.pending = len(pending)
        gate = self._gate(len(pending))
        if not gate.allowed:
            summary.reason = gate.reason
            return
        clusters = await asyncio.to_thread(
            cluster, pending, cfg.similarity_threshold, cfg.min_cluster_size, cfg.max_cluster_size
        )
        due = [c for c in clusters if self._state.may_try(batch_key(e.id for e in c), self.clock(), cfg)]
        for episodes in due[: cfg.max_clusters_per_run]:
            gate = self._gate()
            if not gate.allowed:
                summary.reason = gate.reason
                return
            await self._reflect(episodes, summary)

    async def _reflect(self, episodes: list[Episode], summary: RunSummary) -> None:
        key = batch_key(e.id for e in episodes)
        summary.clusters += 1
        try:
            texts = await self.reflector.reflect(episodes, self.config.max_facts)
        except Exception as e:
            logger.warning(f"Reflection failed: {e}")
            texts = []
        facts = build_facts(texts, episodes, self.clock())
        if facts and await asyncio.to_thread(self.facts.append, facts):
            self._state.mark_done(key, facts[0].source_episode_ids)
            summary.facts += len(facts)
        else:
            self._state.mark_failed(key, self.clock())
            summary.failed += 1
        await asyncio.to_thread(self.journal.save, self._state)
