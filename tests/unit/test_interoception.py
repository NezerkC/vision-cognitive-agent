"""Unit tests for interoception adapters (resource sensor, performance telemetry) and the homeostat service."""

import sys

import pytest

from core.adapters import resource_sensor
from core.adapters.performance_telemetry import RollingPerformanceTelemetry
from core.adapters.resource_sensor import SystemResourceSensor
from core.domain.homeostasis import AffectiveState, ResourceReading, Setpoints
from core.homeostasis import Homeostat


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeSensor:
    def __init__(self, reading: ResourceReading):
        self.reading = reading

    def read(self) -> ResourceReading:
        return self.reading


@pytest.mark.unit
class TestRollingPerformanceTelemetry:
    def test_empty_window(self):
        snap = RollingPerformanceTelemetry().snapshot()
        assert snap.latency_p50_s is None
        assert snap.calls_in_window == 0
        assert snap.error_rate == 0.0

    def test_percentiles_errors_and_tokens(self):
        tel = RollingPerformanceTelemetry(clock=FakeClock())
        for i in range(1, 11):
            tel.record(model="m", local=False, latency_s=float(i), success=i != 10, tokens=100)

        snap = tel.snapshot()
        assert snap.latency_p50_s == 5.0
        assert snap.latency_p95_s == 10.0
        assert snap.error_rate == pytest.approx(0.1)
        assert snap.tokens_in_window == 1000
        assert snap.calls_in_window == 10

    def test_consecutive_local_failures_reset_on_local_success_and_ignore_cloud(self):
        tel = RollingPerformanceTelemetry(clock=FakeClock())
        tel.record(model="l", local=True, latency_s=1.0, success=False)
        tel.record(model="l", local=True, latency_s=1.0, success=True)
        tel.record(model="l", local=True, latency_s=1.0, success=False)
        tel.record(model="c", local=False, latency_s=1.0, success=True)
        tel.record(model="l", local=True, latency_s=1.0, success=False)
        assert tel.snapshot().consecutive_local_failures == 2

    def test_old_events_expire_so_the_local_breaker_half_opens(self):
        clock = FakeClock()
        tel = RollingPerformanceTelemetry(window_s=60.0, clock=clock)
        for _ in range(3):
            tel.record(model="l", local=True, latency_s=1.0, success=False)
        clock.now += 61.0
        assert tel.snapshot().consecutive_local_failures == 0
        assert tel.snapshot().calls_in_window == 0

    def test_bounded_memory(self):
        tel = RollingPerformanceTelemetry(max_events=5, clock=FakeClock())
        for _ in range(20):
            tel.record(model="m", local=False, latency_s=1.0, success=True)
        assert tel.snapshot().calls_in_window == 5


@pytest.mark.unit
class TestSystemResourceSensor:
    def test_reads_ram_and_never_raises(self):
        reading = SystemResourceSensor().read()
        assert reading.free_ram_gb is None or reading.free_ram_gb > 0

    @pytest.mark.skipif(sys.platform != "win32", reason="commit charge is a Windows concept")
    def test_reads_windows_commit(self):
        assert SystemResourceSensor().read().free_commit_gb > 0

    def test_failing_probes_degrade_to_none(self, monkeypatch):
        def boom():
            raise OSError("sensor down")

        monkeypatch.setattr(resource_sensor, "_free_ram_gb", boom)
        monkeypatch.setattr(resource_sensor, "_free_commit_gb", boom)
        monkeypatch.setattr(resource_sensor, "_free_vram_gb", boom)

        assert SystemResourceSensor().read() == ResourceReading(None, None, None)


@pytest.mark.unit
class TestHomeostat:
    def test_status_combines_signals_and_regulation(self):
        tel = RollingPerformanceTelemetry(clock=FakeClock())
        homeostat = Homeostat(FakeSensor(ResourceReading(1.0, 8.0, None)), tel, Setpoints())

        status = homeostat.status()

        assert status["signals"]["free_commit_gb"] == 1.0
        assert status["regulation"]["state"] == "exhausted"
        assert status["regulation"]["allow_local"] is False
        assert homeostat.regulate().state is AffectiveState.EXHAUSTED

    def test_sensor_crash_degrades_to_calm(self):
        class CrashingSensor:
            def read(self):
                raise RuntimeError("boom")

        homeostat = Homeostat(CrashingSensor(), RollingPerformanceTelemetry(), Setpoints())
        assert homeostat.regulate().state is AffectiveState.CALM
