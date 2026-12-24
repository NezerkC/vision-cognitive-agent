"""Ingestion gate: pure domain, no I/O.

Text is normalized before it is stored, exact copies of stored text are discarded, and near copies are only
marked: "the meeting is at 15" and "the meeting is at 16" are almost equal but are different facts.
"""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

DUPLICATE = "duplicate"  # reason of a discard
_SHINGLE = 5  # characters

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufeff]")
_SURROGATE = re.compile(r"[\ud800-\udfff]")
_TRAILING = re.compile(r"[^\S\n]+$", re.MULTILINE)
_BLANK_LINES = re.compile(r"\n{3,}")


@dataclass(frozen=True)
class IngestConfig:
    enabled: bool = True
    near_duplicate_threshold: float = 0.8  # Jaccard similarity from which a memory is marked

    @classmethod
    def from_mapping(cls, data: Mapping | None) -> IngestConfig:
        """Build from config; unknown keys and invalid values fall back to the defaults."""
        data = data if isinstance(data, Mapping) else {}
        enabled, threshold = data.get("enabled"), data.get("near_duplicate_threshold")
        valid = isinstance(threshold, (int, float)) and not isinstance(threshold, bool) and math.isfinite(threshold)
        return cls(
            enabled=enabled if isinstance(enabled, bool) else cls.enabled,
            near_duplicate_threshold=float(threshold) if valid and 0 < threshold <= 1 else cls.near_duplicate_threshold,
        )


@dataclass(frozen=True)
class Discard:
    content_id: str
    reason: str
    metadata: Mapping = field(default_factory=dict)  # of the discarded copy: the stored one keeps its own


def normalize_text(text: str) -> str:
    """Remove differences nobody can see. Case, inner spacing and indentation are kept: they matter in code."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL.sub("", _SURROGATE.sub("\ufffd", text))
    text = _TRAILING.sub("", unicodedata.normalize("NFC", text))
    return _BLANK_LINES.sub("\n\n", text).strip()


def content_id(text: str) -> str:
    """Identity of a text whatever its metadata, so it survives a move between tiers."""
    return f"txt-{hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()[:16]}"


def split_duplicates(chunks: Sequence[str], stored: Collection[str]) -> tuple[list[str], list[str]]:
    """Split chunks into (new, duplicates), counting repetitions inside the batch as duplicates."""
    seen, new, duplicates = set(stored), [], []
    for chunk in chunks:
        (duplicates if chunk in seen else new).append(chunk)
        seen.add(chunk)
    return new, duplicates


def _shingles(text: str) -> set[str]:
    text = " ".join(text.casefold().split())
    return {text[i : i + _SHINGLE] for i in range(max(len(text) - _SHINGLE + 1, 1))} if text else set()


def similarity(a: str, b: str) -> float:
    """Jaccard similarity of character shingles, 0..1, ignoring case and spacing."""
    first, second = _shingles(a), _shingles(b)
    union = len(first | second)
    return len(first & second) / union if union else 0.0


def closest(text: str, candidates: Iterable[str], threshold: float) -> tuple[str, float] | None:
    """The most similar candidate and its similarity, or ``None`` when none reaches ``threshold``."""
    best = max(((c, similarity(text, c)) for c in candidates), key=lambda pair: pair[1], default=None)
    return best if best is not None and best[1] >= threshold else None
