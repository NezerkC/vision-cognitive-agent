"""/api/health derives its emotion from homeostasis instead of config/emotions.json."""

import json

import pytest

from core.adapters.performance_telemetry import RollingPerformanceTelemetry
from core.domain.homeostasis import ResourceReading, Setpoints
from core.homeostasis import Homeostat


class _Sensor:
    def __init__(self, reading):
        self.reading = reading

    def read(self):
        return self.reading


@pytest.mark.unit
async def test_health_emotion_comes_from_regulation(monkeypatch, tmp_path):
    import sentidos.sistema_periferico as gateway

    homeostat = Homeostat(_Sensor(ResourceReading(1.0, 8.0, None)), RollingPerformanceTelemetry(), Setpoints())
    monkeypatch.setattr(gateway, "get_default_homeostat", lambda: homeostat)
    monkeypatch.setattr(gateway, "_config_file", lambda name: str(tmp_path / name))

    result = await gateway.get_health()

    assert result["emotion"] == {"estado": "exhausted", "intensidad": 1.0}
    assert result["homeostasis"]["signals"]["free_commit_gb"] == 1.0
    assert result["homeostasis"]["regulation"]["allow_local"] is False
    json.dumps(result, allow_nan=False)  # must be valid JSON for the HTTP response


@pytest.mark.unit
async def test_health_survives_a_broken_homeostat(monkeypatch, tmp_path):
    import sentidos.sistema_periferico as gateway

    def broken():
        raise RuntimeError("no homeostat")

    monkeypatch.setattr(gateway, "get_default_homeostat", broken)
    monkeypatch.setattr(gateway, "_config_file", lambda name: str(tmp_path / name))

    result = await gateway.get_health()

    assert result["emotion"] is None
    assert result["homeostasis"] is None


@pytest.mark.unit
async def test_health_exposes_persisted_basal_ganglia_posteriors(monkeypatch, tmp_path):
    import sentidos.sistema_periferico as gateway
    from core.adapters.posterior_store import JsonPosteriorStore
    from core.domain.basal_ganglia import Posterior

    monkeypatch.setenv("VISION_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(gateway, "_config_file", lambda name: str(tmp_path / name))
    JsonPosteriorStore().save({"esfuerzo_bajo:chat": {"esfuerzo_bajo": Posterior(3.0, 1.0, pulls=2)}})

    result = await gateway.get_health()

    assert result["basal_ganglia"] == {"esfuerzo_bajo:chat": {"esfuerzo_bajo": {"mean": 0.75, "pulls": 2}}}


@pytest.mark.unit
async def test_health_basal_ganglia_is_none_without_a_store(monkeypatch, tmp_path):
    import sentidos.sistema_periferico as gateway

    monkeypatch.setenv("VISION_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(gateway, "_config_file", lambda name: str(tmp_path / name))

    result = await gateway.get_health()

    assert result["basal_ganglia"] is None
