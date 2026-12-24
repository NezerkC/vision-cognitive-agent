"""Estimates whether a GGUF model fits a PC and how fast it would generate text.

Memory is computed from the size of each tensor plus the KV cache for the chosen context. Speed follows from the
fact that producing one token means reading every active weight once: time = bytes read / memory bandwidth, plus a
fixed cost per layer. The constants were fitted to llama.cpp runs on one PC; see docs/model_finder.md.
"""

import re
from dataclasses import dataclass
from typing import Any, Literal

from core.domain.gguf_header import GgufHeader

GIB = 1024**3
KvCache = Literal["f16", "q8_0", "q4_0"]
KV_BYTES_PER_VALUE: dict[KvCache, float] = {"f16": 2, "q8_0": 34 / 32, "q4_0": 18 / 32}
"""llama.cpp uses f16 by default; the others store blocks of 32 values plus their scale."""
SLIDING_WINDOW_MARGIN = 512
"""Windowed layers keep the window plus one batch."""

VRAM_RESERVE_GB = 1.2
"""Left for the desktop and other programs."""
RAM_RESERVE_GB = 6.0
GPU_BUFFERS_GB = 0.6
"""llama.cpp compute buffers and CUDA context."""

GPU_EFFICIENCY = 0.88
CPU_EFFICIENCY = 0.38
DENSE_LAYER_SECONDS = 45e-6
MOE_LAYER_SECONDS = 80e-6
SPEED_MARGIN = {"high": 0.15, "medium": 0.25, "low": 0.45}
"""Relative error shown around the estimate."""

CONTEXT_STEPS = (4096, 8192, 16384, 32768, 65536, 131072, 262144, 524288, 1048576)

# Read one row per token and kept in system memory by llama.cpp.
_LOOKUP_TABLES = ("token_embd.weight", "per_layer_token_embd.weight")
_LAYER = re.compile(r"^blk\.(\d+)\.")
_EXPERTS = re.compile(r"_exps\b")

Placement = Literal["gpu", "mixed", "cpu", "none"]
Fidelity = Literal["identical", "very_high", "high", "medium", "low"]
KvRisk = Literal["none", "low", "medium", "high", "unknown"]
_FIDELITY: dict[Fidelity, float] = {"identical": 7.5, "very_high": 5.3, "high": 4.2, "medium": 3.0}
"""Fewest bits per weight of each level. See docs/model_finder.md for the sources."""

LowBitTuning = Literal["qat", "optimized"]
"""``qat``: trained to run at 4 bits. ``optimized``: weights re-tuned after compression, such as GSQ-RCO."""
_OPTIMIZED_HIGH, _OPTIMIZED_MEDIUM = 2.9, 2.4

Confidence = Literal["high", "medium", "low"]
"""High for dense models in VRAM, medium for MoE, whose layers vary more, low when the CPU takes part."""


@dataclass(frozen=True)
class HardwareProfile:
    """What the PC has. ``None`` means the value could not be read."""

    gpu_name: str | None = None
    vram_total_gb: float | None = None
    vram_free_gb: float | None = None
    vram_bandwidth_gbs: float | None = None
    ram_total_gb: float | None = None
    ram_free_gb: float | None = None
    ram_bandwidth_gbs: float | None = None

    @property
    def usable_vram_gb(self) -> float:
        return max(0.0, (self.vram_total_gb or 0.0) - VRAM_RESERVE_GB)

    @property
    def usable_ram_gb(self) -> float:
        return max(0.0, (self.ram_total_gb or 0.0) - RAM_RESERVE_GB)


@dataclass(frozen=True)
class KvLayer:
    values_per_token: int
    window: int | None

    def values(self, context: int) -> int:
        cells = context if self.window is None else min(context, self.window + SLIDING_WINDOW_MARGIN)
        return self.values_per_token * cells


@dataclass(frozen=True)
class ModelShape:
    architecture: str
    lookup_bytes: int
    """Input tables, in system memory."""
    dense_bytes: int
    """Weights read in full for every token, output head included."""
    expert_bytes: int
    active_dense_bytes: float
    active_expert_bytes: float
    layer_passes: int
    max_context: int | None
    kv_layers: tuple[KvLayer, ...]
    expert_count: int
    bits_per_weight: float | None
    """Average precision of the model, without the input tables."""

    @property
    def is_moe(self) -> bool:
        return self.expert_bytes > 0

    def kv_bytes(self, context: int, kv_cache: KvCache = "f16") -> float:
        return sum(layer.values(context) for layer in self.kv_layers) * KV_BYTES_PER_VALUE[kv_cache]


@dataclass(frozen=True)
class FitEstimate:
    placement: Placement
    vram_gb: float
    ram_gb: float
    gpu_share: float
    """Part of the model's weights that sits in VRAM, 0 to 1. The input tables do not count."""
    tokens_per_second: float | None
    tokens_per_second_low: float | None
    tokens_per_second_high: float | None
    confidence: Confidence


def shape_from_header(header: GgufHeader) -> ModelShape:
    arch = str(header.metadata.get("general.architecture", ""))

    def meta(key: str, default: Any = None) -> Any:
        return header.metadata.get(f"{arch}.{key}", default)

    layers = _as_int(meta("block_count"))
    prediction_layers = _as_int(meta("nextn_predict_layers"))
    generating = max(0, layers - prediction_layers)  # the rest only serve speculative decoding
    passes = [_passes(i, meta) if i < generating else 0 for i in range(layers)]
    experts, used = _as_int(meta("expert_count")), _as_int(meta("expert_used_count"))
    expert_share = used / experts if experts and used else 1.0

    lookup = dense = expert = weights = 0
    active_dense = active_expert = 0.0
    has_output = False
    for name, size, count in header.tensors:
        if name in _LOOKUP_TABLES:
            lookup += size
            continue
        weights += count
        has_output = has_output or name == "output.weight"
        layer = _LAYER.match(name)
        index = int(layer.group(1)) if layer else None
        times = 1 if index is None else (passes[index] if index < layers else 0)
        if _EXPERTS.search(name):
            expert += size
            active_expert += size * expert_share * times
        else:
            dense += size
            active_dense += size * times
    bits_per_weight = (dense + expert) * 8 / weights if weights else None
    if not has_output:  # tied weights: the embedding is loaded again on the GPU as the output head
        tied = next((tensor.size for tensor in header.tensors if tensor.name == "token_embd.weight"), 0)
        dense += tied
        active_dense += tied

    return ModelShape(
        architecture=arch,
        lookup_bytes=lookup,
        dense_bytes=dense,
        expert_bytes=expert,
        active_dense_bytes=active_dense,
        active_expert_bytes=active_expert,
        layer_passes=sum(passes),
        max_context=_as_int(meta("context_length")) or None,
        kv_layers=tuple(layer for i in range(generating) for layer in [_kv_layer(i, meta)] * passes[i]),
        expert_count=experts,
        bits_per_weight=bits_per_weight,
    )


def estimate(shape: ModelShape, hardware: HardwareProfile, context: int, kv_cache: KvCache = "f16") -> FitEstimate:
    weights = shape.dense_bytes + shape.expert_bytes
    kv = shape.kv_bytes(context, kv_cache)
    vram = hardware.usable_vram_gb * GIB
    needed = weights + kv + GPU_BUFFERS_GB * GIB

    if needed <= vram:
        moved_dense, moved_experts, moved_kv = 0.0, 0.0, 0.0
        placement: Placement = "gpu"
    else:
        # llama.cpp moves experts to the CPU first: they are the least read bytes of the model.
        room = vram - GPU_BUFFERS_GB * GIB
        moved_experts = min(shape.expert_bytes, needed - vram) if room > 0 else shape.expert_bytes
        rest = shape.dense_bytes + kv
        kept = max(0.0, min(rest, room - (shape.expert_bytes - moved_experts)))
        off_gpu = 1 - kept / rest if rest else 0.0
        moved_dense, moved_kv = shape.dense_bytes * off_gpu, kv * off_gpu
        placement = "mixed" if kept > 0 else "cpu"

    ram_gb = (shape.lookup_bytes + moved_dense + moved_experts + moved_kv) / GIB
    share = 1 - (moved_dense + moved_experts) / weights if weights else 0.0
    vram_gb = 0.0 if placement == "cpu" else (needed - moved_dense - moved_experts - moved_kv) / GIB
    if ram_gb > hardware.usable_ram_gb:
        return FitEstimate("none", vram_gb, ram_gb, share, None, None, None, "low")

    confidence: Confidence = "low" if placement != "gpu" else "medium" if shape.is_moe else "high"
    speed = _tokens_per_second(shape, hardware, moved_dense, moved_experts)
    margin = SPEED_MARGIN[confidence]
    low, high = (None, None) if speed is None else (speed * (1 - margin), speed * (1 + margin))
    return FitEstimate(placement, vram_gb, ram_gb, share, speed, low, high, confidence)


def largest_context(shape: ModelShape, hardware: HardwareProfile, kv_cache: KvCache = "f16") -> int | None:
    """Largest usual context with the whole model still in VRAM, or None when not even the smallest fits."""
    limit = shape.max_context or CONTEXT_STEPS[-1]
    fitting = [c for c in CONTEXT_STEPS if c <= limit and estimate(shape, hardware, c, kv_cache).placement == "gpu"]
    return max(fitting, default=None)


def fidelity(bits_per_weight: float | None, tuning: LowBitTuning | None = None) -> Fidelity | None:
    """How close a quant stays to the original model. A guide from published tests, not a measurement of the file.

    Tuned versions lose less than ordinary ones with the same bits.
    """
    if bits_per_weight is None:
        return None
    level: Fidelity = next((level for level, bits in _FIDELITY.items() if bits_per_weight >= bits), "low")
    if tuning == "qat" and level == "high":
        return "very_high"
    if tuning == "optimized" and level in ("medium", "low"):
        if bits_per_weight >= _OPTIMIZED_HIGH:
            return "high"
        return "medium" if bits_per_weight >= _OPTIMIZED_MEDIUM else "low"
    return level


def kv_cache_risk(architecture: str, kv_cache: KvCache) -> KvRisk:
    """How much a compressed KV cache changes the answers, for the families where someone measured it."""
    if kv_cache == "f16":
        return "none"
    if architecture.startswith("gemma4"):
        return "high"
    if architecture.startswith("qwen35"):
        return "low" if kv_cache == "q8_0" else "medium"
    return "unknown"


def max_bits_per_weight(parameters: float, hardware: HardwareProfile) -> float | None:
    """Most compressed a model must be to fit in VRAM: a first filter before reading any header."""
    room_gb = hardware.usable_vram_gb - GPU_BUFFERS_GB
    if parameters <= 0 or room_gb <= 0:
        return None
    return room_gb * GIB * 8 / parameters


def _tokens_per_second(
    shape: ModelShape, hardware: HardwareProfile, moved_dense: float, moved_experts: float
) -> float | None:
    cpu_bytes = _portion(moved_dense, shape.dense_bytes) * shape.active_dense_bytes
    cpu_bytes += _portion(moved_experts, shape.expert_bytes) * shape.active_expert_bytes
    gpu_bytes = shape.active_dense_bytes + shape.active_expert_bytes - cpu_bytes

    seconds = shape.layer_passes * (MOE_LAYER_SECONDS if shape.is_moe else DENSE_LAYER_SECONDS)
    for size, bandwidth, efficiency in (
        (gpu_bytes, hardware.vram_bandwidth_gbs, GPU_EFFICIENCY),
        (cpu_bytes, hardware.ram_bandwidth_gbs, CPU_EFFICIENCY),
    ):
        if size < 1:
            continue
        if not bandwidth:
            return None
        seconds += size / (bandwidth * 1e9 * efficiency)
    return 1 / seconds if seconds > 0 else None


def _portion(part: float, whole: float) -> float:
    return part / whole if whole else 0.0


def _as_int(value: Any) -> int:
    return value if isinstance(value, int) and value > 0 else 0


def _per_layer(value: Any, index: int) -> Any:
    if isinstance(value, list):
        return value[index] if index < len(value) else None
    return value


def _passes(index: int, meta) -> int:
    """How many times a token goes through a layer; more than one in looped models."""
    count = _as_int(meta("loop.count"))
    return count if count and _as_int(meta("loop.start")) <= index < _as_int(meta("loop.end")) else 1


def _kv_layer(index: int, meta) -> KvLayer:
    interval = _as_int(meta("full_attention_interval"))
    recurrent = _per_layer(meta("attention.recurrent_layers"), index) is True
    if recurrent or (interval and (index + 1) % interval != 0):  # hybrid models: these layers have a fixed state
        return KvLayer(0, None)
    heads = _as_int(_per_layer(meta("attention.head_count"), index))
    kv_heads = _per_layer(meta("attention.head_count_kv", heads), index)
    window = _as_int(meta("attention.sliding_window")) or None
    pattern = meta("attention.sliding_window_pattern")
    if isinstance(pattern, list):
        windowed = _per_layer(pattern, index) is True
    else:  # an integer n means that every n-th layer sees the whole context
        windowed = _as_int(pattern) > 1 and (index + 1) % pattern != 0
    windowed = windowed and window is not None

    default_length = _as_int(meta("embedding_length")) // heads if heads else 0
    length = 0
    for part in ("key_length", "value_length"):
        general = _as_int(meta(f"attention.{part}")) or default_length
        length += (_as_int(meta(f"attention.{part}_swa")) or general) if windowed else general
    return KvLayer(_as_int(kv_heads) * length, window if windowed else None)
