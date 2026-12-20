"""Ports for interoception: where homeostasis gets its body signals from."""

from typing import Protocol

from core.domain.homeostasis import PerformanceReading, ResourceReading


class ResourceSensorPort(Protocol):
    """Reads memory headroom. Implementations never raise; unknown values are ``None``."""

    def read(self) -> ResourceReading: ...


class PerformanceTelemetryPort(Protocol):
    """Records LLM call outcomes and summarizes them over a rolling window. Never raises."""

    def record(self, *, model: str, local: bool, latency_s: float, success: bool, tokens: int = 0) -> None: ...

    def snapshot(self) -> PerformanceReading: ...
