"""Builds tiny GGUF headers for tests: real layout, no tensor data."""

import struct

STRING, ARRAY, UINT32, BOOL = 8, 9, 4, 7


def _string(text: str) -> bytes:
    raw = text.encode()
    return struct.pack("<Q", len(raw)) + raw


def _value(value) -> bytes:
    if isinstance(value, bool):
        return struct.pack("<I?", BOOL, value)
    if isinstance(value, int):
        return struct.pack("<II", UINT32, value)
    if isinstance(value, str):
        return struct.pack("<I", STRING) + _string(value)
    if isinstance(value[0], str):
        return struct.pack("<IIQ", ARRAY, STRING, len(value)) + b"".join(_string(v) for v in value)
    kind, code = (BOOL, "?") if isinstance(value[0], bool) else (UINT32, "I")
    return struct.pack("<IIQ", ARRAY, kind, len(value)) + struct.pack(f"<{len(value)}{code}", *value)


def build_gguf(metadata: dict, tensors: list[tuple[str, int]], alignment: int = 32) -> tuple[bytes, int]:
    """Header bytes (padded to the data section) and the size the whole file would have."""
    out = b"GGUF" + struct.pack("<IQQ", 3, len(tensors), len(metadata))
    out += b"".join(_string(key) + _value(value) for key, value in metadata.items())
    offset = 0
    for name, size in tensors:
        assert size % alignment == 0
        out += _string(name) + struct.pack("<IQIQ", 1, size // 2, 1, offset)  # F16: two bytes per weight
        offset += size
    out += b"\0" * (-len(out) % alignment)
    return out, len(out) + offset
