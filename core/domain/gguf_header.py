"""Reads the header of a GGUF file: model metadata and the size of every tensor.

The header is a few megabytes at the start of a file of many gigabytes, so it is enough to know how a model will
use memory without downloading it. Input comes from the internet: malformed data raises ``InvalidHeaderError`` and a
header cut short raises ``IncompleteHeaderError``, so the caller can fetch more bytes.
"""

import math
import struct
from dataclasses import dataclass
from typing import Any, NamedTuple

MAGIC = b"GGUF"
DEFAULT_ALIGNMENT = 32
MAX_KEPT_ARRAY = 1024
"""Longer arrays are tokenizer data, which nothing here needs."""

_MAX_DIMENSIONS = 8
_STRING, _ARRAY = 8, 9
_SCALARS = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}


class Tensor(NamedTuple):
    name: str
    size: int
    """Bytes in the file."""
    weights: int
    """Number of values, before any compression."""


Tensors = tuple[Tensor, ...]


class InvalidHeaderError(ValueError):
    """The data is not a GGUF header this reader understands."""


class IncompleteHeaderError(ValueError):
    """The header continues beyond the data given."""


@dataclass(frozen=True)
class GgufHeader:
    metadata: dict[str, Any]
    tensors: Tensors
    metadata_end: int = 0
    """Position where the metadata ends and the tensor table starts."""
    table_end: int = 0
    first_tensor: str = ""
    """Name of the first entry of the table, which may differ from the first by position."""

    @property
    def alignment(self) -> int:
        return self.metadata.get("general.alignment", DEFAULT_ALIGNMENT)


class _Reader:
    def __init__(self, data: bytes, position: int = 0) -> None:
        self.data = data
        self.position = position

    def skip(self, count: int) -> int:
        start = self.position
        if start + count > len(self.data):
            raise IncompleteHeaderError(f"header needs at least {start + count} bytes")
        self.position = start + count
        return start

    def unpack(self, code: str) -> Any:
        fmt = "<" + code
        return struct.unpack_from(fmt, self.data, self.skip(struct.calcsize(fmt)))[0]

    def string(self) -> str:
        length = self.unpack("Q")
        start = self.skip(length)
        return self.data[start : start + length].decode("utf-8", "replace")

    def value(self, kind: int) -> Any:
        if kind == _STRING:
            return self.string()
        if kind == _ARRAY:
            return self._array()
        if kind not in _SCALARS:
            raise InvalidHeaderError(f"unknown value type {kind}")
        return self.unpack(_SCALARS[kind])

    def _array(self) -> list | None:
        """The items, or None for strings and long arrays, which are skipped."""
        kind, count = self.unpack("I"), self.unpack("Q")
        if kind == _STRING:
            for _ in range(count):
                self.skip(self.unpack("Q"))
            return None
        if kind not in _SCALARS:
            raise InvalidHeaderError(f"unsupported array of type {kind}")
        if count > MAX_KEPT_ARRAY:
            self.skip(count * struct.calcsize("<" + _SCALARS[kind]))
            return None
        return [self.unpack(_SCALARS[kind]) for _ in range(count)]


def read_tensor_count(data: bytes) -> int:
    reader = _Reader(data)
    start = reader.skip(len(MAGIC))
    if data[start : start + len(MAGIC)] != MAGIC:
        raise InvalidHeaderError("not a GGUF file")
    if reader.unpack("I") < 2:
        raise InvalidHeaderError("unsupported GGUF version")
    return reader.unpack("Q")


def parse_header(data: bytes, file_size: int) -> GgufHeader:
    tensor_count = read_tensor_count(data)
    reader = _Reader(data, 16)
    metadata = {}
    for _ in range(reader.unpack("Q")):
        key = reader.string()
        value = reader.value(reader.unpack("I"))
        if value is not None:
            metadata[key] = value
    metadata_end = reader.position
    alignment = metadata.get("general.alignment", DEFAULT_ALIGNMENT)
    first_tensor = reader.string() if tensor_count else ""
    reader.position = metadata_end
    tensors, table_end = _read_table(reader, tensor_count, 0, file_size, alignment)
    return GgufHeader(metadata, tensors, metadata_end, table_end, first_tensor)


def locate_tensor_table(window: bytes, first_tensor: str) -> int | None:
    """Where the tensor table starts inside a slice of a header, given the name of its first tensor."""
    raw = first_tensor.encode()
    position = window.find(struct.pack("<Q", len(raw)) + raw)
    return None if position < 0 else position


def parse_tensor_table(
    window: bytes, position: int, tensor_count: int, window_start: int, file_size: int, alignment: int
) -> Tensors:
    """Reads the tensor table from a slice that starts at ``window_start`` of the file."""
    return _read_table(_Reader(window, position), tensor_count, window_start, file_size, alignment)[0]


def _read_table(reader: _Reader, count: int, window_start: int, file_size: int, alignment: int) -> tuple[Tensors, int]:
    if not isinstance(alignment, int) or alignment <= 0:
        raise InvalidHeaderError(f"invalid alignment {alignment!r}")
    entries = []
    for _ in range(count):
        name = reader.string()
        dimensions = reader.unpack("I")
        if dimensions > _MAX_DIMENSIONS:
            raise InvalidHeaderError(f"tensor {name[:80]!r} has {dimensions} dimensions")
        weights = math.prod(reader.unpack("Q") for _ in range(dimensions))
        reader.skip(4)  # type: the offsets already give the size, for any quantization
        entries.append((reader.unpack("Q"), name, weights))

    table_end = window_start + reader.position
    data_size = file_size - -(-table_end // alignment) * alignment
    entries.sort()
    ends = [entry[0] for entry in entries[1:]] + [data_size]
    tensors = tuple(
        Tensor(name, end - offset, weights) for (offset, name, weights), end in zip(entries, ends, strict=True)
    )
    if any(tensor.size < 0 for tensor in tensors):
        raise InvalidHeaderError("tensor offsets fall outside the file")
    return tensors, table_end
