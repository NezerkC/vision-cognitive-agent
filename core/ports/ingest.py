"""Port for the ingestion gate. Adapters degrade instead of raising."""

from collections.abc import Sequence
from typing import Protocol

from core.domain.ingest_gate import Discard


class IngestAuditPort(Protocol):
    """Keeps a trace of everything the gate did not store."""

    def record(self, discards: Sequence[Discard]) -> None: ...
