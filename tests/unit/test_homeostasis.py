"""Unit tests for the pure homeostasis domain (interoceptive signals -> regulation)."""

import math

import pytest

from core.domain.homeostasis import (
    AffectiveState,
    BodySignals,
    PerformanceReading,
    ResourceReading,
    Setpoints,
    local_skip_reason,
    regulate,
)

SP = Setpoints()


def signals(**overrides) -> BodySignals:
    base = {"free_commit_gb": 32.0, "free_ram_gb": 16.0, "free_vram_gb": 14.0}
    return BodySignals(**{**base, **overrides})


@pytest.mark.unit
@pytest.mark.parametrize(
    ("overrides", "state", "intensity", "allow_local", "context_tokens", "max_retries"),
    [
        ({}, AffectiveState.CALM, 0.0, True, 8192, 2),
        ({"free_commit_gb": 6.0}, AffectiveState.STRAINED, 0.33, True, 4096, 1),
        ({"free_commit_gb": 3.0}, AffectiveState.STRESSED, 0.67, True, 2048, 1),
        ({"free_commit_gb": 1.0}, AffectiveState.EXHAUSTED, 1.0, False, 2048, 0),
        ({"free_ram_gb": 3.0}, AffectiveState.STRAINED, 0.33, True, 4096, 1),
        ({"free_ram_gb": 0.5}, AffectiveState.EXHAUSTED, 1.0, False, 2048, 0),
        ({"latency_p95_s": 45.0}, AffectiveState.STRAINED, 0.33, True, 4096, 1),
        ({"latency_p95_s": 120.0}, AffectiveState.STRESSED, 0.67, True, 2048, 1),
        ({"error_rate": 0.3, "calls_in_window": 10}, AffectiveState.STRAINED, 0.33, True, 4096, 1),
        ({"error_rate": 0.6, "calls_in_window": 10}, AffectiveState.STRESSED, 0.67, True, 2048, 1),
        # Too few calls: error rate is noise, not a signal.
        ({"error_rate": 1.0, "calls_in_window": 1}, AffectiveState.CALM, 0.0, True, 8192, 2),
        # Local circuit breaker: local is blocked but the body is only stressed, not exhausted.
        ({"consecutive_local_failures": 3}, AffectiveState.STRESSED, 0.67, False, 2048, 1),
        # Unknown sensors never cause pressure.
        (
            {"free_commit_gb": None, "free_ram_gb": None, "free_vram_gb": None},
            AffectiveState.CALM,
            0.0,
            True,
            8192,
            2,
        ),
        # The worst signal wins.
        ({"free_commit_gb": 6.0, "free_ram_gb": 0.5}, AffectiveState.EXHAUSTED, 1.0, False, 2048, 0),
    ],
)
def test_regulation_policy_table(overrides, state, intensity, allow_local, context_tokens, max_retries):
    reg = regulate(signals(**overrides), SP)

    assert reg.state is state
    assert reg.intensity == pytest.approx(intensity, abs=0.01)
    assert reg.allow_local is allow_local
    assert reg.context_tokens == context_tokens
    assert reg.max_retries == max_retries


@pytest.mark.unit
def test_pressure_is_explained_and_calm_has_no_reasons():
    assert regulate(signals(), SP).reasons == ()
    reasons = regulate(signals(free_commit_gb=1.0), SP).reasons
    assert any("commit" in r for r in reasons)


@pytest.mark.unit
def test_local_model_budget_is_free_commit_minus_headroom():
    reg = regulate(signals(free_commit_gb=10.0), SP)
    assert reg.max_local_model_gb == pytest.approx(10.0 - SP.commit_headroom_gb)


@pytest.mark.unit
def test_local_model_budget_without_commit_uses_ram_plus_vram():
    reg = regulate(signals(free_commit_gb=None, free_ram_gb=10.0, free_vram_gb=6.0), SP)
    assert reg.max_local_model_gb == pytest.approx(16.0 - SP.commit_headroom_gb)


@pytest.mark.unit
def test_local_model_budget_unknown_is_unbounded_and_serializes_as_none():
    reg = regulate(signals(free_commit_gb=None, free_ram_gb=None, free_vram_gb=None), SP)
    assert math.isinf(reg.max_local_model_gb)
    assert reg.to_dict()["max_local_model_gb"] is None


@pytest.mark.unit
def test_local_model_budget_is_zero_when_local_is_not_allowed():
    assert regulate(signals(free_commit_gb=1.0), SP).max_local_model_gb == 0.0


@pytest.mark.unit
def test_emotion_keeps_the_legacy_shape():
    assert regulate(signals(free_commit_gb=3.0), SP).emotion() == {"estado": "stressed", "intensidad": 0.67}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("overrides", "memory_gb", "skipped"),
    [
        ({}, None, False),
        ({}, 9.0, False),
        ({"free_commit_gb": 6.0}, 9.0, True),
        ({"free_commit_gb": 1.0}, None, True),
    ],
)
def test_local_skip_reason(overrides, memory_gb, skipped):
    reason = local_skip_reason(regulate(signals(**overrides), SP), memory_gb)
    assert (reason is not None) is skipped


@pytest.mark.unit
def test_setpoints_from_mapping_ignores_unknown_and_invalid_keys():
    sp = Setpoints.from_mapping({"commit_exhausted_gb": "2.5", "bogus": 1, "ram_strained_gb": "x"})
    assert sp.commit_exhausted_gb == 2.5
    assert sp.ram_strained_gb == Setpoints().ram_strained_gb
    assert Setpoints.from_mapping(None) == Setpoints()


@pytest.mark.unit
def test_body_signals_combine_resource_and_performance_readings():
    body = BodySignals.from_readings(
        ResourceReading(free_commit_gb=5.0, free_ram_gb=4.0, free_vram_gb=None),
        PerformanceReading(latency_p50_s=1.0, latency_p95_s=2.0, error_rate=0.1, calls_in_window=10),
    )
    assert body.free_commit_gb == 5.0
    assert body.free_vram_gb is None
    assert body.latency_p95_s == 2.0
    assert body.calls_in_window == 10
    assert body.to_dict()["free_ram_gb"] == 4.0
