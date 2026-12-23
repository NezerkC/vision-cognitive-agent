# Neuromimetic Harness: Roadmap

Vision OS names its modules after brain regions, but today the names do not drive behavior. This
roadmap turns the metaphor into a **closed control loop**: sense the body, compare it with setpoints,
regulate behavior, and learn from outcomes.

```
 sensors ──> Interoception ──> Homeostasis ──> Regulation ──> Router / Context / Tools
   ^                                                                 │
   └──────────── telemetry (latency, errors, tokens, outcome) <───────┘
```

**Motivating incident.** Local models failed with `cudaMalloc` OOM while the GPU had 14 GB free,
because Windows commit memory (`CommitLimit - CommitTotal`) was nearly exhausted. Nothing noticed;
the router silently fell back to the cloud.

## Architecture rules

- **Domain is pure** (`core/domain/*`): dataclasses and functions, no I/O, table-driven tests.
- **Ports** (`core/ports/*`) are `Protocol`s; **adapters** (`core/adapters/*`) do I/O and never raise
  to callers. A missing sensor degrades to `None`, never to an exception.
- **Application services** (`core/*.py`) wire ports to domain policy and are injected into callers.
- Frozen-build safety: nothing senses or writes at import time; data paths only via `core/paths.py`.
- No new runtime dependency unless a mechanism cannot work without it.

## Status

| # | Mechanism | Brain analogue | Phase | Status |
|---|-----------|----------------|-------|--------|
| 1 | Interoception | insula | 1 | **Implemented** |
| 2 | Homeostasis | hypothalamus | 1 | **Implemented** |
| 3 | Surprise-driven model cascade | prediction error | 2 | **Implemented** |
| 4 | Learned model/tool selection | basal ganglia | 2 | **Implemented** (models) |
| 5 | Salience-based context budget | thalamus | 3 | **Implemented** (graph) |
| 6 | Sleep consolidation | hippocampus | 3 | Planned |
| 7 | Skill library | cerebellum | 4 | Planned |
| 8 | Safety classifier | amygdala | 4 | Planned |

---

## 1. Interoception (implemented)

- **Problem.** `cognitivo/llm_router.py` tried local models blind: no view of commit charge, RAM,
  VRAM, latency or error rate. `cognitivo/gestor_llamacpp.py::obtener_telemetria_sistema` collects
  RAM/VRAM for the GUI only, and ignores commit, which was the real constraint.
- **Mechanism.** `ResourceSensorPort` -> `SystemResourceSensor` (psutil RAM, `GetPerformanceInfo`
  commit on Windows, NVML VRAM only if `pynvml` is already installed). `PerformanceTelemetryPort` ->
  `RollingPerformanceTelemetry` (bounded, thread-safe, 300 s window) fed by the router on every call.
- **Inputs/outputs.** In: OS counters, call outcomes. Out: `BodySignals` (free commit/RAM/VRAM GB,
  latency p50/p95, error rate, tokens, calls in window, consecutive local failures).
- **Acceptance.** Sensors never raise (failing probes -> `None`); percentiles and breaker counts are
  deterministic under a fake clock; real read matches WMI `FreeVirtualMemory` within noise.
- **Files.** `core/domain/homeostasis.py`, `core/ports/interoception.py`,
  `core/adapters/resource_sensor.py`, `core/adapters/performance_telemetry.py`.

## 2. Homeostasis (implemented)

- **Problem.** `config/emotions.json` is `{estado, intensidad}` typed by a tool
  (`cognitivo/skills/sistema_emocional.py`); it only nudges temperature in the router and a prompt
  line. It reflects nothing real. `core/domain/emotions.py::EmotionalState` is unused by behavior.
- **Mechanism.** Pure `regulate(BodySignals, Setpoints) -> Regulation`. Each signal maps to a level
  (calm 0 / strained 1 / stressed 2 / exhausted 3); the worst level wins.

  | State | Trigger (defaults) | allow_local | context_tokens | max_retries | intensity |
  |-------|--------------------|-------------|----------------|-------------|-----------|
  | calm | no pressure | yes | 8192 | 2 | 0.00 |
  | strained | commit < 8 GB, RAM < 4 GB, p95 >= 30 s, errors >= 20 % | yes | 4096 | 1 | 0.33 |
  | stressed | commit < 4 GB, RAM < 2 GB, p95 >= 90 s, errors >= 50 %, >= 3 consecutive local failures | yes (no, if breaker open) | 2048 | 1 | 0.67 |
  | exhausted | commit < 1.5 GB or RAM < 0.75 GB | no | 2048 | 0 | 1.00 |

  `max_local_model_gb = free_commit - 1 GB headroom` (no commit sensor: `free_RAM + free_VRAM - 1`;
  no sensor at all: unbounded). Error rate counts only with >= 3 calls in the window. The local
  circuit breaker half-opens by itself: failures age out of the 300 s window.
- **Integration.** `LLMRouter(homeostat=...)` asks homeostasis before each local entry. A local entry
  may declare `memory_gb`; it is skipped (one WARNING line with the reason) when
  `memory_gb > max_local_model_gb` or `allow_local` is false, and the normal fallback chain runs. A
  skip is not recorded as a failure. Setpoints are overridable under `homeostasis.setpoints` in
  `config/llm_router.yaml`.
- **Surface.** `/api/health` keeps `emotion: {estado, intensidad}` (now `calm|strained|stressed|exhausted`)
  and adds `homeostasis: {signals, regulation}`. The WebSocket telemetry loop uses the same readout.
- **Acceptance.** Policy table tests; router tests with fake sensor/LLM prove skip, legacy behavior
  without `memory_gb`, and telemetry feed; health returns valid JSON (`allow_nan=False`).
- **Known limits.** `max_retries` bounds cascade escalations and `context_tokens` trims message
  histories (section 3) and bounds the graph's gathered context (section 5).
  Telemetry is per process: under the multi-process watchdog (`core/main.py`) the gateway sees fresh
  resource signals but not the router's call history; the in-process orchestrator
  (`core/orchestrator.py`) shares one homeostat.

## 3. Surprise-driven model cascade (implemented)

- **Problem.** Effort level is chosen up front (`esfuerzo_bajo|medio|alto`); a hard question on the
  small model is never escalated, an easy one on the large model wastes tokens.
- **Mechanism.** FrugalGPT-style cascade. Pure `next_step(rungs, trail, threshold, regulation)` in
  `core/domain/cascade.py`; `run_cascade` (`core/cascade.py`) loops it over an injected `ask(rung)`
  and a `ConfidenceScorer` (`core/ports/confidence.py`). Decision rules:
  - rungs run cheapest first; stop as soon as confidence >= threshold (or is unknown, `None`);
  - escalate only on low confidence, at most `regulation.max_retries` times (`0` = single shot);
  - local rungs vetoed by homeostasis (`local_skip_reason`) are skipped and appear in the trail;
  - a provider error is not low confidence: each rung keeps its own fallback chain inside
    `_call_entry`; if the rung still fails it is recorded as `error` and the next rung runs without
    consuming an escalation; if no rung answers, the last error is raised;
  - when nothing is confident, the most confident answer wins (ties go to the larger rung).
- **Confidence** (`core/adapters/confidence.py`). `DefaultConfidenceScorer`: heuristic red flags
  (empty answer, `finish_reason == "length"`, uncertainty/refusal markers in the first 300 chars,
  English and Spanish) score 0.0/0.2/0.3; otherwise `exp(mean token logprob)` when the provider
  returned logprobs; otherwise a neutral 0.8. No extra LLM calls. TODO: verifier/self-consistency.
- **Logprobs.** Opt-in per entry with `logprobs: true` (sends `logprobs=true, top_logprobs=1`).
  OpenAI returns `choices[0].logprobs.content[*].logprob`; llama.cpp server returns the same shape
  for non-streaming chat (its source maps `top_logprobs` to `n_probs`, so `1` keeps it small; `0`
  would return none). Ollama's OpenAI-compat docs still list logprobs as unsupported although its
  source attaches them when present: leave the flag off for Ollama unless verified on your version.
  Anthropic/Gemini compat layers: not verified, keep off.
- **Context budget.** `core/domain/context_budget.py::fit_messages` drops the oldest non-system
  turns until the chars/4 estimate fits `regulation.context_tokens` (system and latest turn always
  kept; one INFO line per trim). Applied in `LLMRouter._complete_recorded` to message histories.
- **Config.** Optional `cascade` block in `config/llm_router.yaml` (`confidence_threshold`, default
  0.6; `ladders` per effort; `default` ladder). Rungs are effort keys of the active strategy, so they
  reuse `api_base`, `memory_gb`, `api_key`, `fallback`. No block = previous behavior. `mock=True`
  bypasses the cascade.
- **Observability.** Every rung call is recorded in telemetry via `_complete_recorded`; one INFO
  `Cascade trail: ...` line per cascade; `LLMRouter.last_cascade` (`CascadeResult.to_dict()`).
- **Known limits.** Current callers (`enrutar_peticion`) send one user turn, so the context budget
  only bites for history callers and never truncates the latest turn. Keyword markers can misfire
  (e.g. a legitimate "no puedo" near the start). A rung whose fallback chain lands on a cheaper entry
  is still reported under the rung's name (the model id is exact). Cost reduction on an eval set is
  not measured yet. Telemetry stores latency/success/tokens, not confidence.

## 4. Basal ganglia: learned model selection (implemented)

- **Problem.** `strategies` in `config/llm_router.yaml` are static; `config/model_benchmarks.json`
  only tunes timeouts. Nothing learns which entry actually works for which kind of request.
- **Mechanism.** Thompson-sampling bandit per (task type, arm) in `core/domain/basal_ganglia.py`;
  arms are router entries (`Arm` = cascade `Rung`: name, local, memory_gb). Rules:
  - posteriors are Beta(alpha, beta), prior Beta(1, 1) (`prior`); unseen arms use the prior;
  - `choose(arms, posteriors, rng, regulation)` first drops arms homeostasis vetoes
    (`local_skip_reason`), then draws one sample per admissible arm; the highest draw wins (ties go to
    the earlier, cheaper arm); no admissible arm -> `None` and the router routes as before;
  - `update(posterior, reward, config)` discounts old evidence towards the prior
    (`x = prior + decay * (x - prior)`, default `decay` 0.98, so ~50 outcomes of memory per arm),
    then adds the fractional reward (`alpha += r`, `beta += 1 - r`); rewards are clamped to [0, 1],
    NaN counts as 0. The discount is applied only to the arm that was played;
  - the RNG is injected (`random.Random`), so seeded runs are deterministic.
- **Reward.** `reward(success, latency_s, confidence, weights)`: failure (or an answer that came from
  the arm's fallback chain, not its own model) is 0. Otherwise a renormalized weighted mean of success
  (1.0, `w_success` 0.2), latency score (1 within `latency_slo_s` 15 s, else `slo / latency`;
  `w_latency` 0.3) and confidence from the `ConfidenceScorer` (`w_confidence` 0.5). Unknown latency or
  confidence drop out of the weighting.
- **Task typing.** `classify_task(effort, prompt)` -> `<effort>:<chat|code|long>`: regex code markers
  (fences, tracebacks, `def`/`class`/`import`), `long` above 2000 chars, else `chat`. For histories
  the latest user turn is classified. No LLM call.
- **Integration.** Optional `basal_ganglia` block in `config/llm_router.yaml` (commented example, not
  enabled). With `enabled: true`:
  - effort with a cascade ladder: the bandit picks the starting rung; rungs below it are not tried,
    escalation above it is unchanged. The starting rung is rewarded from its own trail attempt;
  - effort listed under `arms`: the bandit picks which admissible entry to call first; if that entry
    (with its fallback chain) raises, the requested entry is called as before;
  - otherwise, `mock=True`, or the block absent/disabled: routing is exactly unchanged.
  `LLMRouter(basal_ganglia=...)` injects a service (`core/basal_ganglia.py`); otherwise one is built
  lazily from config on first use (prior/decay/reward are read then; `arms` are re-read every call).
- **Persistence.** `PosteriorStorePort` (`core/ports/basal_ganglia.py`) ->
  `JsonPosteriorStore` (`core/adapters/posterior_store.py`) at `paths.data_path("basal_ganglia.json")`,
  resolved at use, never at import. Loaded on first choice/outcome; written every `persist_every`
  outcomes (default 5) via temp file + `os.replace`. Missing file -> fresh posteriors; corrupt or
  invalid file -> fresh posteriors and one WARNING per path and process; save errors are logged, never
  raised.
- **Surface.** `/api/health` adds `basal_ganglia: {task_type: {arm: {mean, pulls}}}` read from the
  store (works across processes), or `null` when nothing is persisted. One INFO line per choice and
  per outcome (`Basal ganglia: <task> -> <arm> reward <r>`).
- **Acceptance.** Seeded simulation (true rates 0.8 vs 0.3, 500 rounds): the better arm is chosen in
  >= 85 % of rounds and >= 90 % of the last 200 (observed ~97-99 % across seeds), regret falls; a
  vetoed arm is never chosen even with the best posterior; missing/corrupt store loads fresh without
  raising; existing router tests pass with the block absent.
- **Known limits.** Tools are not arms yet (models only). Up to `persist_every - 1` outcomes are lost
  on a crash. Several processes writing the same store overwrite each other (last write wins).
  Unplayed arms keep their (possibly stale) posterior until played; homeostasis vetoes cover
  resource-driven changes. Confidence is the heuristic scorer of section 3, not user feedback.
  Prior/decay/reward changes need a restart (the service is built once).

## 5. Thalamus: salience-based context budget (implemented)

- **Problem.** `cognitivo/orquestador_graph.py` appended memory hits (fixed `top_n=3`) and tool
  outputs as `vagones_informacion` with no token budget; under pressure the prompt did not shrink.
- **Mechanism.** Pure `core/domain/thalamus.py`. A `ContextItem` has id, text, source
  (`memory|tool|notebook|system`), similarity 0..1, age in seconds, `pinned` flag and emotional weight
  0..1 (unknown signals are `None`; out-of-range values are clamped, NaN counts as unknown).

  ```
  salience = sum(w_k * s_k) / sum(w_k)   over known signals k in {similarity, recency, emotion}
             (= neutral 0.5 when none is known) + pinned_bonus if pinned
  recency  = 0.5 ** (age_s / half_life_s)
  ```

  Defaults (`SalienceWeights`): `w_similarity` 0.6, `w_recency` 0.2, `w_emotion` 0.2, `half_life_s`
  86400 (one day), `pinned_bonus` 1.0. `pack(items, budget, estimator)` is greedy: pinned items first,
  then higher salience, then fewer tokens, then input order (deterministic). An item that does not fit
  is skipped (`over_budget`), or truncated to a prefix + `…` when `allow_truncate` is on and at least
  `min_truncated_tokens` (32) remain. The packed total never exceeds the budget. `PackResult` lists
  kept items (salience, tokens, rendered text, truncated) and dropped items with their reason.
- **Budget.** `context_budget = max(0, min(floor(context_tokens * context_share), context_tokens -
  fixed_tokens))`, where `fixed_tokens` is the estimate of the synthesis prompt without context
  (personality, emotional line, user turn, instructions). With the default share 0.5: calm 4096,
  strained 2048, stressed/exhausted 1024 tokens. The estimator is the chars/4 one of section 3.
- **Integration.** `core/thalamus.py::Thalamus(regulate, config)` is built by `LLMRouter` over its
  homeostat and passed to `ejecutar_orquestador_graph(thalamus=...)`; its config is re-read from the
  `thalamus` block of `config/llm_router.yaml` on every request (defaults when absent). With an
  available regulation:
  - `nodo_memoria` widens retrieval to `candidate_top_n` (8) and keeps per-hit salience inputs next to
    the rendered results (not in the prompt): similarity = hit `rrf_score` (else `final_score`/`score`)
    divided by the best hit's, emotional weight = `coordenada_w / 100`, age from `metadata.timestamp`
    when present;
  - `nodo_respuesta` converts every gathered item (memory hits, each web result with rank-based
    similarity `1 - rank/n`, and tool/status strings as pinned items), packs them and renders only the
    kept ones in their original structure. One INFO line per pack:
    `Thalamus [<state>]: kept k/n items (used/budget tokens), dropped d, truncated t`.
  - Fallback: no thalamus, `enabled: false`, or a regulation that cannot be read -> legacy retrieval
    (`top_n` 3) and the exact legacy prompt. Mock runs are never gated.
- **Surface.** `Thalamus.last_pack` (counts, tokens, budget, state, context window) in the router
  process. Not exposed in `/api/health`: the gateway runs in another process (same limit as section 2's
  telemetry).
- **Acceptance.** Property test over 50 random cases (fixed estimator, with and without truncation):
  the budget is never exceeded and every item is either kept or dropped; higher salience wins; pinned
  items are kept first when they fit and skipped when they do not; ties are deterministic; a graph run
  with a calm homeostat keeps all 8 hits while a stressed one keeps fewer (top hit kept); without
  regulation the prompt is byte-identical to the legacy one.
- **Known limits.** Token counts are chars/4 estimates of each item's JSON rendering; per-station
  headers and web-result envelopes are not counted (small, but the real context can exceed the budget
  by that overhead). Similarity is relative within one retrieval (the best hit is always 1.0), because
  RRF scores are not calibrated. Memory rows carry no timestamp column, so recency only applies to hits
  whose metadata has `timestamp`; `coordenada_w` defaults to 100 when saved, so emotional weight rarely
  discriminates. If the regulation disappears between retrieval and synthesis, the widened hits are
  rendered ungated. Truncated items are rendered as plain strings.

## 6. Hippocampus "sleep": consolidation (Phase 3)

- **Problem.** `memoria/hipocampo.py` and `memoria/lancedb_manager.py` store episodes, but nothing
  distills them; retrieval degrades as the store grows.
- **Mechanism.** Background job while calm and idle (homeostasis gates it): cluster recent episodes,
  reflect into facts (Generative Agents reflection), promote/demote across tiers (MemGPT-style hot,
  warm, cold per `config/memory_tiering.yaml`).
- **Acceptance.** Runs only when state is calm; idempotent per episode batch; facts cite source
  episode IDs.

## 7. Cerebellum: skill library (Phase 4)

- **Problem.** `cognitivo/skills/` holds hand-written or generated scripts with no record of which
  plans worked.
- **Mechanism.** Voyager-style library: store (task signature, plan, verified outcome); retrieve by
  similarity before planning; prune skills whose success rate decays.
- **Acceptance.** A repeated task reuses a stored plan; failed reuse lowers its score; generated code
  stays under `paths.generated_skills_dir()`.

## 8. Amygdala: real safety classifier (Phase 4)

- **Problem.** `core/amigdala.py` matches nine hardcoded phrases; trivially bypassed, false
  positives on benign text.
- **Mechanism.** Small local classifier (ONNX or a tiny instruction model) behind the existing
  `core/ports/safety_guard.py` port, with the phrase list kept as a fast pre-filter.
- **Acceptance.** Labeled eval set with precision/recall targets; classifier failure fails closed for
  destructive actions only.
