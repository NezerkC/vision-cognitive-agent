"""JSON Lines audit of discarded memories (append only, rotated by size, lazy path)."""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Sequence
from pathlib import Path

from core import paths
from core.domain.ingest_gate import Discard

logger = logging.getLogger("IngestGate")

_DEFAULT_FILE = "ingest_audit.jsonl"


class JsonlIngestAudit:
    def __init__(self, path: str | Path | None = None, max_bytes: int = 5_000_000):
        self._path = Path(path) if path is not None else None  # None: resolved under the data dir at use
        self._max_bytes = max_bytes  # past this size the file becomes "<name>.1", replacing the previous one

    @property
    def path(self) -> Path:
        return self._path or paths.data_path(_DEFAULT_FILE)

    def record(self, discards: Sequence[Discard]) -> None:
        if not discards:
            return
        try:
            path, now = self.path, time.time()
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size >= self._max_bytes:
                os.replace(path, path.with_name(f"{path.name}.1"))
            with open(path, "a", encoding="utf-8") as f:
                for d in discards:
                    line = {"at": now, "reason": d.reason, "content_id": d.content_id, "metadata": dict(d.metadata)}
                    f.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
        except Exception as e:
            logger.warning(f"Could not write the ingestion audit: {e}")
