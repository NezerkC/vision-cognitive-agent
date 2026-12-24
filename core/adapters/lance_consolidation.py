"""LanceDB side of sleep consolidation: reads episodes and appends facts in ``memoria_fractal``.

Uses the tables and embedder of a running ``LanceDBManager``, so its searches see new facts at once. Rows are
only read or added: this module must never call update, delete, merge or overwrite on a table.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Collection, Sequence

from core.domain.consolidation import Episode, Fact, episode_id

logger = logging.getLogger("Consolidation")

FACT_KIND = "consolidated_fact"  # metadata.tipo of a fact row
_NOT_EPISODES = (FACT_KIND, "resumen_diario")  # the latter: boilerplate the pineal daemon writes on every sleep
_FACT_FILTER = f"metadata LIKE '%{FACT_KIND}%'"  # cheap prefilter; metadata.tipo decides
_HOT_MIN_W = 70.0  # same routing rule as LanceDBManager.handle_guardar
_DEFAULT_W = 100.0


def _metadata(raw) -> dict:
    try:
        meta = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return meta if isinstance(meta, dict) else {}


def _episode(row: dict) -> Episode:
    meta = _metadata(row["metadata"])
    tags, timestamp, w = meta.get("tags"), meta.get("timestamp"), row["coordenada_w"]
    return Episode(
        id=episode_id(row["text"], row["metadata"] or ""),
        text=row["text"],
        vector=tuple(row["vector"]) if row["vector"] else None,
        created_at=float(timestamp) if isinstance(timestamp, (int, float)) else None,
        tags=tuple(str(t) for t in tags) if isinstance(tags, list) else (),
        emotional_weight=min(max((_DEFAULT_W if w is None else w) / 100.0, 0.0), 1.0),
    )


class LanceConsolidationStore:
    def __init__(self, manager, scan_rows: int = 2000):
        self.manager = manager
        self.scan_rows = scan_rows  # newest rows read per tier and run

    def _tables(self) -> list:
        return [t for t in (self.manager.table, self.manager.cold_table) if t is not None]

    def recent(self, exclude: Collection[str], limit: int) -> list[Episode]:
        """Rows have no timestamp column: newest means last inserted, hot tier first."""
        found: dict[str, Episode] = {}
        for table in self._tables():
            try:
                offset = max(table.count_rows() - self.scan_rows, 0)
                columns = ["vector", "text", "coordenada_w", "metadata"]
                rows = table.search().select(columns).offset(offset).limit(self.scan_rows).to_arrow()
                texts, metas = rows["text"].to_pylist(), rows["metadata"].to_pylist()
                for i in range(rows.num_rows - 1, -1, -1):
                    if len(found) >= limit:
                        return list(found.values())
                    if not texts[i] or _metadata(metas[i]).get("tipo") in _NOT_EPISODES:
                        continue
                    key = episode_id(texts[i], metas[i] or "")
                    if key not in exclude and key not in found:
                        found[key] = _episode(rows.slice(i, 1).to_pylist()[0])
            except Exception as e:
                logger.warning(f"Could not read episodes from a memory tier: {e}")
        return list(found.values())

    def _fact_metadata(self) -> list[dict]:
        found = []
        for table in self._tables():
            rows = table.search().where(_FACT_FILTER).select(["metadata"]).limit(None).to_arrow()
            found.extend(_metadata(raw) for raw in rows["metadata"].to_pylist())
        return [m for m in found if m.get("tipo") == FACT_KIND]

    def cited_episode_ids(self) -> set[str] | None:
        try:
            return {i for meta in self._fact_metadata() for i in meta.get("source_episode_ids") or ()}
        except Exception as e:
            logger.warning(f"Could not read stored facts: {e}")
            return None

    def append(self, facts: Sequence[Fact]) -> bool:
        try:
            stored = {meta.get("fact_id") for meta in self._fact_metadata()}
            new = [f for f in facts if f.id not in stored]
            if new:
                # One batch shares its weight, hence its tier: a single add commits all its facts or none.
                hot = new[0].emotional_weight * 100.0 >= _HOT_MIN_W or self.manager.cold_table is None
                table = self.manager.table if hot else self.manager.cold_table
                table.add([self._row(f, "hot" if hot else "cold") for f in new])
            return True
        except Exception as e:
            logger.error(f"Could not store consolidated facts: {e}")
            return False

    def _row(self, fact: Fact, tier: str) -> dict:
        meta = {
            "tipo": FACT_KIND,
            "source": "consolidation",
            "fact_id": fact.id,
            "source_episode_ids": list(fact.source_episode_ids),
            "timestamp": fact.created_at,
            "tier": tier,
        }
        return {
            "vector": self.manager.embedder.embed_query(fact.text),
            "text": fact.text,
            "coordenada_x": 0.0,
            "coordenada_y": 0.0,
            "coordenada_z": 0.0,
            "coordenada_w": fact.emotional_weight * 100.0,
            "escala_magnitud": "KB",
            "metadata": json.dumps(meta),
        }
