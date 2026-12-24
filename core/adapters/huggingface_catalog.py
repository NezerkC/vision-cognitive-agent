"""Model catalog backed by the Hugging Face Hub.

Reads only the first megabytes of each GGUF file. Quants of one repository share the tokenizer, which is nearly all
of the header, so it is downloaded once and the other files only give up their tensor table.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import defaultdict
from collections.abc import Callable
from urllib.parse import quote

import httpx

from core.domain.gguf_header import (
    GgufHeader,
    IncompleteHeaderError,
    InvalidHeaderError,
    locate_tensor_table,
    parse_header,
    parse_tensor_table,
    read_tensor_count,
)
from core.ports.model_catalog import CatalogError, ModelSummary, QuantFile, RepoListing

logger = logging.getLogger("ModelCatalog")
# httpx logs every URL at INFO, and downloads redirect to signed links that work for anyone who reads them.
logging.getLogger("httpx").setLevel(logging.WARNING)

BASE_URL = "https://huggingface.co"
TIMEOUT = httpx.Timeout(20.0, connect=8.0)
MB = 1024**2
FIRST_READ = 8 * MB
MAX_HEADER = 64 * MB
PARALLEL_READS = 6
WINDOW_MARGIN = 128 * 1024
"""Metadata differs by a few bytes between quants, so the table is searched for around its expected position."""

_REPO = re.compile(r"^[A-Za-z0-9][\w.-]{0,95}/[A-Za-z0-9][\w.-]{0,95}$")
_PART = re.compile(r"-(\d{5})-of-(\d{5})$")
_QUANT = re.compile(
    r"(?:^|[-_.])((?:UD-)?(?:I?Q\d+(?:_[A-Z0-9]+)*|BF16|F16|F32|TQ\d+_\d+|NVFP4|MXFP\d+))$", re.IGNORECASE
)
_HELPER = re.compile(r"^(mmproj|dflash|dspark|mtp|draft|eagle|imatrix)\b|imatrix|[-_.]mmproj\b", re.IGNORECASE)
_NAMED_SIZE = re.compile(r"(?:^|[-_])(\d+(?:\.\d+)?)B(?=[-_.]|$)", re.IGNORECASE)
_HELPER_SHARE = 0.7
_STATUS_REASONS = {401: "auth", 403: "auth", 404: "not_found", 429: "rate_limited"}


def group_quants(files: list[tuple[str, int]]) -> tuple[QuantFile, ...]:
    """Joins split files and names each quant. Vision projectors and draft models are left out."""
    groups: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for path, size in files:
        name = path.rsplit("/", 1)[-1]
        if name.endswith(".gguf") and not _HELPER.search(name):
            groups[_PART.sub("", path.removesuffix(".gguf"))].append((path, size))

    labels = {stem: _label(stem) for stem in groups}
    repeated = {label for label in labels.values() if list(labels.values()).count(label) > 1}
    quants = [
        QuantFile(stem.rsplit("/", 1)[-1] if labels[stem] in repeated else labels[stem], tuple(sorted(parts)))
        for stem, parts in groups.items()
    ]
    return tuple(sorted(quants, key=lambda q: q.total_bytes))


def parameter_count(repo: str, total: str | int | None) -> float | None:
    """Parameters reported by the Hub, unless the name says it measured a small helper file instead."""
    counted = float(total) if total else None
    named = _NAMED_SIZE.search(repo.rsplit("/", 1)[-1])
    if named and (counted is None or counted < float(named.group(1)) * 1e9 * _HELPER_SHARE):
        return float(named.group(1)) * 1e9
    return counted


def _label(stem: str) -> str:
    name = stem.rsplit("/", 1)[-1]
    match = _QUANT.search(name)
    return match.group(1) if match else name


class HuggingFaceCatalog:
    def __init__(
        self, token: Callable[[], str | None] = lambda: None, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._token = token
        self._transport = transport

    async def search(self, query: str, limit: int) -> list[ModelSummary]:
        fields = ("gguf", "downloads", "likes", "lastModified", "gated")
        params = [("search", query), ("filter", "gguf"), ("sort", "trendingScore"), ("limit", str(limit))]
        async with self._client() as client:
            found = await self._json(client, "/api/models", params + [("expand[]", f) for f in fields])
        return [_summary(model) for model in found if isinstance(model, dict) and model.get("id")]

    async def quants(self, repo: str) -> RepoListing:
        if not _REPO.match(repo) or ".." in repo:
            raise CatalogError("invalid", f"not a repository name: {repo[:120]!r}")
        async with self._client() as client:
            data = await self._json(client, f"/api/models/{repo}", [("blobs", "true")])
        files = [(s["rfilename"], s.get("size") or 0) for s in data.get("siblings", [])]
        return RepoListing(
            repo=repo,
            revision=data.get("sha") or "main",
            gated=bool(data.get("gated")),
            license=(data.get("cardData") or {}).get("license"),
            quants=group_quants(files),
        )

    async def headers(self, listing: RepoListing, quants: tuple[QuantFile, ...]) -> dict[str, GgufHeader]:
        limit = asyncio.Semaphore(PARALLEL_READS)
        found: dict[str, GgufHeader] = {}
        reference: GgufHeader | None = None

        async with self._client() as client:

            async def read(quant: QuantFile) -> None:
                try:
                    found[quant.label] = await self._quant_header(client, limit, listing, quant, reference)
                except (InvalidHeaderError, IncompleteHeaderError) as e:
                    logger.info(f"Unreadable GGUF header in {listing.repo} ({quant.label}): {e}")
                except CatalogError as e:
                    if e.reason in ("auth", "rate_limited"):
                        raise
                    logger.info(f"Could not read {listing.repo} ({quant.label}): {e}")

            remaining = list(quants)
            while remaining and reference is None:  # one full header first: the others lean on it
                quant = remaining.pop(0)
                await read(quant)
                reference = found.get(quant.label)
            results = await asyncio.gather(*(read(q) for q in remaining), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
        return found

    async def _quant_header(
        self,
        client: httpx.AsyncClient,
        limit: asyncio.Semaphore,
        listing: RepoListing,
        quant: QuantFile,
        reference: GgufHeader | None,
    ) -> GgufHeader:
        metadata, tensors, main = {}, [], None
        for index, (path, size) in enumerate(quant.parts):
            url = f"/{listing.repo}/resolve/{quote(listing.revision, safe='')}/{quote(path)}"
            async with limit:
                header = await self._file_header(client, url, size, reference if index == 0 else None)
            main = main or header
            metadata = {**header.metadata, **metadata}
            tensors.extend(header.tensors)
        if main is None:
            raise InvalidHeaderError("no files")
        return GgufHeader(metadata, tuple(tensors), main.metadata_end, main.table_end, main.first_tensor)

    async def _file_header(
        self, client: httpx.AsyncClient, url: str, size: int, reference: GgufHeader | None
    ) -> GgufHeader:
        if reference is not None:
            header = await self._from_reference(client, url, size, reference)
            if header is not None:
                return header
        amount = FIRST_READ
        while True:
            data = await self._read(client, url, 0, min(amount, size))
            try:
                return await asyncio.to_thread(parse_header, data, size)  # walks the whole tokenizer
            except IncompleteHeaderError:
                if amount >= min(MAX_HEADER, size):
                    raise
                amount *= 2

    async def _from_reference(
        self, client: httpx.AsyncClient, url: str, size: int, reference: GgufHeader
    ) -> GgufHeader | None:
        """Reads only the tensor table, or returns None when the file does not look like the reference."""
        if not reference.tensors or reference.metadata_end <= WINDOW_MARGIN:
            return None
        start = reference.metadata_end - WINDOW_MARGIN
        length = (reference.table_end - reference.metadata_end) + 2 * WINDOW_MARGIN
        try:
            count = read_tensor_count(await self._read(client, url, 0, 32))
            window = await self._read(client, url, start, min(length, size - start))
            position = locate_tensor_table(window, reference.first_tensor)
            if position is None:
                return None
            tensors = parse_tensor_table(window, position, count, start, size, reference.alignment)
        except (InvalidHeaderError, IncompleteHeaderError):
            return None
        return GgufHeader(reference.metadata, tensors, start + position, reference.table_end, reference.first_tensor)

    async def _read(self, client: httpx.AsyncClient, url: str, start: int, length: int) -> bytes:
        """Reads a slice of a file, and never more than that even if the server ignores the range."""
        data = bytearray()
        try:
            async with client.stream("GET", url, headers={"Range": f"bytes={start}-{start + length - 1}"}) as response:
                _check(response)
                skip = 0 if response.status_code == 206 else start
                async for chunk in response.aiter_bytes():
                    data += chunk
                    if len(data) >= skip + length:
                        break
        except httpx.HTTPError as e:
            raise CatalogError("offline", type(e).__name__) from e
        return bytes(data[skip : skip + length])

    async def _json(self, client: httpx.AsyncClient, path: str, params: list[tuple[str, str]]):
        try:
            response = await client.get(path, params=params)
            _check(response)
            return response.json()
        except (httpx.HTTPError, ValueError) as e:
            raise CatalogError("offline", type(e).__name__) from e

    def _client(self) -> httpx.AsyncClient:
        token = self._token()
        # httpx drops the Authorization header when a download redirects to another host.
        return httpx.AsyncClient(
            base_url=BASE_URL,
            headers={"Authorization": f"Bearer {token}"} if token else {},
            timeout=TIMEOUT,
            follow_redirects=True,
            transport=self._transport,
        )


def _check(response: httpx.Response) -> None:
    if response.status_code >= 400:
        reason = _STATUS_REASONS.get(response.status_code, "offline")
        raise CatalogError(reason, f"HTTP {response.status_code}")


def _summary(model: dict) -> ModelSummary:
    gguf = model.get("gguf") or {}
    return ModelSummary(
        repo=model["id"],
        downloads=model.get("downloads") or 0,
        likes=model.get("likes") or 0,
        gated=bool(model.get("gated")),
        updated=model.get("lastModified"),
        parameters=parameter_count(model["id"], gguf.get("total")),
        architecture=gguf.get("architecture"),
        max_context=int(gguf["context_length"]) if gguf.get("context_length") else None,
    )
