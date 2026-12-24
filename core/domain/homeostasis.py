"""Interoception and homeostasis: pure domain, no I/O.

``BodySignals`` is what the system feels (resources + recent LLM performance). ``regulate`` compares
it with ``Setpoints`` and decides how the cognitive layer may behave (local models, context size,
retries). The derived ``AffectiveState`` replaces the decorative emotion: it is a readout of real
pressure, not a mood that someone typed into a JSON file.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, fields
from enum import StrEnum


@dataclass(frozen=True)
class ResourceReading:
    """Memory headroom in GB; ``None`` means the sensor is unavailable."""

    free_commit_gb: float | None = None
    free_ram_gb: float | None = None
    free_vram_gb: float | None = None


@dataclass(frozen=True)
class PerformanceReading:
    """LLM call statistics over the telemetry window."""

    latency_p50_s: float | None = None
    latency_p95_s: float | None = None
    error_rate: float = 0.0
    tokens_in_window: int = 0
    calls_in_window: int = 0
    consecutive_local_failures: int = 0


@dataclass(frozen=True)
class BodySignals(ResourceReading, PerformanceReading):
    """One interoceptive snapshot: resource headroom plus recent LLM performance."""

    @classmethod
    def from_readings(cls, resources: ResourceReading, performance: PerformanceReading) -> BodySignals:
        return cls(**asdict(resources), **asdict(performance))

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Setpoints:
    """Thresholds where each signal starts to count as strain, stress or exhaustion."""

    commit_strained_gb: float = 8.0
    commit_stressed_gb: float = 4.0
    commit_exhausted_gb: float = 1.5
    ram_strained_gb: float = 4.0
    ram_stressed_gb: float = 2.0
    ram_exhausted_gb: float = 0.75
    latency_p95_strained_s: float = 30.0
    latency_p95_stressed_s: float = 90.0
    error_rate_strained: float = 0.2
    error_rate_stressed: float = 0.5
    min_calls_for_rates: int = 3
    local_failure_limit: int = 3
    commit_headroom_gb: float = 1.0
    normal_context_tokens: int = 8192

    @classmethod
    def from_mapping(cls, data: dict | None) -> Setpoints:
        """Build from config, ignoring unknown keys and values that do not parse."""
        values = {}
        for f in fields(cls):
            if data and f.name in data:
                try:
                    values[f.name] = type(getattr(cls(), f.name))(data[f.name])
                except (TypeError, ValueError):
                    pass
        return cls(**values)


class AffectiveState(StrEnum):
    CALM = "calm"
    STRAINED = "strained"
    STRESSED = "stressed"
    EXHAUSTED = "exhausted"


_LEVELS = list(AffectiveState)
# level -> (context divisor, max_retries)
_POLICY = {0: (1, 2), 1: (2, 1), 2: (4, 1), 3: (4, 0)}


@dataclass(frozen=True)
class Regulation:
    allow_local: bool
    max_local_model_gb: float  # math.inf when no sensor can bound it
    context_tokens: int
    max_retries: int
    state: AffectiveState
    intensity: float
    reasons: tuple[str, ...] = ()

    def emotion(self) -> dict:
        """Legacy ``{estado, intensidad}`` shape kept for existing clients."""
        return {"estado": self.state.value, "intensidad": self.intensity}

    def to_dict(self) -> dict:
        data = asdict(self)
        data["state"] = self.state.value
        data["reasons"] = list(self.reasons)
        data["max_local_model_gb"] = None if math.isinf(self.max_local_model_gb) else self.max_local_model_gb
        return data


def _low_level(value: float | None, strained: float, stressed: float, exhausted: float) -> int:
    if value is None:
        return 0
    return 3 if value < exhausted else 2 if value < stressed else 1 if value < strained else 0


def _high_level(value: float | None, strained: float, stressed: float) -> int:
    if value is None:
        return 0
    return 2 if value >= stressed else 1 if value >= strained else 0


def regulate(signals: BodySignals, setpoints: Setpoints) -> Regulation:
    """Map one snapshot to a regulation decision. Deterministic; the worst signal wins."""
    sp = setpoints
    error_rate = signals.error_rate if signals.calls_in_window >= sp.min_calls_for_rates else None
    local_breaker_open = signals.consecutive_local_failures >= sp.local_failure_limit
    pressures = {
        "free commit": (
            _low_level(signals.free_commit_gb, sp.commit_strained_gb, sp.commit_stressed_gb, sp.commit_exhausted_gb),
            f"{signals.free_commit_gb} GB",
        ),
        "free RAM": (
            _low_level(signals.free_ram_gb, sp.ram_strained_gb, sp.ram_stressed_gb, sp.ram_exhausted_gb),
            f"{signals.free_ram_gb} GB",
        ),
        "LLM latency p95": (
            _high_level(signals.latency_p95_s, sp.latency_p95_strained_s, sp.latency_p95_stressed_s),
            f"{signals.latency_p95_s} s",
        ),
        "LLM error rate": (_high_level(error_rate, sp.error_rate_strained, sp.error_rate_stressed), f"{error_rate}"),
        "consecutive local failures": (2 if local_breaker_open else 0, f"{signals.consecutive_local_failures}"),
    }
    level = max(lvl for lvl, _ in pressures.values())
    reasons = tuple(f"{name} {value} ({_LEVELS[lvl].value})" for name, (lvl, value) in pressures.items() if lvl)

    allow_local = level < 3 and not local_breaker_open
    divisor, max_retries = _POLICY[level]
    return Regulation(
        allow_local=allow_local,
        max_local_model_gb=_local_budget(signals, sp) if allow_local else 0.0,
        context_tokens=sp.normal_context_tokens // divisor,
        max_retries=max_retries,
        state=_LEVELS[level],
        intensity=round(level / 3, 2),
        reasons=reasons,
    )


def _local_budget(signals: BodySignals, sp: Setpoints) -> float:
    """Largest model (GB) that fits. On Windows every allocation, CUDA included, is charged to commit."""
    if signals.free_commit_gb is not None:
        available = signals.free_commit_gb
    elif signals.free_ram_gb is not None:
        available = signals.free_ram_gb + (signals.free_vram_gb or 0.0)
    else:
        return math.inf
    return max(available - sp.commit_headroom_gb, 0.0)


def local_skip_reason(regulation: Regulation, memory_gb: float | None) -> str | None:
    """Why a local model must be skipped, or ``None`` when it may run."""
    if not regulation.allow_local:
        detail = "; ".join(regulation.reasons) or "local disabled"
        return f"local models disabled while {regulation.state.value} ({detail})"
    if memory_gb is not None and memory_gb > regulation.max_local_model_gb:
        return f"needs {memory_gb} GB but budget is {regulation.max_local_model_gb:.1f} GB ({regulation.state.value})"
    return None
