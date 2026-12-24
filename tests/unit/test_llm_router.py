"""Unit tests for LLMRouter model routing logic."""

import pytest

from cognitivo.llm_router import LLMRouter, resolve_api_key


@pytest.mark.unit
def test_get_model_config_with_strategy():
    """Retrieves configuration for an active routing strategy."""
    router = LLMRouter()
    config = router.get_model_config("esfuerzo_bajo")
    assert isinstance(config, dict)
    assert "model" in config


@pytest.mark.unit
@pytest.mark.asyncio
async def test_mock_llm_call():
    """Returns simulated response when mock execution is specified."""
    router = LLMRouter()
    response, model = await router.call_llm("esfuerzo_bajo", "test prompt", mock=True)
    assert isinstance(response, str)
    assert model is not None


@pytest.mark.unit
@pytest.mark.parametrize("reference", ["${OPENROUTER_API_KEY}", "OPENROUTER_API_KEY"])
def test_resolve_api_key_reads_env_references(monkeypatch, reference):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-from-env")

    assert resolve_api_key(reference) == "sk-from-env"


@pytest.mark.unit
@pytest.mark.parametrize("reference", ["${OPENROUTER_API_KEY}", "OPENROUTER_API_KEY"])
def test_resolve_api_key_never_sends_unresolved_references(monkeypatch, reference):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    assert resolve_api_key(reference) is None


@pytest.mark.unit
@pytest.mark.parametrize("value", [None, ""])
def test_resolve_api_key_without_value(value):
    assert resolve_api_key(value) is None


# ---------------------------------------------------------------------------
# Homeostasis integration: the router asks interoception before going local.
# ---------------------------------------------------------------------------
from types import SimpleNamespace  # noqa: E402

from core.adapters.performance_telemetry import RollingPerformanceTelemetry  # noqa: E402
from core.domain.homeostasis import ResourceReading, Setpoints  # noqa: E402
from core.homeostasis import Homeostat  # noqa: E402


class _FakeSensor:
    def __init__(self, free_commit_gb):
        self.reading = ResourceReading(free_commit_gb=free_commit_gb, free_ram_gb=16.0, free_vram_gb=None)

    def read(self):
        return self.reading


class _FakeLLM:
    def __init__(self, fail_models=()):
        self.calls = []
        self.fail_models = set(fail_models)

    async def complete(self, model, messages, **kwargs):
        self.calls.append(model)
        if model in self.fail_models:
            raise RuntimeError("cudaMalloc failed: out of memory")
        message = SimpleNamespace(content=f"answer from {model}")
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=SimpleNamespace(total_tokens=42))


_LOCAL = {"model": "ollama/big:14b", "api_base": "http://localhost:11434", "fallback": "cloud", "memory_gb": 9.0}
_CLOUD = {"model": "openai/gpt-4o-mini", "fallback": None}


def _router(monkeypatch, free_commit_gb, llm, local_cfg=None):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    pulls = []

    async def fake_pull(model_name, mock=False):
        pulls.append(model_name)
        return True

    monkeypatch.setattr("cognitivo.llm_router.pull_model_if_missing", fake_pull)
    telemetry = RollingPerformanceTelemetry()
    homeostat = Homeostat(_FakeSensor(free_commit_gb), telemetry, Setpoints())
    router = LLMRouter(llm=llm, homeostat=homeostat)
    router.config = {"models": {"local": local_cfg or _LOCAL, "cloud": _CLOUD}}
    router.benchmarks = {}
    return router, telemetry, pulls


@pytest.mark.unit
async def test_router_uses_local_model_when_body_is_calm(monkeypatch):
    llm = _FakeLLM()
    router, telemetry, pulls = _router(monkeypatch, 32.0, llm)

    _, model = await router.call_llm("local", "hi")

    assert model == "ollama/big:14b"
    assert pulls == ["ollama/big:14b"]
    snap = telemetry.snapshot()
    assert snap.calls_in_window == 1
    assert snap.tokens_in_window == 42


@pytest.mark.unit
async def test_router_skips_local_model_larger_than_commit_budget(monkeypatch, caplog):
    llm = _FakeLLM()
    router, telemetry, pulls = _router(monkeypatch, 6.0, llm)

    with caplog.at_level("WARNING", logger="LLMRouter"):
        _, model = await router.call_llm("local", "hi")

    assert model == "openai/gpt-4o-mini"
    assert llm.calls == ["openai/gpt-4o-mini"]
    assert pulls == []
    assert any("Homeostasis skipped local model ollama/big:14b" in r.getMessage() for r in caplog.records)
    # A skip is a decision, not a failure: it must not trip the local circuit breaker.
    assert telemetry.snapshot().consecutive_local_failures == 0


@pytest.mark.unit
async def test_router_skips_any_local_model_when_exhausted(monkeypatch):
    llm = _FakeLLM()
    router, _, _ = _router(monkeypatch, 1.0, llm, local_cfg={**_LOCAL, "memory_gb": None})

    _, model = await router.call_llm("local", "hi")

    assert model == "openai/gpt-4o-mini"


@pytest.mark.unit
async def test_router_without_memory_gb_keeps_legacy_behavior_under_strain(monkeypatch):
    llm = _FakeLLM()
    local = {k: v for k, v in _LOCAL.items() if k != "memory_gb"}
    router, _, _ = _router(monkeypatch, 6.0, llm, local_cfg=local)

    _, model = await router.call_llm("local", "hi")

    assert model == "ollama/big:14b"


@pytest.mark.unit
async def test_router_records_local_failures_into_telemetry(monkeypatch):
    llm = _FakeLLM(fail_models={"ollama/big:14b"})
    router, telemetry, _ = _router(monkeypatch, 32.0, llm)

    _, model = await router.call_llm("local", "hi")

    assert model == "openai/gpt-4o-mini"
    snap = telemetry.snapshot()
    assert snap.consecutive_local_failures == 1
    assert snap.calls_in_window == 2


# ---------------------------------------------------------------------------
# Surprise-driven cascade: escalate on low confidence, bounded by homeostasis.
# ---------------------------------------------------------------------------
class _ScriptedLLM:
    """Replies per model; records the model, messages and request params of every call."""

    def __init__(self, replies, fail_models=()):
        self.replies = replies
        self.fail_models = set(fail_models)
        self.calls = []
        self.params = []
        self.messages = []

    async def complete(self, model, messages, **kwargs):
        self.calls.append(model)
        self.params.append(kwargs)
        self.messages.append(messages)
        if model in self.fail_models:
            raise RuntimeError(f"{model} unavailable")
        choice = SimpleNamespace(
            message=SimpleNamespace(content=self.replies.get(model, "ok")), finish_reason="stop", logprobs=None
        )
        return SimpleNamespace(choices=[choice], usage=SimpleNamespace(total_tokens=10))


_SMALL = {"model": "openai/small", "fallback": None}
_LARGE = {"model": "openai/large", "fallback": None}
_CASCADE = {"confidence_threshold": 0.6, "ladders": {"large": ["small", "large"]}}


def _cascade_router(monkeypatch, llm, cascade=_CASCADE, free_commit_gb=32.0, small=_SMALL):
    router, telemetry, _ = _router(monkeypatch, free_commit_gb, llm)
    router.config = {"models": {"small": small, "large": _LARGE}, "cascade": cascade}
    return router, telemetry


@pytest.mark.unit
async def test_without_cascade_block_there_is_a_single_call(monkeypatch):
    llm = _ScriptedLLM({"openai/large": "I'm not sure."})
    router, _ = _cascade_router(monkeypatch, llm, cascade=None)

    _, model = await router.call_llm("large", "hi")

    assert model == "openai/large"
    assert llm.calls == ["openai/large"]
    assert router.last_cascade is None


@pytest.mark.unit
async def test_cascade_answers_with_the_cheapest_confident_rung(monkeypatch):
    llm = _ScriptedLLM({"openai/small": "Paris."})
    router, _ = _cascade_router(monkeypatch, llm)

    text, model = await router.call_llm("large", "capital of France?")

    assert (text, model) == ("Paris.", "openai/small")
    assert llm.calls == ["openai/small"]
    assert router.last_cascade.rung == "small"


@pytest.mark.unit
async def test_cascade_escalates_low_confidence_and_records_each_rung(monkeypatch, caplog):
    llm = _ScriptedLLM({"openai/small": "I'm not sure.", "openai/large": "Paris."})
    router, telemetry = _cascade_router(monkeypatch, llm)

    with caplog.at_level("INFO", logger="LLMRouter"):
        text, model = await router.call_llm("large", "capital of France?")

    assert (text, model) == ("Paris.", "openai/large")
    assert llm.calls == ["openai/small", "openai/large"]
    assert [a.rung for a in router.last_cascade.trail] == ["small", "large"]
    assert telemetry.snapshot().calls_in_window == 2
    assert any("Cascade trail" in r.getMessage() for r in caplog.records)


@pytest.mark.unit
async def test_cascade_only_applies_to_configured_efforts(monkeypatch):
    llm = _ScriptedLLM({"openai/small": "I'm not sure."})
    router, _ = _cascade_router(monkeypatch, llm)

    _, model = await router.call_llm("small", "hi")

    assert llm.calls == ["openai/small"]
    assert router.last_cascade is None


@pytest.mark.unit
async def test_default_ladder_applies_to_unlisted_efforts(monkeypatch):
    llm = _ScriptedLLM({"openai/small": "I'm not sure."})
    router, _ = _cascade_router(monkeypatch, llm, cascade={"default": ["small", "large"]})

    _, model = await router.call_llm("small", "hi")

    assert model == "openai/large"


@pytest.mark.unit
async def test_exhausted_body_makes_the_cascade_single_shot(monkeypatch):
    llm = _ScriptedLLM({"openai/small": "I'm not sure."})
    router, _ = _cascade_router(monkeypatch, llm, free_commit_gb=1.0)

    _, model = await router.call_llm("large", "hi")

    assert model == "openai/small"
    assert router.last_cascade.stop_reason == "max_retries"


@pytest.mark.unit
async def test_provider_error_is_not_low_confidence(monkeypatch):
    llm = _ScriptedLLM({"openai/large": "Paris."}, fail_models={"openai/small"})
    router, _ = _cascade_router(monkeypatch, llm, free_commit_gb=1.0)  # max_retries == 0

    _, model = await router.call_llm("large", "hi")

    assert model == "openai/large"
    assert router.last_cascade.trail[0].outcome.value == "error"


@pytest.mark.unit
async def test_logprobs_are_requested_only_for_flagged_entries(monkeypatch):
    llm = _ScriptedLLM({"openai/small": "I'm not sure.", "openai/large": "Paris."})
    router, _ = _cascade_router(monkeypatch, llm, small={**_SMALL, "logprobs": True})

    await router.call_llm("large", "hi")

    assert llm.params[0]["logprobs"] is True
    assert llm.params[0]["top_logprobs"] == 1
    assert "logprobs" not in llm.params[1]


@pytest.mark.unit
async def test_context_budget_trims_oldest_history_once(monkeypatch, caplog):
    llm = _ScriptedLLM({})
    router, _ = _cascade_router(monkeypatch, llm, free_commit_gb=3.0)  # stressed: 2048 tokens
    history = [
        {"role": "system", "content": "be brief"},
        {"role": "user", "content": "x" * 20000},
        {"role": "user", "content": "latest"},
    ]

    with caplog.at_level("INFO", logger="LLMRouter"):
        await router._complete_recorded("openai/small", False, history)

    assert llm.messages[0] == [history[0], history[2]]
    assert sum("Context budget" in r.getMessage() for r in caplog.records) == 1


# ---------------------------------------------------------------------------
# Basal ganglia: learned choice of the first entry/rung per task type.
# ---------------------------------------------------------------------------
import random  # noqa: E402

from core.basal_ganglia import BasalGanglia  # noqa: E402
from core.domain.basal_ganglia import Posterior  # noqa: E402


class _TableStore:
    def __init__(self, table=None):
        self.table = table or {}
        self.saves = 0

    def load(self):
        return {task: dict(arms) for task, arms in self.table.items()}

    def save(self, table):
        self.saves += 1
        self.table = {task: dict(arms) for task, arms in table.items()}


_FAVOR_SMALL = {"large:chat": {"small": Posterior(200.0, 1.0), "large": Posterior(1.0, 200.0)}}
_FAVOR_LARGE = {"large:chat": {"small": Posterior(1.0, 200.0), "large": Posterior(200.0, 1.0)}}


def _learned_router(monkeypatch, llm, table, bg_cfg=None, cascade=None, free_commit_gb=32.0, small=_SMALL):
    router, telemetry, _ = _router(monkeypatch, free_commit_gb, llm)
    bg = BasalGanglia(_TableStore(table), rng=random.Random(0), persist_every=1)
    router.basal_ganglia = bg
    cfg = {"enabled": True, "arms": {"large": ["small", "large"]}} if bg_cfg is None else bg_cfg
    router.config = {"models": {"small": small, "large": _LARGE}, "cascade": cascade, "basal_ganglia": cfg}
    return router, bg


@pytest.mark.unit
async def test_disabled_basal_ganglia_keeps_the_single_requested_entry(monkeypatch):
    llm = _ScriptedLLM({})
    router, bg = _learned_router(
        monkeypatch, llm, _FAVOR_SMALL, bg_cfg={"enabled": False, "arms": {"large": ["small"]}}
    )

    _, model = await router.call_llm("large", "hi")

    assert model == "openai/large"
    assert llm.calls == ["openai/large"]
    assert bg.store.saves == 0
    assert bg.summary()["large:chat"]["small"]["pulls"] == 0


@pytest.mark.unit
async def test_basal_ganglia_tries_the_learned_entry_first_and_learns(monkeypatch):
    llm = _ScriptedLLM({"openai/small": "Paris."})
    router, bg = _learned_router(monkeypatch, llm, _FAVOR_SMALL)

    text, model = await router.call_llm("large", "hi")

    assert (text, model) == ("Paris.", "openai/small")
    assert llm.calls == ["openai/small"]
    assert bg.summary()["large:chat"]["small"]["pulls"] == 1
    assert bg.store.saves == 1


@pytest.mark.unit
async def test_failed_learned_entry_falls_back_to_the_requested_one_and_scores_zero(monkeypatch):
    llm = _ScriptedLLM({"openai/large": "Paris."}, fail_models={"openai/small"})
    router, bg = _learned_router(monkeypatch, llm, _FAVOR_SMALL)

    _, model = await router.call_llm("large", "hi")

    assert model == "openai/large"
    assert llm.calls == ["openai/small", "openai/large"]
    small = bg.store.table["large:chat"]["small"]
    decay = bg.config.decay
    assert (small.alpha, small.beta) == pytest.approx((1.0 + decay * 199.0 + 0.0, 1.0 + decay * 0.0 + 1.0))


@pytest.mark.unit
async def test_router_never_picks_a_vetoed_local_arm(monkeypatch):
    llm = _ScriptedLLM({})
    local_small = {"model": "ollama/small:3b", "api_base": "http://localhost:11434", "fallback": None, "memory_gb": 9.0}
    router, _ = _learned_router(monkeypatch, llm, _FAVOR_SMALL, free_commit_gb=6.0, small=local_small)

    _, model = await router.call_llm("large", "hi")

    assert llm.calls == ["openai/large"]


@pytest.mark.unit
async def test_basal_ganglia_chooses_the_starting_rung_of_a_cascade(monkeypatch):
    llm = _ScriptedLLM({"openai/small": "Paris.", "openai/large": "Paris."})
    router, bg = _learned_router(monkeypatch, llm, _FAVOR_LARGE, bg_cfg={"enabled": True}, cascade=_CASCADE)

    _, model = await router.call_llm("large", "hi")

    assert llm.calls == ["openai/large"]
    assert [a.rung for a in router.last_cascade.trail] == ["large"]
    assert bg.summary()["large:chat"]["large"]["pulls"] == 1


@pytest.mark.unit
async def test_mock_calls_bypass_the_basal_ganglia(monkeypatch):
    llm = _ScriptedLLM({})
    router, bg = _learned_router(monkeypatch, llm, _FAVOR_SMALL)

    _, model = await router.call_llm("large", "hi", mock=True)

    assert model == "openai/large"
    assert llm.calls == []
    assert bg.store.saves == 0


# --- Thalamus wiring (docs/neuromimetic_harness.md, section 5) --------------------------------------------

import json  # noqa: E402


class _BrokerWriter:
    def __init__(self, router=None):
        self.router = router
        self.sent = []

    def write(self, data):
        message = json.loads(data.decode("utf-8"))
        self.sent.append(message)
        request_id = message.get("data", {}).get("request_id")
        if self.router is not None and request_id in self.router.pending_searches:
            self.router.pending_searches[request_id].set_result([])

    async def drain(self):
        pass


@pytest.mark.unit
@pytest.mark.parametrize(("top_n", "expected"), [(None, 3), (8, 8)])
async def test_memory_search_requests_top_n(monkeypatch, top_n, expected):
    router, _, _ = _router(monkeypatch, 32.0, _FakeLLM())
    router.active_writer = _BrokerWriter(router)

    kwargs = {} if top_n is None else {"top_n": top_n}
    assert await router.perform_memory_search("req-1", "hola", **kwargs) == []
    assert router.active_writer.sent[0]["data"]["top_n"] == expected


@pytest.mark.unit
async def test_process_request_passes_a_thalamus_built_from_config(monkeypatch):
    import cognitivo.orquestador_graph as og

    captured = []

    async def fake_graph(prompt, request_id, mock=False, memory_search=None, thalamus=None):
        captured.append(None if thalamus is None else (thalamus, thalamus.config))
        return "ok"

    monkeypatch.setattr(og, "ejecutar_orquestador_graph", fake_graph)
    router, _, _ = _router(monkeypatch, 32.0, _FakeLLM())

    router.config = {"thalamus": {"context_share": 0.25}}
    await router.process_request(_BrokerWriter(), "req-1", "hola", "esfuerzo_bajo", False)
    router.config = {"thalamus": {"enabled": False}}
    await router.process_request(_BrokerWriter(), "req-2", "hola", "esfuerzo_bajo", False)
    router.config = {}
    await router.process_request(_BrokerWriter(), "req-3", "hola", "esfuerzo_bajo", False)

    assert captured[0][1].context_share == 0.25
    assert captured[0][0].regulate() == router.homeostat.regulate()
    assert captured[1] is None
    assert captured[2][1].context_share == 0.5
