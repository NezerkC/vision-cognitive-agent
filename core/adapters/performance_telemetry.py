"""In-memory rolling-window LLM performance telemetry (thread-safe, bounded)."""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from core.domain.homeostasis import PerformanceReading


@dataclass(frozen=True)
class _Call:
    at: float
    local: bool
    latency_s: float
    success: bool
    tokens: int


def _nearest_rank(sorted_values: list[float], pct: float) -> float:
    return sorted_values[max(math.ceil(pct * len(sorted_values)) - 1, 0)]


class RollingPerformanceTelemetry:
    def __init__(self, window_s: float = 300.0, max_events: int = 500, clock: Callable[[], float] = time.monotonic):
        self._window_s = window_s
        self._clock = clock
        self._events: deque[_Call] = deque(maxlen=max_events)
        self._lock = threading.Lock()

    def record(self, *, model: str, local: bool, latency_s: float, success: bool, tokens: int = 0) -> None:
        try:
            call = _Call(self._clock(), bool(local), float(latency_s), bool(success), int(tokens or 0))
            with self._lock:
                self._events.append(call)
        except Exception:  # telemetry must never break an LLM call
            pass

    def snapshot(self) -> PerformanceReading:
        with self._lock:
            horizon = self._clock() - self._window_s
            events = [e for e in self._events if e.at >= horizon]
        if not events:
            return PerformanceReading()
        latencies = sorted(e.latency_s for e in events)
        consecutive = 0
        for event in reversed([e for e in events if e.local]):
            if event.success:
                break
            consecutive += 1
        return PerformanceReading(
            latency_p50_s=_nearest_rank(latencies, 0.50),
            latency_p95_s=_nearest_rank(latencies, 0.95),
            error_rate=sum(not e.success for e in events) / len(events),
            tokens_in_window=sum(e.tokens for e in events),
            calls_in_window=len(events),
            consecutive_local_failures=consecutive,
        )
