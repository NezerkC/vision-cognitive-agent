"""JSON file store for basal-ganglia posteriors (atomic writes, tolerant reads, lazy path)."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path

from core import paths
from core.domain.basal_ganglia import Posterior, Table

logger = logging.getLogger("BasalGanglia")

_VERSION = 1
_DEFAULT_FILE = "basal_ganglia.json"
_warned: set[str] = set()  # corrupt files already reported (log once per path and process)


def _decode(data) -> Table:
    arms_by_task = data["arms"] if isinstance(data, dict) else None
    if not isinstance(arms_by_task, dict):
        raise ValueError("missing 'arms' object")
    table: Table = {}
    for task, arms in arms_by_task.items():
        table[str(task)] = {}
        for arm, p in arms.items():
            posterior = Posterior(float(p["alpha"]), float(p["beta"]), int(p.get("pulls", 0)))
            if not (posterior.alpha > 0 and posterior.beta > 0 and posterior.pulls >= 0):
                raise ValueError(f"invalid posterior for {task}/{arm}")
            table[str(task)][str(arm)] = posterior
    return table


class JsonPosteriorStore:
    def __init__(self, path: str | Path | None = None):
        self._path = Path(path) if path is not None else None  # None: resolved under the data dir at use

    @property
    def path(self) -> Path:
        return self._path or paths.data_path(_DEFAULT_FILE)

    def load(self) -> Table:
        path = self.path
        try:
            return _decode(json.loads(path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return {}
        except Exception as e:
            if str(path) not in _warned:
                _warned.add(str(path))
                logger.warning(f"Ignoring unreadable basal ganglia store {path}: {e}. Starting fresh.")
            return {}

    def save(self, table: Table) -> None:
        path = self.path
        payload = {
            "version": _VERSION,
            "arms": {
                task: {arm: {"alpha": p.alpha, "beta": p.beta, "pulls": p.pulls} for arm, p in arms.items()}
                for task, arms in table.items()
            },
        }
        tmp = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=1, sort_keys=True)
            os.replace(tmp, path)
        except Exception as e:
            logger.warning(f"Could not save basal ganglia store {path}: {e}")
            if tmp and os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
