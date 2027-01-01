# RIVO Model Abstraction & Routing

**Modules:** `app/llm/provider.py`, `app/llm/router.py`, `app/llm/ollama_client.py`, `app/llm/profiles.py`, `app/llm/schemas.py`  
**Benchmarks:** `docs/benchmarks/model_benchmark.json`, `scripts/benchmark_models.py`

---

## 1. Provider-Neutral Interface

`app/llm/provider.py` removes direct `isinstance(client, OllamaClient)` coupling from `Orchestrator`:
- `ModelProvider` (`@runtime_checkable Protocol`): defines `model`, `capabilities() -> dict[str, bool]`, `chat_with_profile(messages, *, tools, profile, model, on_token)`, and `last_metrics_dict()`.
- `OllamaProvider`: adapts `OllamaClient` to `ModelProvider`, preserving streaming callbacks, per-profile Ollama options (`temperature`, `top_p`, `repeat_penalty=1.0`, `num_ctx`, `think`), and token telemetry.
- Future cloud or OpenAI-compatible providers can plug into `Orchestrator(provider=...)` without changing orchestration logic while respecting user privacy controls.

---

## 2. Empirical Benchmark Results (Apple Silicon 16 GB, Live Ollama)

Recorded in `docs/benchmarks/model_benchmark.json` via `scripts/benchmark_models.py`:

| Installed Model | Loaded RAM | Instruction Follow | Planning | Tool Calling | Coding | Score | Routing Policy |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `qwen3.5:2b` | 3.2 GB | PASS (113 ms) | PASS (4.16 s) | PASS (770 ms) | PASS (1.13 s) | **4/4** | Auto `fast` conversational replies (no tools) |
| `qwen3.5:4b` | 4.0 GB | PASS (157 ms) | PASS (18.85 s) | PASS (1.33 s) | PASS (1.58 s) | **4/4** | **Default resident model** (balanced tool calling & vision) |
| `rivo-personal:latest` | 4.0 GB | PASS (339 ms) | PASS (19.96 s) | PASS (1.43 s) | PASS (1.50 s) | **4/4** | User-personalized style fine-tune option |
| `qwen3.5:9b` | 7.6 GB | PASS (249 ms) | PASS (19.28 s) | PASS (1.92 s) | PASS (2.15 s) | **4/4** | Auto `coding`, complex `planning` (`>=22` words), and `recovery` |
| `deepseek-coder-v2:latest` | 8.9 GB (disk) | PASS (18.67 s) | PASS (10.18 s) | **FAIL (HTTP 400)** | **FAIL (syntax)** | **2/4** | **Excluded from automatic routing** (no native Ollama tool-call support + slow cold load) |

---

## 3. 16 GB Unified Memory Strategy

Loading multiple 7–9 GB models concurrently causes swap pressure on 16 GB Macs. `ModelRouter` therefore supports two explicit modes (configurable via `RIVO_MODEL_ROUTING` or Settings UI):
- **`pinned` (default):** keeps a single resident model (`qwen3.5:4b`, 4.0 GB RAM) warm (`keep_alive=15m`) across all turns for predictable zero-swap latency.
- **`auto` (RAM-aware):** routes lightweight chat (`fast`) to `qwen3.5:2b`, standard tool loops & vision to `qwen3.5:4b`, and long multi-step `planning` / `recovery` / tool-free `coding` to `qwen3.5:9b`, falling back gracefully to `primary_model` whenever a specialized model is not installed.

---

## 4. Inference Profiles (`app/llm/profiles.py`)

Each phase selects an explicit profile (`tool_call`, `planning`, `recovery`, `conversational`, `vision`) with `repeat_penalty=1.0` (preventing Qwen 3.5 XML tool-tag corruption) and compact routed tool schemas (`ToolRouter` trims 92 tools down to ≤14 per turn).
