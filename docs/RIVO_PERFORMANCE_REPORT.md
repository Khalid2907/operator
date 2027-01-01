# RIVO Performance Report (Apple Silicon 16 GB)

**Host Measured:** `macOS-27.3.1-arm64-arm-64bit-Mach-O` (Apple Silicon, 16 GB unified memory), Python `3.14.10`  
**Benchmark Script:** `scripts/benchmark_transformation.py`  
**Raw Data:** `docs/benchmarks/transformation_benchmark.json` (deterministic offline) and `docs/benchmarks/model_benchmark.json` (live local Ollama)

---

## 1. Deterministic Runtime & Subsystem Latency (`deterministic_offline`)

Reproduced via `.venv/bin/python scripts/benchmark_transformation.py --out docs/benchmarks/transformation_benchmark.json`:

| Metric | Measurement | Mode | Notes |
| --- | --- | --- | --- |
| `build_runtime()` cold startup | **89.88 ms** | `deterministic_offline` | Full 92-tool runtime + SQLite + vault + integrations |
| `build_runtime()` warm startup | **29.84 ms** | `deterministic_offline` | Cached app token discovery |
| Total registered tools | **92 tools** | `deterministic_offline` | Up from 72 at baseline (+Gmail/Calendar/Browser v2) |
| Full Ollama tool schema payload | **44,265 bytes** | `deterministic_offline` | Unrouted baseline |
| Average routed tool schema payload | **7,373 bytes** (14 tools) | `deterministic_offline` | **−83.3% prompt schema reduction** |
| Tool routing median latency | **0.021 ms** | `deterministic_offline` | After Phase 8 schema cache optimization (down from 0.035 ms) |
| Durable TaskGraph + SQLite + Trace persist | **0.864 ms** | `deterministic_offline` | Median across 15 3-step tasks (with indexed tables) |
| Memory retrieval (40 structured records, top-6) | **1.885 ms** | `deterministic_offline` | Median across 25 queries |
| Mocked Gmail full lifecycle (search→read→draft→update→preview→send+verify) | **1.786 ms** | `deterministic_offline_mock_http` | Local REST/MIME/OAuth processing overhead excluding network RTT |
| Closed-loop `ComputerUseEngine` observe→act→verify cycle | **0.009 ms** | `deterministic_offline_mock_backend` | Engine overhead excluding real OS settle/CGEvent/screenshot time |
| Voice chunk overlap merge + addressing + dispatch | **0.163 ms** | `deterministic_offline_mock_backend` | Excludes live audio capture & ASR latency |
| Process peak RSS (offline runtime + full bench) | **66.83 MB** | `deterministic_offline` | Leaves >15 GB headroom for local Ollama models |

---

## 2. Live Local Ollama Model Performance (`live_ollama`)

Recorded on the same Apple Silicon 16 GB machine in `docs/benchmarks/model_benchmark.json`:

| Model | Loaded RAM | Short Reply | Native Tool Call | Coding | Structured Plan | Score |
| --- | --- | --- | --- | --- | --- | --- |
| `qwen3.5:2b` | 3.2 GB | 113 ms (16.1 tok/s) | 770 ms (43.4 tok/s) | 1,133 ms (44.5 tok/s) | 4,155 ms (45.0 tok/s) | 4/4 |
| `qwen3.5:4b` | 4.0 GB | 157 ms (11.4 tok/s) | 1,333 ms (30.6 tok/s) | 1,577 ms (32.5 tok/s) | 18,845 ms (33.2 tok/s) | 4/4 |
| `rivo-personal:latest` | 4.0 GB | 339 ms (12.9 tok/s) | 1,430 ms (29.0 tok/s) | 1,504 ms (33.2 tok/s) | 19,960 ms (32.9 tok/s) | 4/4 |
| `qwen3.5:9b` | 7.6 GB | 249 ms (6.1 tok/s) | 1,922 ms (28.5 tok/s) | 2,146 ms (24.1 tok/s) | 19,279 ms (24.2 tok/s) | 4/4 |
| `deepseek-coder-v2:latest` | 8.9 GB (disk) | 18,666 ms | FAIL (HTTP 400) | FAIL | 10,184 ms | 2/4 |

---

## 3. Applied Apple Silicon Optimizations

1. **Compact Schema Caching (`ToolRegistry._schema_for`):** caches stripped Pydantic JSON schemas per tool instead of recomputing them on every step, reducing median routing + schema lookup to `0.021 ms`.
2. **Dynamic Tool Routing (−83.3% payload):** shrinks 92 tools to ≤14 per turn so local 4B/9B KV caches stay small and tool selection accuracy stays high.
3. **Single-Resident Default (`pinned` 4.0 GB `qwen3.5:4b`):** avoids 5–15 s Ollama model swaps and unified-memory thrashing on 16 GB RAM; `auto` routing remains opt-in and excludes `deepseek-coder-v2:latest`.
4. **Indexed SQLite Tables:** additive indexes on `tool_events(task_id)`, `task_steps(task_id)`, `side_effect_ledger(scope_id)`, and `conversation_messages(conversation_id)` keep task inspection and resume queries sub-millisecond.
5. **Conditional Screen Observation:** skips live desktop AX/window queries on pure filesystem or email tasks.
6. **Zero Heavyweight Dependencies Added:** Google OAuth/Gmail/Calendar run on stdlib + `requests`, keeping idle RSS at ~67 MB.
