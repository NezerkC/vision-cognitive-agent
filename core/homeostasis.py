"""Homeostat: application service wiring interoception ports to the pure regulation policy."""

from __future__ import annotations

import logging

from core.domain.homeostasis import BodySignals, PerformanceReading, Regulation, ResourceReading, Setpoints, regulate
from core.ports.interoception import PerformanceTelemetryPort, ResourceSensorPort

logger = logging.getLogger("Homeostasis")


class Homeostat:
    def __init__(self, sensor: ResourceSensorPort, telemetry: PerformanceTelemetryPort, setpoints: Setpoints):
        self.sensor = sensor
        self.telemetry = telemetry
        self.setpoints = setpoints

    def signals(self) -> BodySignals:
        try:
            resources = self.sensor.read()
        except Exception as e:
            logger.debug(f"Resource sensor failed: {e}")
            resources = ResourceReading()
        try:
            performance = self.telemetry.snapshot()
        except Exception as e:
            logger.debug(f"Telemetry snapshot failed: {e}")
            performance = PerformanceReading()
        return BodySignals.from_readings(resources, performance)

    def regulate(self, signals: BodySignals | None = None) -> Regulation:
        return regulate(signals or self.signals(), self.setpoints)

    def status(self) -> dict:
        signals = self.signals()
        return {"signals": signals.to_dict(), "regulation": self.regulate(signals).to_dict()}


_default: Homeostat | None = None


def get_default_homeostat() -> Homeostat:
    """Process-wide homeostat (lazy: nothing is sensed or written at import time)."""
    global _default
    if _default is None:
        from core.adapters.performance_telemetry import RollingPerformanceTelemetry
        from core.adapters.resource_sensor import SystemResourceSensor

        _default = Homeostat(SystemResourceSensor(), RollingPerformanceTelemetry(), Setpoints())
    return _default
