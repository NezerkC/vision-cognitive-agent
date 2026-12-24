"""Ports for sleep consolidation. Adapters degrade instead of raising."""

from collections.abc import Collection, Sequence
from typing import Protocol

from core.domain.consolidation import Episode, Fact, JournalState


class EpisodeSourcePort(Protocol):
    """Read-only view of stored episodes."""

    def recent(self, exclude: Collection[str], limit: int) -> list[Episode]:
        """Newest episodes whose id is not in ``exclude``; facts are never returned as episodes."""
        ...


class FactStorePort(Protocol):
    """Append-only: there is deliberately no way to update or delete through this port."""

    def cited_episode_ids(self) -> set[str] | None:
        """Episodes already cited by a stored fact, or ``None`` when that cannot be read."""
        ...

    def append(self, facts: Sequence[Fact]) -> bool:
        """Store the facts of one batch, skipping ids already present. ``False`` when they were not written."""
        ...


class ConsolidationJournalPort(Protocol):
    """Remembers processed and failed batches. A missing or corrupt journal loads empty."""

    def load(self) -> JournalState: ...

    def save(self, state: JournalState) -> None: ...


class ReflectorPort(Protocol):
    async def reflect(self, episodes: Sequence[Episode], max_facts: int) -> list[str]:
        """Facts distilled from a cluster; empty when nothing usable came back."""
        ...
