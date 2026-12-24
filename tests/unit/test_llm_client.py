"""Unit tests for the in-house OpenAI-compatible LLM client (no network)."""

from types import SimpleNamespace

import openai
import pytest

from cognitivo import llm_client
from cognitivo.llm_client import LLMCallError, OpenAICompatibleClient, resolve_endpoint
from cognitivo.llm_router import LLMRouter


def _response(text: str):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text, tool_calls=None))])


class FakeSDKClient:
    """Stands in for openai.AsyncOpenAI / openai.OpenAI and records every interaction."""

    instances: list = []

    def __init__(self, **kwargs):
        self.init_kwargs = kwargs
        self.calls: list[dict] = []
        self.error: Exception | None = None
        FakeSDKClient.instances.append(self)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _record(self, kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return _response("ok")


class FakeAsyncSDKClient(FakeSDKClient):
    async def _create(self, **kwargs):
        return self._record(kwargs)


class FakeSyncSDKClient(FakeSDKClient):
    def _create(self, **kwargs):
        return self._record(kwargs)


@pytest.fixture
def fake_client():
    FakeSDKClient.instances = []
    return OpenAICompatibleClient(async_factory=FakeAsyncSDKClient, sync_factory=FakeSyncSDKClient)


@pytest.fixture(autouse=True)
def clean_provider_env(monkeypatch):
    for var in ("OPENROUTER_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("LMSTUDIO_API_KEY", raising=False)


class TestResolveEndpoint:
    def test_openrouter_keeps_nested_slashes_in_model_id(self, monkeypatch):
        monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")

        endpoint = resolve_endpoint("openrouter/deepseek/deepseek-r1")

        assert endpoint.provider == "openrouter"
        assert endpoint.model == "deepseek/deepseek-r1"
        assert endpoint.base_url == "https://openrouter.ai/api/v1"
        assert endpoint.api_key == "sk-or-test"

    @pytest.mark.parametrize(
        "api_base", [None, "http://localhost:11434", "http://localhost:11434/", "http://localhost:11434/v1"]
    )
    def test_ollama_appends_v1_once_and_uses_dummy_key(self, api_base):
        endpoint = resolve_endpoint("ollama/llama3.2:latest", api_base=api_base)

        assert endpoint.base_url == "http://localhost:11434/v1"
        assert endpoint.model == "llama3.2:latest"
        assert endpoint.api_key == "ollama"

    def test_lm_studio_defaults_to_local_server(self):
        endpoint = resolve_endpoint("lm_studio/qwen2.5-7b")

        assert endpoint.base_url == "http://localhost:1234/v1"
        assert endpoint.model == "qwen2.5-7b"
        assert endpoint.api_key

    def test_openai_prefix_with_local_api_base_needs_no_key(self):
        # How the GUI stores LM Studio models: openai/<model> + a local api_base.
        endpoint = resolve_endpoint("openai/local-model", api_base="http://localhost:1234/v1")

        assert endpoint.base_url == "http://localhost:1234/v1"
        assert endpoint.model == "local-model"
        assert endpoint.api_key

    def test_openai_uses_sdk_default_base_and_env_key(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test")

        endpoint = resolve_endpoint("openai/gpt-4o-mini")

        assert endpoint.base_url is None
        assert endpoint.api_key == "sk-openai-test"

    @pytest.mark.parametrize(
        ("model", "env_var", "base_url"),
        [
            ("anthropic/claude-sonnet-4-5", "ANTHROPIC_API_KEY", "https://api.anthropic.com/v1/"),
            ("gemini/gemini-2.0-flash", "GEMINI_API_KEY", "https://generativelanguage.googleapis.com/v1beta/openai/"),
            ("groq/llama-3.3-70b-versatile", "GROQ_API_KEY", "https://api.groq.com/openai/v1"),
        ],
    )
    def test_cloud_providers_map_base_url_and_key(self, monkeypatch, model, env_var, base_url):
        monkeypatch.setenv(env_var, "key-under-test")

        endpoint = resolve_endpoint(model)

        assert endpoint.base_url == base_url
        assert endpoint.api_key == "key-under-test"
        assert endpoint.model == model.split("/", 1)[1]

    def test_explicit_api_key_and_base_override_defaults(self, monkeypatch):
        monkeypatch.setenv("OPENROUTER_API_KEY", "sk-from-env")

        endpoint = resolve_endpoint("openrouter/google/gemini-2.5-flash", api_base="https://proxy.test/v1", api_key="k")

        assert endpoint.base_url == "https://proxy.test/v1"
        assert endpoint.api_key == "k"

    def test_missing_cloud_key_names_the_env_var(self):
        with pytest.raises(LLMCallError, match="OPENROUTER_API_KEY"):
            resolve_endpoint("openrouter/google/gemini-2.5-flash")

    @pytest.mark.parametrize("model", ["mystery/some-model", "gpt-3.5-turbo", "ollama/"])
    def test_unknown_or_malformed_model_string_is_rejected(self, model):
        with pytest.raises(ValueError, match="provider"):
            resolve_endpoint(model)


class TestOpenAICompatibleClient:
    @pytest.mark.asyncio
    async def test_complete_forwards_model_messages_params_and_timeout(self, fake_client):
        messages = [{"role": "user", "content": "hola"}]

        response = await fake_client.complete(
            "ollama/llama3.2:latest", messages, api_base="http://localhost:11434", timeout=12.5, temperature=0.3
        )

        assert response.choices[0].message.content == "ok"
        sdk = FakeSDKClient.instances[0]
        assert sdk.init_kwargs["base_url"] == "http://localhost:11434/v1"
        assert sdk.init_kwargs["max_retries"] == 0
        assert sdk.calls == [
            {"model": "llama3.2:latest", "messages": messages, "timeout": 12.5, "temperature": 0.3},
        ]

    @pytest.mark.asyncio
    async def test_anthropic_drops_sampling_params_it_rejects(self, fake_client, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")

        await fake_client.complete(
            "anthropic/claude-sonnet-4-5",
            [{"role": "user", "content": "hi"}],
            temperature=0.2,
            top_p=0.9,
            n=2,
            max_tokens=64,
        )

        call = FakeSDKClient.instances[0].calls[0]
        assert "temperature" not in call
        assert "top_p" not in call
        assert "n" not in call
        assert call["max_tokens"] == 64
        assert call["model"] == "claude-sonnet-4-5"

    @pytest.mark.asyncio
    async def test_other_providers_keep_temperature(self, fake_client):
        await fake_client.complete("ollama/llama3.2", [], temperature=0.0)

        assert FakeSDKClient.instances[0].calls[0]["temperature"] == 0.0

    @pytest.mark.asyncio
    async def test_sdk_client_is_cached_per_base_url_and_key(self, fake_client, monkeypatch):
        monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")

        await fake_client.complete("ollama/llama3.2", [])
        await fake_client.complete("ollama/qwen2.5-coder:14b", [])
        await fake_client.complete("openrouter/deepseek/deepseek-r1", [])

        assert len(FakeSDKClient.instances) == 2
        assert len(FakeSDKClient.instances[0].calls) == 2

    @pytest.mark.asyncio
    async def test_sdk_errors_become_llm_call_errors(self, fake_client):
        await fake_client.complete("ollama/llama3.2", [])
        FakeSDKClient.instances[0].error = openai.OpenAIError("connection refused")

        with pytest.raises(LLMCallError, match="connection refused"):
            await fake_client.complete("ollama/llama3.2", [])

    @pytest.mark.asyncio
    async def test_missing_key_does_not_leak_other_keys_into_message(self, fake_client, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-value")

        with pytest.raises(LLMCallError) as excinfo:
            await fake_client.complete("openrouter/deepseek/deepseek-r1", [])

        assert "sk-secret-value" not in str(excinfo.value)

    def test_complete_sync_uses_the_sync_sdk_client(self, fake_client):
        response = fake_client.complete_sync("ollama/llama3.2", [{"role": "user", "content": "x"}], temperature=0.1)

        assert response.choices[0].message.content == "ok"
        assert isinstance(FakeSDKClient.instances[0], FakeSyncSDKClient)
        assert FakeSDKClient.instances[0].calls[0]["model"] == "llama3.2"

    def test_default_client_is_an_openai_compatible_client(self):
        assert isinstance(llm_client.get_llm_client(), OpenAICompatibleClient)


class FakePort:
    """ChatCompletionPort double: fails for the models in `failing`, answers for the rest."""

    def __init__(self, failing: set[str]):
        self.failing = failing
        self.calls: list[dict] = []

    async def complete(self, model, messages, **params):
        self.calls.append({"model": model, "messages": messages, **params})
        if model in self.failing:
            raise LLMCallError(f"{model} is down")
        return _response(f"answer from {model}")

    def complete_sync(self, model, messages, **params):  # pragma: no cover - not used by the router
        raise NotImplementedError


def _router_with(port, strategy: dict) -> LLMRouter:
    router = LLMRouter(llm=port)
    router.config = {"routing_strategy": "test", "strategies": {"test": strategy}}
    router.benchmarks = {}
    return router


class TestRouterUsesPort:
    @pytest.mark.asyncio
    async def test_router_falls_back_to_next_model_when_first_fails(self):
        port = FakePort(failing={"openai/primary"})
        router = _router_with(
            port,
            {
                "esfuerzo_alto": {"model": "openai/primary", "fallback": "esfuerzo_bajo"},
                "esfuerzo_bajo": {"model": "openai/backup", "fallback": None},
            },
        )

        text, model = await router.call_llm("esfuerzo_alto", "hola")

        assert (text, model) == ("answer from openai/backup", "openai/backup")
        assert [c["model"] for c in port.calls] == ["openai/primary", "openai/backup"]
        assert port.calls[0]["messages"] == [{"role": "user", "content": "hola"}]
        assert port.calls[0]["timeout"] == 30.0

    @pytest.mark.asyncio
    async def test_router_passes_configured_api_base_and_resolved_key(self, monkeypatch):
        monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
        port = FakePort(failing=set())
        router = _router_with(
            port,
            {
                "esfuerzo_bajo": {
                    "model": "openrouter/google/gemini-2.5-flash",
                    "api_base": "https://openrouter.ai/api/v1",
                    "api_key": "${OPENROUTER_API_KEY}",
                }
            },
        )

        await router.call_llm("esfuerzo_bajo", "hola")

        assert port.calls[0]["api_base"] == "https://openrouter.ai/api/v1"
        assert port.calls[0]["api_key"] == "sk-or-test"

    @pytest.mark.asyncio
    async def test_router_uses_openrouter_safety_net_when_chain_is_exhausted(self, monkeypatch):
        monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
        port = FakePort(failing={"openai/only"})
        router = _router_with(port, {"esfuerzo_bajo": {"model": "openai/only", "fallback": None}})

        text, model = await router.call_llm("esfuerzo_bajo", "hola")

        assert model == "openrouter/google/gemini-2.5-flash:free"
        assert port.calls[-1]["api_key"] == "sk-or-test"

    @pytest.mark.asyncio
    async def test_router_reraises_when_every_option_fails(self):
        port = FakePort(failing={"openai/only"})
        router = _router_with(port, {"esfuerzo_bajo": {"model": "openai/only", "fallback": None}})

        with pytest.raises(LLMCallError):
            await router.call_llm("esfuerzo_bajo", "hola")
