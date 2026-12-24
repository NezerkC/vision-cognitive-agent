import struct

import pytest

from core.domain.gguf_header import (
    IncompleteHeaderError,
    InvalidHeaderError,
    locate_tensor_table,
    parse_header,
    parse_tensor_table,
)
from tests.unit.gguf_builder import build_gguf

META = {
    "general.architecture": "llama",
    "llama.block_count": 2,
    "llama.attention.head_count_kv": [8, 0],
    "llama.attention.sliding_window_pattern": [True, False],
    "tokenizer.ggml.tokens": ["a", "bb", "ccc"],
}
TENSORS = [("token_embd.weight", 64), ("blk.0.ffn_down.weight", 128), ("blk.1.ffn_down.weight", 256)]


def test_reads_metadata_and_tensor_sizes_from_offsets():
    data, size = build_gguf(META, TENSORS)

    header = parse_header(data, size)

    assert header.metadata["llama.block_count"] == 2
    assert header.metadata["llama.attention.head_count_kv"] == [8, 0]
    assert header.metadata["llama.attention.sliding_window_pattern"] == [True, False]
    assert {t.name: t.size for t in header.tensors} == dict(TENSORS)
    assert {t.name: t.weights for t in header.tensors} == {name: size // 2 for name, size in TENSORS}


def test_tokenizer_strings_are_skipped_not_kept():
    data, size = build_gguf(META, TENSORS)

    assert "tokenizer.ggml.tokens" not in parse_header(data, size).metadata


def test_truncated_header_asks_for_more_data():
    data, size = build_gguf(META, TENSORS)

    for cut in (3, 10, 60, len(data) // 2, len(data) - 40):
        with pytest.raises(IncompleteHeaderError):
            parse_header(data[:cut], size)


def test_other_files_are_rejected():
    with pytest.raises(InvalidHeaderError):
        parse_header(b"PK\x03\x04" + b"\0" * 64, 1000)


def test_impossible_counts_are_rejected_without_hanging():
    with pytest.raises((InvalidHeaderError, IncompleteHeaderError)):
        parse_header(b"GGUF" + struct.pack("<IQQ", 3, 2**60, 2**60) + b"\0" * 64, 1000)


def test_tensor_offsets_beyond_the_file_are_rejected():
    data, _ = build_gguf(META, TENSORS)

    with pytest.raises(InvalidHeaderError):
        parse_header(data, len(data) + 10)


def test_tensor_table_can_be_read_from_a_window_of_another_quant():
    """Quants of one model share the tokenizer, so only the tensor table has to be fetched again."""
    data, size = build_gguf({**META, "general.name": "other quant"}, [(n, s * 2) for n, s in TENSORS])
    window_start = 100
    window = data[window_start:]

    position = locate_tensor_table(window, "token_embd.weight")
    tensors = parse_tensor_table(window, position, len(TENSORS), window_start, size, 32)

    assert {t.name: t.size for t in tensors} == {n: s * 2 for n, s in TENSORS}


def test_locating_a_missing_table_returns_none():
    assert locate_tensor_table(b"\0" * 200, "token_embd.weight") is None
