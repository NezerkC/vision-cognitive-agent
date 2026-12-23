import asyncio
import json
import logging
import os
import sys
import time

import yaml

from cognitivo import llm_client
from cognitivo.gestor_modelos_locales import pull_model_if_missing
from cognitivo.llm_client import ChatCompletionPort, resolve_api_key
from cognitivo.modelo_vision import HARDWARE_CONFIG_PATH, image_message, resolve_vision_model
from core import paths
from core.adapters.confidence import DefaultConfidenceScorer
from core.basal_ganglia import BasalGanglia
from core.cascade import run_cascade
from core.domain.basal_ganglia import classify_task
from core.domain.cascade import CascadeResult, Outcome, Rung
from core.domain.context_budget import fit_messages
from core.domain.homeostasis import Setpoints, local_skip_reason
from core.domain.thalamus import ThalamusConfig
from core.homeostasis import Homeostat, get_default_homeostat
from core.ports.confidence import ConfidenceScorer
from core.thalamus import Thalamus

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] LobeFrontal: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("LLMRouter")

CONFIG_PATH = str(paths.config_path("llm_router.yaml"))
EFFORT_LEVELS_PATH = str(paths.config_path("effort_levels.json"))
EMOTIONS_PATH = str(paths.config_path("emotions.json"))
# Local vision models load slowly on the first image; cloud ones answer well within this.
VISION_TIMEOUT_SECONDS = 180.0

__all__ = ["LLMRouter", "enrutar_peticion", "resolve_api_key"]

_LOCAL_HOSTS = ("localhost:11434", "localhost:1234", "127.0.0.1:11434", "127.0.0.1:1234")
_DEFAULT_CONFIDENCE_THRESHOLD = 0.6


class LocalModelSkippedError(RuntimeError):
    """Homeostasis vetoed a local model; handled like a failure for fallback, but not recorded as one."""


def _is_local(model_name: str, api_base: str | None) -> bool:
    return model_name.startswith("ollama/") or any(h in (api_base or "").lower() for h in _LOCAL_HOSTS)


def _as_gb(value) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        logger.warning(f"Ignoring invalid memory_gb value: {value!r}")
        return None


class LLMRouter:
    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 5000,
        llm: ChatCompletionPort | None = None,
        homeostat: Homeostat | None = None,
        confidence: ConfidenceScorer | None = None,
        basal_ganglia: BasalGanglia | None = None,
    ):
        self.host = host
        self.port = port
        self._llm = llm
        self.homeostat = homeostat or get_default_homeostat()
        self.confidence = confidence or DefaultConfidenceScorer()
        self.basal_ganglia = basal_ganglia  # built lazily from config when `basal_ganglia.enabled`
        self.last_cascade: CascadeResult | None = None  # cheap to inspect: rung trail of the last cascade
        self.config = {}
        self.pending_searches = {}  # request_id -> asyncio.Future
        self.thalamus = Thalamus(self.homeostat.regulate)  # config refreshed per request from `thalamus`
        self.load_config()

    def load_config(self):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                self.config = yaml.safe_load(f)
            logger.info("Configuration loaded successfully.")
        except Exception as e:
            logger.error(f"Failed to load router config: {e}")
        homeostasis_cfg = (self.config or {}).get("homeostasis")
        if homeostasis_cfg:
            self.homeostat.setpoints = Setpoints.from_mapping(homeostasis_cfg.get("setpoints"))
        self.benchmarks = {}
        try:
            benchmark_path = str(paths.config_path("model_benchmarks.json"))
            if os.path.exists(benchmark_path):
                with open(benchmark_path, encoding="utf-8") as f:
                    self.benchmarks = json.load(f)
                logger.info(f"Loaded {len(self.benchmarks)} model benchmarks.")
        except Exception as e:
            logger.warning(f"Could not load model benchmarks: {e}")

    @property
    def llm(self) -> ChatCompletionPort:
        return self._llm or llm_client.get_llm_client()

    def get_model_config(self, effort: str) -> dict:
        strategy = self.config.get("routing_strategy")
        strategies = self.config.get("strategies", {})
        if strategy and strategy in strategies:
            logger.info(f"Routing using strategy: '{strategy}'")
            return strategies[strategy].get(effort, {})

        # Fallback to old flat models block if strategy is missing
        models_cfg = self.config.get("models", {})
        return models_cfg.get(effort, {})

    async def call_llm(self, effort: str, prompt: str) -> tuple[str, str]:
        """
        Calls the model for the given effort level. Falls back recursively if it fails, and raises the last
        error when no model answers.
        With a `cascade` ladder configured for this effort, climbs it cheapest first and escalates only on
        low confidence (provider errors keep using the fallback chain of each rung).
        Returns: (response_text, model_name_used)
        """
        cascade_cfg = (self.config or {}).get("cascade") or {}
        ladder = (cascade_cfg.get("ladders") or {}).get(effort) or cascade_cfg.get("default")
        bandit = self._bandit()
        task = classify_task(effort, prompt) if bandit else None
        if ladder:
            threshold = float(cascade_cfg.get("confidence_threshold", _DEFAULT_CONFIDENCE_THRESHOLD))
            return await self._call_cascade(list(ladder), threshold, prompt, task)
        arms = ((self.config.get("basal_ganglia") or {}).get("arms") or {}).get(effort) if bandit else None
        if arms:
            return await self._call_learned(task, effort, list(arms), prompt)
        text, model, _ = await self._call_entry(effort, prompt)
        return text, model

    def _bandit(self) -> BasalGanglia | None:
        """The basal ganglia when `basal_ganglia.enabled` is set in config; ``None`` keeps legacy routing."""
        cfg = (self.config or {}).get("basal_ganglia") or {}
        if not cfg.get("enabled"):
            return None
        if self.basal_ganglia is None:
            self.basal_ganglia = BasalGanglia.from_config(cfg)
        return self.basal_ganglia

    def _observe(self, task: str, arm: str, success: bool, latency_s=None, confidence=None) -> None:
        value = self.basal_ganglia.observe(task, arm, success, latency_s, confidence)
        logger.info(f"Basal ganglia: {task} -> {arm} reward {value:.2f}")

    def _own_model(self, entry: str, model: str | None) -> bool:
        """An arm only earns credit when its own model answered, not its fallback chain."""
        return model == (self.get_model_config(entry) or {}).get("model")

    async def _call_learned(self, task: str, effort: str, arms: list[str], prompt: str) -> tuple[str, str]:
        """Let the bandit pick which admissible entry to try first; the requested entry stays the fallback."""
        chosen = self.basal_ganglia.choose(task, tuple(self._rung(e) for e in arms), self.homeostat.regulate())
        if chosen is None:
            text, model, _ = await self._call_entry(effort, prompt)
            return text, model
        logger.info(f"Basal ganglia chose '{chosen.name}' for {task}")
        started = time.monotonic()
        try:
            text, model, response = await self._call_entry(chosen.name, prompt)
        except Exception:
            self._observe(task, chosen.name, False)
            if chosen.name == effort:
                raise
            text, model, _ = await self._call_entry(effort, prompt)
            return text, model
        own = self._own_model(chosen.name, model)
        confidence = self.confidence.score(response) if own else None
        self._observe(task, chosen.name, own, time.monotonic() - started, confidence)
        return text, model

    def _rung(self, effort: str) -> Rung:
        cfg = self.get_model_config(effort) or {}
        local = _is_local(cfg.get("model") or "", cfg.get("api_base"))
        return Rung(effort, local=local, memory_gb=_as_gb(cfg.get("memory_gb")))

    async def _call_cascade(
        self, ladder: list[str], threshold: float, prompt: str, task: str | None = None
    ) -> tuple[str, str]:
        """With ``task`` the basal ganglia picks the starting rung; cheaper rungs below it are not tried."""
        latencies: dict[str, float] = {}

        async def ask(rung: Rung):
            started = time.monotonic()
            answer = await self._call_entry(rung.name, prompt)
            latencies[rung.name] = time.monotonic() - started
            return answer

        regulation = self.homeostat.regulate()
        rungs = tuple(self._rung(e) for e in ladder)
        chosen = self.basal_ganglia.choose(task, rungs, regulation) if task else None
        if chosen is not None:
            logger.info(f"Basal ganglia starts the cascade at '{chosen.name}' for {task}")
            rungs = rungs[rungs.index(chosen) :]
        try:
            result = await run_cascade(rungs, threshold, regulation, ask, self.confidence.score)
        except Exception:
            if chosen is not None:
                self._observe(task, chosen.name, False)
            raise
        if chosen is not None:
            first = next(a for a in result.trail if a.rung == chosen.name)
            own = first.outcome is Outcome.ANSWERED and self._own_model(chosen.name, first.model)
            self._observe(task, chosen.name, own, latencies.get(chosen.name), first.confidence if own else None)
        self.last_cascade = result
        steps = " -> ".join(
            f"{a.rung}({a.outcome.value}{'' if a.confidence is None else f' {a.confidence:.2f}'})" for a in result.trail
        )
        logger.info(f"Cascade trail: {steps}; stop={result.stop_reason}; max_retries={regulation.max_retries}")
        return result.answer, result.model

    async def _call_entry(self, effort: str, prompt: str) -> tuple[str, str, object]:
        """One config entry with its provider fallback chain. Returns (text, model_used, raw_response)."""
        model_cfg = self.get_model_config(effort)
        if not model_cfg:
            raise ValueError(f"No configuration found for effort level: {effort}")

        model_name = model_cfg.get("model")
        fallback = model_cfg.get("fallback")

        # Load effort levels default parameters
        temp = 0.5
        max_tokens = 512
        try:
            if os.path.exists(EFFORT_LEVELS_PATH):
                with open(EFFORT_LEVELS_PATH, encoding="utf-8") as f:
                    el_data = json.load(f)
                    effort_cfg = el_data.get(effort, {})
                    temp = effort_cfg.get("temperature", temp)
                    max_tokens = effort_cfg.get("max_tokens", max_tokens)
        except Exception as e:
            logger.warning(f"Failed to load effort levels config: {e}")

        # Load emotions and override temperature
        try:
            if os.path.exists(EMOTIONS_PATH):
                with open(EMOTIONS_PATH, encoding="utf-8") as f:
                    em_data = json.load(f)
                    estado = em_data.get("estado", "neutral").lower()
                    if estado in ["intriga", "creativo"]:
                        temp = 0.8
                        logger.info(f"Emotional override: state '{estado}' forced temperature to 0.8")
                    elif estado == "lógico":
                        temp = 0.0
                        logger.info(f"Emotional override: state '{estado}' forced temperature to 0.0")
        except Exception as e:
            logger.warning(f"Failed to load emotions config: {e}")

        api_base = model_cfg.get("api_base")
        es_local = _is_local(model_name, api_base)
        skip_reason = None
        if es_local:
            skip_reason = local_skip_reason(self.homeostat.regulate(), _as_gb(model_cfg.get("memory_gb")))
            if skip_reason:
                logger.warning(f"Homeostasis skipped local model {model_name}: {skip_reason}")

        # Ensure local model is downloaded if it is an Ollama model
        if model_name.startswith("ollama/") and not skip_reason:
            pulled_ok = await pull_model_if_missing(model_name, mock=False)
            if not pulled_ok:
                logger.warning(f"Failed to verify local model '{model_name}' presence.")

        api_key = resolve_api_key(model_cfg.get("api_key"))

        if not skip_reason:
            logger.info(
                f"Attempting LLM call using model: {model_name} (Effort: {effort}, Temp: {temp}, MaxTokens: {max_tokens})"
            )

        try:
            if skip_reason:
                raise LocalModelSkippedError(skip_reason)
            # API base/key overrides from config (e.g. LM Studio's local server)
            kwargs = {}
            if api_base:
                kwargs["api_base"] = api_base
            if api_key:
                kwargs["api_key"] = api_key
            if model_cfg.get("logprobs"):  # opt-in: only for providers known to return them
                kwargs["logprobs"] = True
                kwargs["top_logprobs"] = 1

            timeout_segundos = 30.0
            if es_local:
                # Resolve base model name (without 'ollama/' prefix if saved that way)
                base_model = model_name[7:] if model_name.startswith("ollama/") else model_name
                # Check if we have a measured benchmark for this model
                benchmark_data = self.benchmarks.get(base_model) or self.benchmarks.get(model_name)
                if benchmark_data and benchmark_data.get("status") == "success":
                    measured_time = float(benchmark_data.get("time_seconds", 30.0))
                    # Allow 2.5x the measured benchmark time as timeout buffer, minimum 45 seconds
                    timeout_segundos = max(measured_time * 2.5, 45.0)
                    logger.info(
                        f"Using dynamic benchmarked timeout: {timeout_segundos:.2f}s for local model {model_name} (measured={measured_time:.2f}s)"
                    )
                else:
                    timeout_segundos = 300.0  # Default generous timeout for unbenchmarked local models
                    logger.info(f"No benchmark found for local model {model_name}. Defaulting to {timeout_segundos}s.")
            else:
                logger.info(f"Timeout configured as {timeout_segundos}s for cloud model {model_name}.")

            response = await self._complete_recorded(
                model_name,
                es_local,
                prompt,
                timeout=timeout_segundos,
                temperature=temp,
                max_tokens=max_tokens,
                **kwargs,
            )
            return response.choices[0].message.content, model_name, response

        except Exception as e:
            logger.warning(f"Failed LLM call for model {model_name}: {e}")
            if fallback:
                logger.info(f"Falling back from '{effort}' to '{fallback}'...")
                try:
                    return await self._call_entry(fallback, prompt)
                except Exception as fb_err:
                    logger.warning(f"Fallback '{fallback}' also failed: {fb_err}")

            # If the strategy/model call failed completely, attempt to fall back to OpenRouter API
            if "openrouter" not in model_name.lower():
                logger.warning("Local LLM call failed. Attempting global safety fallback to OpenRouter API...")
                or_key = os.environ.get("OPENROUTER_API_KEY")
                if or_key:
                    try:
                        logger.info("Calling OpenRouter fallback: google/gemini-2.5-flash:free")
                        response = await self._complete_recorded(
                            "openrouter/google/gemini-2.5-flash:free",
                            False,
                            prompt,
                            timeout=20.0,
                            temperature=temp,
                            max_tokens=max_tokens,
                            api_base="https://openrouter.ai/api/v1",
                            api_key=or_key,
                        )
                        logger.info("Successfully recovered using OpenRouter fallback!")
                        return response.choices[0].message.content, "openrouter/google/gemini-2.5-flash:free", response
                    except Exception as or_err:
                        logger.error(f"OpenRouter fallback also failed: {or_err}")
                else:
                    logger.warning("OPENROUTER_API_KEY not found in environment. Cannot perform OpenRouter fallback.")

            raise e

    async def _complete_recorded(self, model_name: str, local: bool, prompt: str | list[dict], **kwargs):
        """Call the provider and feed the outcome (latency, success, tokens) into interoception.

        ``prompt`` is a single user turn or a full message history; a history is trimmed (oldest
        non-system turns first) to the homeostatic ``context_tokens`` budget.
        """
        messages = [{"role": "user", "content": prompt}] if isinstance(prompt, str) else list(prompt)
        if len(messages) > 1:
            budget = self.homeostat.regulate().context_tokens
            messages, dropped = fit_messages(messages, budget)
            if dropped:
                logger.info(f"Context budget {budget} tokens: dropped {dropped} oldest message(s) for {model_name}")
        telemetry = self.homeostat.telemetry
        started = time.monotonic()
        try:
            response = await self.llm.complete(model_name, messages, **kwargs)
        except Exception:
            telemetry.record(model=model_name, local=local, latency_s=time.monotonic() - started, success=False)
            raise
        tokens = getattr(getattr(response, "usage", None), "total_tokens", 0) or 0
        telemetry.record(
            model=model_name, local=local, latency_s=time.monotonic() - started, success=True, tokens=tokens
        )
        return response

    def _thalamus(self) -> Thalamus | None:
        """Context gate for the graph (section 5); ``thalamus.enabled: false`` turns it off."""
        self.thalamus.config = ThalamusConfig.from_mapping((self.config or {}).get("thalamus"))
        return self.thalamus if self.thalamus.active else None

    async def publish_log(self, writer, message: str):
        event = {"action": "publish", "topic": "canal.sistema.contexto_actual", "data": {"contexto": message}}
        try:
            writer.write((json.dumps(event) + "\n").encode("utf-8"))
            await writer.drain()
        except Exception as e:
            logger.error(f"Failed to publish log: {e}")

    async def perform_memory_search(
        self, request_id: str, query: str, emotion_filter: str = "neutral", top_n: int | None = None
    ) -> list:
        """
        Publishes a search request to the LanceDB manager and awaits the response.
        top_n defaults to 3; the graph widens it only when the thalamus packs the results into a budget.
        """
        if not hasattr(self, "active_writer") or not self.active_writer:
            logger.warning("No active broker connection for memory search.")
            return []

        search_future = asyncio.get_running_loop().create_future()
        self.pending_searches[request_id] = search_future

        search_msg = {
            "action": "publish",
            "topic": "canal.memoria",
            "data": {
                "action": "buscar",
                "request_id": request_id,
                "query": query,
                "top_n": top_n or 3,
                "emotion_filter": emotion_filter,
            },
        }
        try:
            self.active_writer.write((json.dumps(search_msg) + "\n").encode("utf-8"))
            await self.active_writer.drain()
            results = await asyncio.wait_for(search_future, timeout=4.0)
            return results
        except Exception as e:
            logger.error(f"Memory search error: {e}")
            return []

    async def run(self):
        while True:
            try:
                logger.info("Connecting to event broker...")
                reader, writer = await asyncio.open_connection(self.host, self.port)
                logger.info("Connected to event broker.")
                self.active_writer = writer

                # Subscribe to relevant topics including memory responses
                subscribe_msg = (
                    json.dumps(
                        {
                            "action": "subscribe",
                            "topics": ["canal.cognitivo.peticion", "canal.memoria.respuesta", "system"],
                        }
                    )
                    + "\n"
                )
                writer.write(subscribe_msg.encode("utf-8"))
                await writer.drain()

                while True:
                    line = await reader.readline()
                    if not line:
                        logger.warning("Broker closed connection.")
                        break

                    try:
                        event = json.loads(line.decode("utf-8").strip())
                    except json.JSONDecodeError:
                        continue

                    topic = event.get("topic")
                    data = event.get("data", {})

                    if topic == "system" and data.get("action") == "reload_config":
                        logger.info("System configuration reload signal received. Reloading router configuration.")
                        self.load_config()
                        continue

                    if topic == "system" and data.get("action") == "purge":
                        logger.warning("System purge signal received. Resetting state.")
                        continue

                    if topic == "canal.memoria.respuesta":
                        req_id = data.get("request_id")
                        if req_id in self.pending_searches:
                            future = self.pending_searches.pop(req_id)
                            if not future.done():
                                future.set_result(data.get("results", []))
                        continue

                    if topic == "canal.cognitivo.peticion":
                        request_id = data.get("request_id")
                        prompt = data.get("prompt")
                        effort = data.get("esfuerzo_requerido", "esfuerzo_bajo")
                        image_base64 = data.get("image_base64")

                        if not request_id or not prompt:
                            logger.error("Received malformed request event.")
                            continue

                        # Process prompt asynchronously to not block event loop
                        asyncio.create_task(self.process_request(writer, request_id, prompt, effort, image_base64))

            except Exception as e:
                logger.error(f"Error in LLM Router loop: {e}. Retrying connection in 5 seconds...")
                await asyncio.sleep(5)

    async def call_vision_llm(self, prompt: str, image_base64: str) -> tuple[str, str]:
        """Sends the prompt and the image to the configured vision model. Raises when it is missing or fails."""
        vision = resolve_vision_model(HARDWARE_CONFIG_PATH)
        kwargs = {}
        if vision.api_base:
            kwargs["api_base"] = vision.api_base
        if vision.api_key:
            kwargs["api_key"] = vision.api_key
        logger.info(f"Analysing image with vision model {vision.model}")
        response = await self._complete_recorded(
            vision.model,
            _is_local(vision.model, vision.api_base),
            [image_message(prompt, image_base64)],
            timeout=VISION_TIMEOUT_SECONDS,
            **kwargs,
        )
        return response.choices[0].message.content, vision.model

    async def process_request(self, writer, request_id: str, prompt: str, effort: str, image_base64: str | None = None):
        try:
            if image_base64:
                # The text graph cannot see images; send them straight to the vision model.
                response_text, model_used = await self.call_vision_llm(prompt, image_base64)
            else:
                await self.publish_log(
                    writer, "🤖 [Lóbulo Frontal] Procesando petición en Tren de Información (Grafo)..."
                )

                # Execute StateGraph from orquestador_graph
                from cognitivo.orquestador_graph import ejecutar_orquestador_graph

                response_text = await ejecutar_orquestador_graph(
                    prompt, request_id, memory_search=self.perform_memory_search, thalamus=self._thalamus()
                )
                model_used = "LangGraph StateGraph (Orquestador)"

            response_event = {
                "action": "publish",
                "topic": "canal.cognitivo.respuesta",
                "data": {
                    "request_id": request_id,
                    "response": response_text,
                    "model_used": model_used,
                    "status": "success",
                },
            }
        except Exception as e:
            logger.error(f"All LLM attempts failed for request {request_id}: {e}")
            response_event = {
                "action": "publish",
                "topic": "canal.cognitivo.respuesta",
                "data": {"request_id": request_id, "error": str(e), "status": "failed"},
            }

        try:
            payload = json.dumps(response_event) + "\n"
            writer.write(payload.encode("utf-8"))
            await writer.drain()
        except Exception as e:
            logger.error(f"Failed to publish response to broker: {e}")


# ---------------------------------------------------------------------------
# Helper function: enrutar_peticion — llama al LLM sin instanciar el router
# ---------------------------------------------------------------------------
_global_router: LLMRouter | None = None


async def enrutar_peticion(prompt: str, esfuerzo: str = "esfuerzo_bajo") -> str:
    """
    Función módulo-level para llamar al LLM desde cualquier agente.

    Args:
        prompt: El texto a enviar al modelo.
        esfuerzo: "esfuerzo_bajo", "esfuerzo_medio", o "esfuerzo_alto".

    Returns:
        El texto de respuesta del modelo.

    Raises:
        El error del último modelo intentado cuando ninguno responde; nunca lo devuelve como si fuera la respuesta.
    """
    global _global_router
    if _global_router is None:
        _global_router = LLMRouter()
    respuesta, _modelo = await _global_router.call_llm(esfuerzo, prompt)
    return respuesta


if __name__ == "__main__":
    router = LLMRouter()
    try:
        asyncio.run(router.run())
    except KeyboardInterrupt:
        logger.info("Lóbulo Frontal (LLM Router) stopped.")
