"""JSON file journal for sleep consolidation (atomic writes, tolerant reads, lazy path)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from core import paths
from core.adapters.atomic_json import write_json_atomic
from core.domain.consolidation import Failure, JournalState

logger = logging.getLogger("Consolidation")

_VERSION = 1
_DEFAULT_FILE = "consolidation_journal.json"


def _decode(data) -> JournalState:
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    done = {str(k): tuple(str(i) for i in ids) for k, ids in data.get("batches", {}).items()}
    failures = {str(k): Failure(int(f["attempts"]), float(f["last_at"])) for k, f in data.get("failures", {}).items()}
    return JournalState(done, failures)


class JsonConsolidationJournal:
    def __init__(self, path: str | Path | None = None):
        self._path = Path(path) if path is not None else None  # None: resolved under the data dir at use

    @property
    def path(self) -> Path:
        return self._path or paths.data_path(_DEFAULT_FILE)

    def load(self) -> JournalState:
        try:
            return _decode(json.loads(self.path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return JournalState()
        except Exception as e:
            logger.warning(f"Ignoring unreadable consolidation journal {self.path}: {e}. Stored facts still count.")
            return JournalState()

    def save(self, state: JournalState) -> None:
        payload = {
            "version": _VERSION,
            "batches": {key: list(ids) for key, ids in state.done.items()},
            "failures": {k: {"attempts": f.attempts, "last_at": f.last_at} for k, f in state.failures.items()},
        }
        try:
            write_json_atomic(self.path, payload)
        except Exception as e:
            logger.warning(f"Could not save consolidation journal {self.path}: {e}")
