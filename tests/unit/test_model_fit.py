import pytest

from core.domain.gguf_header import GgufHeader, Tensor
from core.domain.model_fit import (
    GIB,
    HardwareProfile,
    estimate,
    fidelity,
    kv_cache_risk,
    largest_context,
    max_bits_per_weight,
    shape_from_header,
)

GPU_16 = HardwareProfile(
    gpu_name="RTX 5060 Ti", vram_total_gb=16, vram_free_gb=15, vram_bandwidth_gbs=448,
    ram_total_gb=32, ram_free_gb=16, ram_bandwidth_gbs=96,
)  # fmt: skip
NO_GPU = HardwareProfile(ram_total_gb=32, ram_free_gb=16, ram_bandwidth_gbs=96)


def make_shape(
    layer_gb=0.2, layers=40, expert_gb=0.0, embedding_gb=0.5, tables=(), meta=None, output=True, bits=4, arch="llama"
):
    metadata = {
        "general.architecture": arch,
        f"{arch}.block_count": layers,
        f"{arch}.context_length": 131072,
        f"{arch}.embedding_length": 4096,
        f"{arch}.attention.head_count": 32,
        f"{arch}.attention.head_count_kv": 8,
        **{f"{arch}.{k}": v for k, v in (meta or {}).items()},
    }
    tensors = [("token_embd.weight", int(embedding_gb * GIB)), *((n, int(gb * GIB)) for n, gb in tables)]
    if output:
        tensors.append(("output.weight", int(embedding_gb * GIB)))
    for i in range(layers):
        tensors.append((f"blk.{i}.attn_q.weight", int(layer_gb * GIB)))
        if expert_gb:
            tensors.append((f"blk.{i}.ffn_down_exps.weight", int(expert_gb * GIB)))
    return shape_from_header(GgufHeader(metadata, tuple(Tensor(n, size, int(size * 8 / bits)) for n, size in tensors)))


def test_input_embedding_stays_in_system_memory():
    fit = estimate(make_shape(), GPU_16, 8192)

    assert fit.placement == "gpu"
    # 40 layers of 0.2 GB + 0.5 GB output head + 1.25 GB of KV cache + buffers; the input table is not in VRAM.
    assert 9.7 < fit.vram_gb < 10.7
    assert fit.ram_gb == pytest.approx(0.5, abs=0.05)


def test_tied_embedding_is_counted_on_the_gpu_too():
    tied = estimate(make_shape(output=False), GPU_16, 8192)
    untied = estimate(make_shape(output=True), GPU_16, 8192)

    assert tied.vram_gb == pytest.approx(untied.vram_gb, abs=0.01)


def test_lookup_tables_do_not_use_vram_or_slow_generation():
    plain = estimate(make_shape(), GPU_16, 8192)
    table = estimate(make_shape(tables=[("per_layer_token_embd.weight", 10)]), GPU_16, 8192)

    assert table.vram_gb == pytest.approx(plain.vram_gb)
    assert table.tokens_per_second == pytest.approx(plain.tokens_per_second)
    assert table.ram_gb == pytest.approx(plain.ram_gb + 10, abs=0.01)


def test_context_grows_the_kv_cache_until_it_no_longer_fits():
    shape = make_shape(layer_gb=0.25)

    assert estimate(shape, GPU_16, 8192).placement == "gpu"
    assert estimate(shape, GPU_16, 131072).placement != "gpu"
    assert 8192 <= largest_context(shape, GPU_16) < 131072


def test_sliding_window_layers_do_not_grow_with_context():
    windowed = make_shape(meta={"attention.sliding_window": 1024, "attention.sliding_window_pattern": [True] * 40})

    growth = estimate(windowed, GPU_16, 32768).vram_gb - estimate(windowed, GPU_16, 4096).vram_gb

    assert growth == pytest.approx(0, abs=0.01)


def test_layers_without_kv_heads_use_no_cache():
    kv_everywhere = estimate(make_shape(), GPU_16, 32768).vram_gb
    kv_in_one = estimate(make_shape(meta={"attention.head_count_kv": [8] + [0] * 39}), GPU_16, 32768).vram_gb

    assert kv_everywhere - kv_in_one == pytest.approx(5 * 39 / 40, abs=0.01)


def test_hybrid_models_keep_a_cache_only_in_full_attention_layers():
    everywhere = estimate(make_shape(), GPU_16, 32768).vram_gb
    one_in_four = estimate(make_shape(meta={"full_attention_interval": 4}), GPU_16, 32768).vram_gb

    assert everywhere - one_in_four == pytest.approx(5 * 3 / 4, abs=0.01)


def test_moe_is_faster_than_a_dense_model_of_the_same_size():
    moe = make_shape(layer_gb=0.02, expert_gb=0.18, meta={"expert_count": 128, "expert_used_count": 8})

    assert moe.is_moe
    dense_speed = estimate(make_shape(), GPU_16, 8192).tokens_per_second
    assert estimate(moe, GPU_16, 8192).tokens_per_second > 2 * dense_speed


def test_looped_layers_cost_time_but_not_memory():
    plain = estimate(make_shape(), GPU_16, 8192)
    looped = estimate(make_shape(meta={"loop.start": 0, "loop.end": 40, "loop.count": 3}), GPU_16, 8192)

    assert looped.tokens_per_second < plain.tokens_per_second / 2.5
    assert looped.vram_gb - plain.vram_gb == pytest.approx(2.5, abs=0.01)  # only the KV cache repeats


def test_a_model_larger_than_vram_is_split_and_much_slower():
    fit = estimate(make_shape(layer_gb=0.6), GPU_16, 8192)  # 24 GB

    assert fit.placement == "mixed"
    assert fit.vram_gb <= 16
    assert fit.ram_gb > 8
    assert 0 < fit.gpu_share < 1
    assert fit.tokens_per_second < 10
    assert fit.confidence == "low"


def test_a_model_larger_than_all_memory_does_not_fit():
    fit = estimate(make_shape(layer_gb=1.5), GPU_16, 8192)  # 60 GB

    assert fit.placement == "none"
    assert fit.tokens_per_second is None


def test_without_gpu_it_runs_from_system_memory():
    fit = estimate(make_shape(layer_gb=0.1), NO_GPU, 8192)

    assert fit.placement == "cpu"
    assert fit.vram_gb == 0
    assert fit.tokens_per_second > 0


def test_unknown_bandwidth_reports_no_speed_instead_of_guessing():
    hardware = HardwareProfile(gpu_name="GPU", vram_total_gb=16, ram_total_gb=32)

    fit = estimate(make_shape(), hardware, 8192)

    assert fit.placement == "gpu"
    assert fit.tokens_per_second is None


def test_range_surrounds_the_estimate():
    fit = estimate(make_shape(), GPU_16, 8192)

    assert fit.tokens_per_second_low < fit.tokens_per_second < fit.tokens_per_second_high


def test_max_bits_per_weight_for_the_result_list():
    assert max_bits_per_weight(30e9, GPU_16) == pytest.approx(4, abs=0.4)
    assert max_bits_per_weight(30e9, NO_GPU) is None
    assert max_bits_per_weight(0, GPU_16) is None


@pytest.mark.parametrize("sizes", [{"layer_gb": 0.6}, {"layer_gb": 0.1, "expert_gb": 0.5, "meta": {"expert_count": 8}}])
def test_vram_is_filled_before_using_ram(sizes):
    fit = estimate(make_shape(**sizes), GPU_16, 8192)

    assert fit.placement == "mixed"
    assert fit.vram_gb == pytest.approx(GPU_16.usable_vram_gb, abs=0.01)


def test_a_compressed_kv_cache_uses_less_vram():
    shape = make_shape()
    full = estimate(shape, GPU_16, 32768).vram_gb
    eight = estimate(shape, GPU_16, 32768, "q8_0").vram_gb
    four = estimate(shape, GPU_16, 32768, "q4_0").vram_gb

    assert full - eight == pytest.approx(5 * (1 - 34 / 64), abs=0.01)  # 34 bytes instead of 64 per 32 values
    assert full - four == pytest.approx(5 * (1 - 18 / 64), abs=0.01)
    assert largest_context(shape, GPU_16, "q4_0") > largest_context(shape, GPU_16)


def test_bits_per_weight_ignore_the_lookup_tables():
    """Some files keep the embedding in 16 bits: it does not make the rest of the model more precise."""
    shape = shape_from_header(
        GgufHeader(
            {"general.architecture": "llama", "llama.block_count": 1},
            (
                Tensor("token_embd.weight", 2000, 1000),
                Tensor("blk.0.attn_q.weight", 375, 1000),
                Tensor("output.weight", 375, 1000),
            ),
        )
    )

    assert shape.bits_per_weight == pytest.approx(3.0)


@pytest.mark.parametrize(
    ("bits", "expected"),
    [
        (16, "identical"),
        (8.5, "identical"),
        (6.56, "very_high"),
        (4.89, "high"),
        (3.5, "medium"),
        (2.5, "low"),
        (None, None),
    ],
)
def test_fidelity_falls_with_the_bits(bits, expected):
    assert fidelity(bits) == expected


def test_models_trained_for_four_bits_lose_less():
    assert fidelity(4.5, "qat") == "very_high"
    assert fidelity(3.0, "qat") == fidelity(3.0)


@pytest.mark.parametrize(
    ("bits", "expected"), [(3.24, "high"), (3.0, "high"), (2.5, "medium"), (2.0, "low"), (4.5, "high")]
)
def test_versions_optimized_for_low_bits_lose_less(bits, expected):
    """Their authors measured 97-100% of the original's score at 3 bits and about 96-98% at 2.5."""
    assert fidelity(bits, "optimized") == expected


def test_kv_cache_risk_is_only_stated_where_it_was_measured():
    assert kv_cache_risk("gemma4", "q8_0") == "high"
    assert kv_cache_risk("qwen35moe", "q8_0") == "low"
    assert kv_cache_risk("qwen35moe", "q4_0") == "medium"
    assert kv_cache_risk("muse-glimmer", "q8_0") == "unknown"
    assert kv_cache_risk("gemma4", "f16") == "none"
