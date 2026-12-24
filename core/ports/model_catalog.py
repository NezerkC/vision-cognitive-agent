"""Ports of the model finder: where models are listed and what hardware will run them."""

from dataclasses import dataclass
from typing import Literal, Protocol

from core.domain.gguf_header import GgufHeader
from core.domain.model_fit import HardwareProfile

CatalogFailure = Literal["invalid", "auth", "not_found", "rate_limited", "offline"]


class CatalogError(Exception):
    def __init__(self, reason: CatalogFailure, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason: CatalogFailure = reason


@dataclass(frozen=True)
class ModelSummary:
    repo: str
    downloads: int
    likes: int
    gated: bool
    updated: str | None
    parameters: float | None
    architecture: str | None
    max_context: int | None


@dataclass(frozen=True)
class QuantFile:
    """One quantization of a model; large ones are split into several files."""

    label: str
    parts: tuple[tuple[str, int], ...]
    """(path in the repository, bytes)."""

    @property
    def total_bytes(self) -> int:
        return sum(size for _, size in self.parts)


@dataclass(frozen=True)
class RepoListing:
    repo: str
    revision: str
    gated: bool
    license: str | None
    quants: tuple[QuantFile, ...]


class ModelCatalogPort(Protocol):
    """Raises only ``CatalogError``."""

    async def search(self, query: str, limit: int) -> list[ModelSummary]: ...

    async def quants(self, repo: str) -> RepoListing: ...

    async def headers(self, listing: RepoListing, quants: tuple[QuantFile, ...]) -> dict[str, GgufHeader]:
        """Headers by quant label. Quants whose header cannot be read are left out."""
        ...


class HardwareProbePort(Protocol):
    """Never raises; unknown values are ``None``."""

    def read(self) -> HardwareProfile: ...
