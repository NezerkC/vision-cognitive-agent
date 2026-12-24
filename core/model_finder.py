"""Model finder: lists models from a catalog and says how each one would run on this PC."""

from __future__ import annotations

import re
from collections import OrderedDict
from dataclasses import asdict, dataclass, replace
from typing import Any, Literal

from core.domain.model_fit import (
    CONTEXT_STEPS,
    GIB,
    HardwareProfile,
    KvCache,
    LowBitTuning,
    ModelShape,
    estimate,
    fidelity,
    kv_cache_risk,
    largest_context,
    max_bits_per_weight,
    shape_from_header,
)
from core.ports.model_catalog import HardwareProbePort, ModelCatalogPort, ModelSummary, RepoListing

GOOD_BITS = 4.0
"""From here up, quantization barely changes the answers."""
LOWEST_BITS = 2.5
_REMEMBERED_REPOS = 32

Reach = Literal["gpu", "compressed", "mixed", "none"]


@dataclass(frozen=True)
class _Analyzed:
    listing: RepoListing
    shapes: dict[str, ModelShape]
    tables: frozenset[str] = frozenset()
    """Files that only hold lookup tables. Each version already counts the smallest one."""
    table: str | None = None


class ModelFinder:
    def __init__(self, catalog: ModelCatalogPort, probe: HardwareProbePort) -> None:
        self.catalog = catalog
        self.probe = probe
        self._remembered: OrderedDict[str, _Analyzed] = OrderedDict()

    def hardware(self) -> dict[str, Any]:
        return asdict(self.probe.read())

    async def search(self, query: str, limit: int = 30) -> list[dict[str, Any]]:
        hardware = self.probe.read()
        models = await self.catalog.search(query, limit)
        return [
            {**asdict(model), "reach": reach(model, hardware), "max_bits": _max_bits(model, hardware)}
            for model in models
        ]

    async def analyze(self, repo: str, context: int, kv_cache: KvCache = "f16") -> dict[str, Any]:
        hardware = self.probe.read()
        analyzed = await self._read(repo, hardware)
        quants = []
        for quant in analyzed.listing.quants:  # smallest first
            if quant.label in analyzed.tables:
                continue
            shape = analyzed.shapes.get(quant.label)
            entry = {"label": quant.label, "size_gb": quant.total_bytes / GIB, "files": len(quant.parts), "fit": None}
            if shape is not None:
                entry["fit"] = asdict(estimate(shape, hardware, context, kv_cache))
                entry["largest_gpu_context"] = largest_context(shape, hardware, kv_cache)
                entry["bits_per_weight"] = shape.bits_per_weight
                entry["fidelity"] = fidelity(shape.bits_per_weight, low_bit_tuning(repo, quant.label))
            elif _exceeds_memory(quant.total_bytes, hardware):
                entry["fit"] = {"placement": "none"}
            quants.append(entry)

        shape = next(iter(analyzed.shapes.values()), None)
        table = next((q for q in analyzed.listing.quants if q.label == analyzed.table), None)
        max_context = shape.max_context if shape else None
        architecture = shape.architecture if shape else ""
        recommended = _best_in_gpu(analyzed.shapes, hardware, context, kv_cache)
        suggestion = None
        if kv_cache == "f16":
            better = _best_in_gpu(analyzed.shapes, hardware, context, "q8_0")
            if better and better != recommended:
                suggestion = {"kv_cache": "q8_0", "label": better, "risk": kv_cache_risk(architecture, "q8_0")}
        return {
            "repo": repo,
            "license": analyzed.listing.license,
            "gated": analyzed.listing.gated,
            "architecture": architecture or None,
            "is_moe": shape.is_moe if shape else None,
            "max_context": max_context,
            "contexts": [c for c in CONTEXT_STEPS if c <= (max_context or CONTEXT_STEPS[-1])],
            "context": context,
            "kv_cache": kv_cache,
            "kv_risk": kv_cache_risk(architecture, kv_cache),
            "kv_suggestion": suggestion,
            "hardware": asdict(hardware),
            "quants": quants,
            "table_file": table and {"label": table.label, "size_gb": table.total_bytes / GIB},
            "recommended": recommended,
        }

    async def _read(self, repo: str, hardware: HardwareProfile) -> _Analyzed:
        if repo in self._remembered:
            self._remembered.move_to_end(repo)
            return self._remembered[repo]
        listing = await self.catalog.quants(repo)
        candidates = tuple(q for q in listing.quants if not _exceeds_memory(q.total_bytes, hardware))
        headers = await self.catalog.headers(listing, candidates)
        analyzed = _with_tables(listing, {label: shape_from_header(header) for label, header in headers.items()})
        self._remembered[repo] = analyzed
        if len(self._remembered) > _REMEMBERED_REPOS:
            self._remembered.popitem(last=False)
        return analyzed


def _with_tables(listing: RepoListing, shapes: dict[str, ModelShape]) -> _Analyzed:
    """Some models keep a lookup table in its own file, which every version needs loaded in RAM."""
    tables = {label: shape for label, shape in shapes.items() if shape.bits_per_weight is None}
    if not tables:
        return _Analyzed(listing, shapes)
    smallest = min(tables, key=lambda label: tables[label].lookup_bytes)
    extra = tables[smallest].lookup_bytes
    versions = {
        label: replace(shape, lookup_bytes=shape.lookup_bytes + extra)
        for label, shape in shapes.items()
        if label not in tables
    }
    return _Analyzed(listing, versions, frozenset(tables), smallest)


def reach(model: ModelSummary, hardware: HardwareProfile) -> Reach | None:
    """First filter, from the number of parameters alone."""
    if not model.parameters:
        return None
    bits = max_bits_per_weight(model.parameters, hardware) or 0.0
    if bits >= GOOD_BITS:
        return "gpu"
    if bits >= LOWEST_BITS:
        return "compressed"
    return "none" if _exceeds_memory(model.parameters * GOOD_BITS / 8, hardware) else "mixed"


def _max_bits(model: ModelSummary, hardware: HardwareProfile) -> float | None:
    return max_bits_per_weight(model.parameters, hardware) if model.parameters else None


def _best_in_gpu(
    shapes: dict[str, ModelShape], hardware: HardwareProfile, context: int, kv_cache: KvCache
) -> str | None:
    """The version closest to the original among those that run entirely from VRAM."""
    fitting = {
        label: shape.bits_per_weight or 0.0
        for label, shape in shapes.items()
        if estimate(shape, hardware, context, kv_cache).placement == "gpu"
    }
    return max(fitting, key=lambda label: fitting[label], default=None)


def low_bit_tuning(*names: str) -> LowBitTuning | None:
    """GGUF files do not say how they were tuned, so the name is the only hint."""
    text = "/".join(names)
    if re.search(r"(^|[-_/])qat([-_./]|$)", text, re.IGNORECASE):
        return "qat"
    return "optimized" if re.search(r"(^|[-_/])gsq([-_./]|$)", text, re.IGNORECASE) else None


def _exceeds_memory(size: float, hardware: HardwareProfile) -> bool:
    return size / GIB > hardware.usable_vram_gb + hardware.usable_ram_gb
