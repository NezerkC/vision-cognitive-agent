"""Chat-completion port and its OpenAI-compatible adapter.

Every provider Vision OS talks to (Ollama, LM Studio, OpenRouter, OpenAI, Anthropic, Gemini, Groq) exposes the
OpenAI Chat Completions API, so one adapter over the official `openai` SDK covers them all.

Model strings keep the `<provider>/<model-id>` convention used in config/llm_router.yaml, e.g.
`ollama/llama3.2:latest` or `openrouter/deepseek/deepseek-r1` (the model id may itself contain slashes).
Responses are the SDK objects unchanged: callers read `.choices[0].message.content`, `.tool_calls` and `.usage`.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlparse

import openai

logger = logging.getLogger("LLMClient")

_ENV_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Z][A-Z0-9_]*)")
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
# Sent where the server ignores authentication (local servers); the SDK refuses an empty key.
_LOCAL_PLACEHOLDER_KEY = "not-needed"


class LLMCallError(RuntimeError):
    """A chat completion could not be obtained (missing credentials, network or provider error)."""


@dataclass(frozen=True)
class _Provider:
    base_url: str | None  # None: the SDK default (api.openai.com, or OPENAI_BASE_URL)
    key_env: str | None
    local: bool = False
    append_v1: bool = False
    dropped_params: frozenset[str] = frozenset()


_PROVIDERS: dict[str, _Provider] = {
    "ollama": _Provider("http://localhost:11434", None, local=True, append_v1=True),
    "lm_studio": _Provider("http://localhost:1234/v1", "LMSTUDIO_API_KEY", local=True),
    "openrouter": _Provider("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "openai": _Provider(None, "OPENAI_API_KEY"),
    # Anthropic's OpenAI-compat layer rejects temperature<1 / top_p on Claude 4.7+ and only supports n == 1.
    "anthropic": _Provider(
        "https://api.anthropic.com/v1/", "ANTHROPIC_API_KEY", dropped_params=frozenset({"temperature", "top_p", "n"})
    ),
    "gemini": _Provider("https://generativelanguage.googleapis.com/v1beta/openai/", "GEMINI_API_KEY"),
    "groq": _Provider("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
}
_ALIASES = {"ollama_chat": "ollama", "lmstudio": "lm_studio"}
_OLLAMA_DUMMY_KEY = "ollama"


@dataclass(frozen=True)
class Endpoint:
    provider: str
    model: str
    base_url: str | None
    api_key: str


def resolve_api_key(value: str | None) -> str | None:
    """Resolve an `api_key` config value.

    Accepts an env var reference (`${OPENROUTER_API_KEY}` or `OPENROUTER_API_KEY`) or, discouraged, a raw key.
    An unresolved reference returns None so the placeholder text is never sent as a key.
    """
    if not value:
        return None
    match = _ENV_REFERENCE.fullmatch(value)
    if match:
        return os.environ.get(match.group(1) or match.group(2)) or None
    return value


def _is_loopback(base_url: str | None) -> bool:
    return bool(base_url) and (urlparse(base_url).hostname or "").lower() in _LOOPBACK_HOSTS


def resolve_endpoint(model: str, api_base: str | None = None, api_key: str | None = None) -> Endpoint:
    """Map a `<provider>/<model-id>` string (plus optional overrides) to the endpoint to call."""
    prefix, _, model_id = (model or "").partition("/")
    name = _ALIASES.get(prefix, prefix)
    provider = _PROVIDERS.get(name)
    if provider is None or not model_id:
        known = ", ".join(sorted(_PROVIDERS))
        raise ValueError(f"Model '{model}' must be '<provider>/<model-id>' with a known provider ({known}).")

    base_url = api_base.rstrip("/") if api_base else provider.base_url
    if provider.append_v1 and base_url:
        base_url = base_url.rstrip("/")
        if not base_url.endswith("/v1"):
            base_url += "/v1"

    key = api_key or (os.environ.get(provider.key_env) if provider.key_env else None)
    if not key:
        if name == "ollama":
            key = _OLLAMA_DUMMY_KEY
        elif provider.local or _is_loopback(base_url):
            key = _LOCAL_PLACEHOLDER_KEY
        else:
            raise LLMCallError(f"No API key for provider '{name}': set {provider.key_env} or configure api_key.")
    return Endpoint(provider=name, model=model_id, base_url=base_url, api_key=key)


class ChatCompletionPort(Protocol):
    """What the cognitive layer needs from an LLM provider."""

    async def complete(
        self,
        model: str,
        messages: list[dict],
        *,
        api_base: str | None = None,
        api_key: str | None = None,
        timeout: float | None = None,
        **params: Any,
    ) -> Any: ...

    def complete_sync(
        self,
        model: str,
        messages: list[dict],
        *,
        api_base: str | None = None,
        api_key: str | None = None,
        timeout: float | None = None,
        **params: Any,
    ) -> Any: ...


class OpenAICompatibleClient:
    """ChatCompletionPort over the official `openai` SDK, one cached SDK client per (base_url, api_key)."""

    def __init__(
        self,
        async_factory: Callable[..., Any] = openai.AsyncOpenAI,
        sync_factory: Callable[..., Any] = openai.OpenAI,
    ):
        self._factories = {"async": async_factory, "sync": sync_factory}
        self._clients: dict[tuple[str, str | None, str], Any] = {}

    def _prepare(self, kind: str, model: str, messages: list[dict], api_base, api_key, timeout, params):
        endpoint = resolve_endpoint(model, api_base=api_base, api_key=api_key)
        cache_key = (kind, endpoint.base_url, endpoint.api_key)
        client = self._clients.get(cache_key)
        if client is None:
            # Retries are off: the router owns fallback, and SDK retries would multiply long local timeouts.
            client = self._factories[kind](base_url=endpoint.base_url, api_key=endpoint.api_key, max_retries=0)
            self._clients[cache_key] = client

        dropped = _PROVIDERS[endpoint.provider].dropped_params
        request = {k: v for k, v in params.items() if k not in dropped}
        if endpoint.provider == "anthropic":
            response_format = request.get("response_format")
            if isinstance(response_format, dict) and response_format.get("type") != "json_schema":
                request.pop("response_format")  # the compat layer only accepts strict json_schema
        request = {"model": endpoint.model, "messages": messages, **request}
        if timeout is not None:
            request["timeout"] = timeout
        logger.debug("LLM call provider=%s base_url=%s model=%s", endpoint.provider, endpoint.base_url, endpoint.model)
        return endpoint, client, request

    async def complete(self, model, messages, *, api_base=None, api_key=None, timeout=None, **params):
        endpoint, client, request = self._prepare("async", model, messages, api_base, api_key, timeout, params)
        try:
            return await client.chat.completions.create(**request)
        except openai.OpenAIError as exc:
            raise LLMCallError(f"{endpoint.provider} call failed for '{endpoint.model}': {exc}") from exc

    def complete_sync(self, model, messages, *, api_base=None, api_key=None, timeout=None, **params):
        endpoint, client, request = self._prepare("sync", model, messages, api_base, api_key, timeout, params)
        try:
            return client.chat.completions.create(**request)
        except openai.OpenAIError as exc:
            raise LLMCallError(f"{endpoint.provider} call failed for '{endpoint.model}': {exc}") from exc


default_client: ChatCompletionPort = OpenAICompatibleClient()


def get_llm_client() -> ChatCompletionPort:
    """The process-wide port; looked up at call time so tests can swap `default_client`."""
    return default_client
