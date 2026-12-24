import inspect

import pytest

from cognitivo import orquestador_graph as og


def _state(**overrides):
    state = {
        "input_usuario": "qué recuerdo de ayer",
        "ruta_planeada": ["memoria"],
        "vagones_informacion": [],
        "respuesta_final": "",
        "request_id": "req-1",
    }
    state.update(overrides)
    return state


@pytest.mark.asyncio
async def test_memory_node_queries_injected_memory_search():
    calls = []

    async def fake_memory_search(request_id, query, emotion_filter="neutral"):
        calls.append((request_id, query))
        return [{"text": "Recuerdo relevante", "metadata": {"filename": "diario.md"}, "score": 0.9}]

    result = await og.nodo_memoria(_state(), {"configurable": {"memory_search": fake_memory_search}})

    assert calls == [("req-1", "qué recuerdo de ayer")]
    vagon = result["vagones_informacion"][0]
    assert vagon["resultado"] == [{"fichero": "diario.md", "texto": "Recuerdo relevante", "score": 0.9}]


@pytest.mark.asyncio
async def test_memory_node_reports_missing_search_engine():
    result = await og.nodo_memoria(_state(), {"configurable": {}})

    assert result["vagones_informacion"][0]["resultado"] == "No database search engine active."


@pytest.mark.asyncio
async def test_ejecutar_passes_memory_search_to_graph(monkeypatch):
    captured = {}

    class FakeGraph:
        async def ainvoke(self, state, config=None):
            captured["config"] = config
            return {"respuesta_final": "ok"}

    async def memory_search(*args, **kwargs):
        return []

    monkeypatch.setattr(og, "orquestador_graph", FakeGraph())

    assert await og.ejecutar_orquestador_graph("hola", "req-2", memory_search=memory_search) == "ok"
    assert captured["config"]["configurable"]["memory_search"] is memory_search


# --- Thalamus integration (docs/neuromimetic_harness.md, section 5) ---------------------------------------

import math  # noqa: E402

import cognitivo.llm_router as llm_router  # noqa: E402
from core.domain.homeostasis import AffectiveState, Regulation  # noqa: E402
from core.domain.thalamus import ThalamusConfig  # noqa: E402
from core.thalamus import Thalamus  # noqa: E402


def _regulation(state, context_tokens):
    return Regulation(
        allow_local=True,
        max_local_model_gb=math.inf,
        context_tokens=context_tokens,
        max_retries=1,
        state=state,
        intensity=0.0,
    )


def _hits(n):
    return [
        {
            "text": f"recuerdo-{i} " + "m" * 1000,
            "rrf_score": 0.03 - i * 0.001,
            "final_score": 0.2,
            "coordenada_w": 50.0,
            "metadata": {"filename": f"f{i}.md"},
        }
        for i in range(n)
    ]


async def _run_graph(monkeypatch, thalamus):
    prompts, top_ns = [], []

    async def fake_enrutar(prompt, esfuerzo="esfuerzo_medio"):
        prompts.append(prompt)
        return "respuesta"

    async def memory_search(request_id, query, emotion_filter="neutral", **kwargs):
        top_ns.append(kwargs.get("top_n"))
        return _hits(kwargs.get("top_n") or 3)

    monkeypatch.setattr(llm_router, "enrutar_peticion", fake_enrutar)
    answer = await og.ejecutar_orquestador_graph(
        "qué recuerdo de ayer", "req-9", memory_search=memory_search, thalamus=thalamus
    )
    assert answer == "respuesta"
    return prompts[-1], top_ns


def _kept(prompt, n=8):
    return sum(f"recuerdo-{i} " in prompt for i in range(n))


@pytest.mark.asyncio
async def test_graph_keeps_fewer_context_items_when_stressed(monkeypatch):
    calm = Thalamus(lambda: _regulation(AffectiveState.CALM, 8192))
    stressed = Thalamus(lambda: _regulation(AffectiveState.STRESSED, 2048))

    calm_prompt, calm_top_n = await _run_graph(monkeypatch, calm)
    stressed_prompt, _ = await _run_graph(monkeypatch, stressed)

    assert calm_top_n == [ThalamusConfig().candidate_top_n]
    assert _kept(calm_prompt) == 8
    assert 0 < _kept(stressed_prompt) < _kept(calm_prompt)
    assert stressed.last_pack["budget_tokens"] < calm.last_pack["budget_tokens"]
    # The most relevant hits survive the squeeze.
    assert "recuerdo-0 " in stressed_prompt


@pytest.mark.asyncio
async def test_graph_without_regulation_builds_the_same_prompt_as_before(monkeypatch):
    def broken():
        raise RuntimeError("no homeostat")

    legacy_prompt, legacy_top_n = await _run_graph(monkeypatch, None)
    broken_prompt, _ = await _run_graph(monkeypatch, Thalamus(broken))

    assert legacy_top_n == [None]
    assert _kept(legacy_prompt) == 3
    assert broken_prompt == legacy_prompt


@pytest.mark.asyncio
async def test_disabled_thalamus_config_keeps_legacy_retrieval(monkeypatch):
    disabled = Thalamus(lambda: _regulation(AffectiveState.STRESSED, 2048), ThalamusConfig(enabled=False))

    disabled_prompt, top_n = await _run_graph(monkeypatch, disabled)
    legacy_prompt, _ = await _run_graph(monkeypatch, None)

    assert top_n == [None]
    assert disabled_prompt == legacy_prompt


@pytest.mark.asyncio
async def test_pinned_tool_output_survives_packing(monkeypatch):
    thalamus = Thalamus(lambda: _regulation(AffectiveState.STRESSED, 2048))
    vagones = [
        {"estacion": "memoria", "resultado": [{"fichero": "a", "texto": "m" * 8000, "score": 1.0}]},
        {"estacion": "herramientas", "resultado": "Emoción actualizada a alegría"},
    ]
    prompts = []

    async def fake_enrutar(prompt, esfuerzo="esfuerzo_medio"):
        prompts.append(prompt)
        return "ok"

    monkeypatch.setattr(llm_router, "enrutar_peticion", fake_enrutar)
    await og.nodo_respuesta(
        _state(vagones_informacion=vagones, ruta_planeada=[]), {"configurable": {"thalamus": thalamus}}
    )

    assert "Emoción actualizada a alegría" in prompts[0]
    assert "m" * 8000 not in prompts[0]


def test_graph_has_no_mock_mode():
    assert "mock" not in og.EstadoAgente.__annotations__
    assert "mock" not in inspect.signature(og.ejecutar_orquestador_graph).parameters


@pytest.mark.asyncio
async def test_ejecutar_raises_when_the_graph_fails(monkeypatch):
    class BrokenGraph:
        async def ainvoke(self, state, config=None):
            raise RuntimeError("nodo roto")

    monkeypatch.setattr(og, "orquestador_graph", BrokenGraph())

    with pytest.raises(RuntimeError, match="nodo roto"):
        await og.ejecutar_orquestador_graph("hola", "req-3")


@pytest.mark.asyncio
async def test_respuesta_node_propagates_llm_errors(monkeypatch):
    async def unavailable(*args, **kwargs):
        raise ConnectionError("sin modelo")

    monkeypatch.setattr(llm_router, "enrutar_peticion", unavailable)

    with pytest.raises(ConnectionError):
        await og.nodo_respuesta(_state(ruta_planeada=[]))
