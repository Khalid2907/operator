# Repository Analysis — OpenJarvis, FreeFall, SkyDive & OPERATOR Baseline

**Investigation Date:** 2026-12-29  
**Mode:** Strictly read-only source-code and manifest inspection (zero files modified in any downloaded repository; zero binary disassembly of proprietary software).  
**Target Environment Verified:** Apple M5 (`sysctl machdep.cpu.brand_string`), 16 GB unified memory (`17,179,869,184` bytes), macOS `27.2.1` (Build `26B131`), Python `3.14.10`, Ollama local runtime (`qwen3.5:2b`, `qwen3.5:4b`, `qwen3.5:9b`, `deepseek-coder-v2:latest`).

---

## 1. Executive Discovery Map

A critical finding of Phase 1 discovery is that **only two of the three requested targets exist as open-source source-code repositories on disk**, while the third (**SkyDive**) is OpenAI's **closed-source, Apple-signed macOS binary application bundle** installed inside Codex's runtime directory. In addition, a fourth closely related local repository — **OpenUltron** (`/Users/khalid/OpenUltron`), a fork of OpenJarvis — contains an explicit Skydive-inspired desktop-control test harness (`tests/test_desktop_open_skydive_ideas.py`) that provides valuable open-source architectural context.

| Target | Exact Local Path(s) | Nature | Version / Commit | License | Primary Languages |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **OpenJarvis** | `/Users/khalid/OpenJarvis` (installed copy: `/Users/khalid/.openjarvis/src`; DMG: `/Users/khalid/Programs/OpenJarvis_universal.dmg`) | Full open-source monorepo (Stanford SAIL) | Commit `9c03f6c` | **Apache-2.0** (root `LICENSE`); Tauri crate declares **MIT** (`frontend/src-tauri/Cargo.toml:6`) | Python (`>=3.11,<3.14`), Rust (`1.89`, 17 crates), TypeScript/React 19 |
| **FreeFall** | `/Users/khalid/Downloads/freefall-main` (installed app: `/Applications/Freefall.app`) | Full open-source computer-use repo ("#1 open-source alternative to OpenAI Skydive") | `0.3.1` (`pyproject.toml`, `Protocol.swift`) | **MIT License** (`LICENSE:1-21`) | Python (`>=3.11`), Swift (`6.0`, macOS 14+), Rust (Win/Linux preview + brain parity) |
| **SkyDive** | `/Users/khalid/.codex/skydive/Skydive.app` (user folder `/Users/khalid/Documents/Skydive` holds only a personal `.docx`) | **Proprietary closed-source compiled macOS app** (`com.openai.sky.dive`) | `26.1222.1002638` (SHA `559411cb...`) | **Proprietary (OpenAI)** — zero code reuse allowed. Bundles Apache-2.0 `LiveKitWebRTC.framework` & MIT `Inkwash` | Native macOS Swift/Objective-C + Metal shaders (compiled Mach-O) |
| **OpenUltron** *(bonus context)* | `/Users/khalid/OpenUltron` (`/Users/khalid/Downloads/OpenUltron-main`) | Derivative fork of OpenJarvis with Windows Skydive-style desktop control | Fork of OpenJarvis | Apache-2.0 upstream | Python, Rust, TypeScript |
| **OPERATOR** *(current target)* | `/Users/khalid/khalid-ai/operator` (installed app: `/Applications/OPERATOR.app`) | Local voice + desktop AI agent (v2.0 baseline, 6,090 LOC across `app/` and `tests/`) | `2.0.0` (commit `34888a0`) | User's repository | Python `3.14.10`, Swift (`macos_speech.swift`), PySide6 |

---

## 2. Repository 1: OpenJarvis (`/Users/khalid/OpenJarvis`)

### 2.1 Actual Purpose (Established from Source Code)
OpenJarvis is **not** a native desktop GUI computer-use agent. It is a **local-first personal AI infrastructure, multi-engine inference, energy-telemetry, and prompt/routing optimization framework** from Stanford SAIL (Hazy Research & Scaling Intelligence Lab, arXiv `2605.17172`). Its primary engineering strengths are:
- Multi-backend local/cloud LLM serving and energy/latency instrumentation (`src/openjarvis/engine/`, `src/openjarvis/telemetry/`).
- Defense-in-depth tool security (RBAC capabilities, session taint tracking, SSRF protection, secret/PII redaction, prompt-injection scanning) (`src/openjarvis/security/`, `src/openjarvis/tools/_stubs.py`).
- Structured agent loop infrastructure (`OrchestratorAgent`, `LoopGuard`, `TraceCollector`, `TraceStore`, `MemoryService`, `ApprovalStore`).
- Offline coding/QA/web benchmark infrastructure (`src/openjarvis/evals/`).

### 2.2 Project Structure Diagram

```mermaid
flowchart TD
    Root["/Users/khalid/OpenJarvis"] --> PySrc["src/openjarvis/ (Python >=3.11,<3.14)"]
    Root --> Rust["rust/crates/ (17 Rust 1.89 Crates + PyO3)"]
    Root --> FE["frontend/ (React 19 + Vite + Tauri 2)"]
    Root --> Tests["tests/ (49 subdirs) & configs/ & examples/"]

    PySrc --> Agents["agents/ (25+ agents, loop_guard.py, manager.py, hybrid/)"]
    PySrc --> Engines["engine/ (16 backends: ollama, mlx, vllm, cloud, multi)"]
    PySrc --> Tools["tools/ (browser.py, browser_axtree.py, shell_exec.py, code_interpreter.py, file_*, approval_store.py)"]
    PySrc --> Security["security/ (capabilities, taint, boundary, injection_scanner, ssrf, guardrails)"]
    PySrc --> Learning["learning/ (routing/, training/lora.py, intelligence/grpo|sft, agents/dspy|gepa, spec_search/)"]
    PySrc --> Traces["traces/ (collector, store SQLite+FTS5, analyzer) & telemetry/ (energy_apple.py, flops.py)"]
    PySrc --> Evals["evals/ (40+ datasets, WorkArenaTaskEnv, WebChoreArenaTaskEnv, TerminalBench)"]
```

### 2.3 Entry Points, Dependencies & Runtime Architecture
- **CLI Entry Points (`pyproject.toml:236-238`):**
  - `jarvis = "openjarvis.cli:main"` (`src/openjarvis/cli/__init__.py` — 40+ Click subcommands: `ask`, `chat`, `serve`, `gui`, `agents`, `eval`, `bench`, `optimize`, `telemetry`, `mine`, `pearl`, etc.).
  - `openjarvis-eval = "openjarvis.evals.cli:main"`.
  - FastAPI server: `create_app()` in `src/openjarvis/server/app.py`.
- **Python Version & Dependencies (`pyproject.toml:14-228`):**
  - Hard-capped at `requires-python = ">=3.11,<3.14"` (incompatible with OPERATOR's Python `3.14.10` as a direct dependency due to `numpy 2.2.x` wheel constraints).
  - Heavy optional extras: `playwright>=1.40`, `fastapi`/`uvicorn`, `faster-whisper`, `kokoro`, `torch>=2.0`, `transformers>=4.40`, `dspy>=3.5.0`, `gepa>=0.1`, `wasmtime>=25`, `docker>=7.0`, `zeus-apple-silicon`.
  - Undeclared optional imports discovered in code: `peft`, `bitsandbytes` (`learning/training/lora.py`), `mss`, `Pillow` (`cli/_screen.py`), `browsergym` (`evals/execution/workarena_env.py`), `ace` (`learning/agents/ace_optimizer.py`).
- **Rust Acceleration (`rust/crates/openjarvis-python/src/lib.rs`, `src/openjarvis/_rust_bridge.py`):**
  - 17 crates bridged via PyO3 `0.29` (`openjarvis_rust`), accelerating `LoopGuard`, `CapabilityPolicy`, `RateLimiter`, `InjectionScanner`, `TraceStore`, and lightweight routers (`BanditRouterPolicy`, `GRPORouterPolicy`, `SFTRouterPolicy`).
- **Desktop Shell (`frontend/src-tauri/src/lib.rs`, 4,492 lines):**
  - Tauri 2 shell wrapping the React 19 UI + sidecar Ollama + FastAPI backend + floating chat overlay. Performs **zero** desktop UI inspection or GUI automation.

### 2.4 Important Modules, Classes & Verified Gaps
- **Execution & Safety:**
  - `OrchestratorAgent` (`src/openjarvis/agents/orchestrator.py`): supports both OpenAI `function_calling` (`tool_calls`) and `structured` (`THOUGHT:/TOOL:/INPUT:/FINAL_ANSWER:`) loops, fail-closed `before_tool_call` hooks (`_check_tool_allowed`, lines `139–174`), and parallel read-only tool execution.
  - `ToolExecutor.execute()` (`src/openjarvis/tools/_stubs.py:277-560`): 8-stage pipeline — JSON validation → rate limit → `BoundaryGuard` secret/PII scan → RBAC `CapabilityPolicy` → session-wide `TaintTracker` exfiltration blocking → `requires_confirmation` gate → bounded thread pool → `InjectionScanner` wrapping high/critical outputs in `[UNTRUSTED EXTERNAL CONTENT ...]` fences.
  - `LoopGuard` (`src/openjarvis/agents/loop_guard.py`): SHA-256 identical-call cap (`max_identical_calls=3`), per-tool poll budget (`5`), period-2/3 ping-pong cycle detection (`A-B-A-B`, `A-B-C-A-B-C`), warn-before-block, and 4-stage `compress_context()`.
- **Computer-Use Reality Check (Critical Gaps):**
  - **No desktop GUI perception or control:** Zero `AXUIElement`, zero `CGEvent`, zero OCR, zero Set-of-Mark. AppleScript (`osascript`) appears only in 3 narrow places (Music.app read-only query in `connectors/apple_music.py:67-84`, and iMessage send in `channels/imessage_daemon.py:63-97` / `agents/proactive_agent.py:208`).
  - **Vision is disconnected from agents:** `cli/ask.py:875-888` explicitly drops `--image`/`--screen` whenever `--agent` is set. `BrowserScreenshotTool` (`tools/browser.py:482-598`) puts base64 PNGs in `ToolResult.metadata["screenshot_base64"]`, which has **zero readers** anywhere in `src/openjarvis/`.
  - **Playwright browser tools exist (`tools/browser.py`, `tools/browser_axtree.py`)** with a strong multi-rung locator ladder in `BrowserClickTool._resolve_and_click()` (CSS → exact text → regex → ARIA role + retry hints of 15 visible labels), but `BrowserAXTreeTool` outputs no numeric IDs or bounding boxes.
  - **Training/Eval Audit (Skeptical Verification):** `TraceCollector`/`TraceStore` (SQLite WAL+FTS5) and `LoRATrainer` (`learning/training/lora.py`) are real, **but** `SFTTrainer._train_full` (`intelligence/sft_trainer.py:124-129`), `OrchestratorSFTTrainer._generate_traces` (`orchestrator/sft_trainer.py:272-277`), `LoraStubApplier` (`spec_search/execute/appliers/lora_stub.py`), and `OrchestratorGRPOTrainer._train_epoch` (`orchestrator/grpo_trainer.py:182-199`) are **stubs/skeletons**; `GRPOTrainer._run_grpo` never saves trained weights; `mining/` is Pearl decentralized compute/crypto mining (not dataset mining); and `WebChoreArenaTaskEnv` (`evals/execution/webchorearena_env.py:101, 566, 745-777`) has broken element grounding because `[data-webarena-id]` is never injected into the DOM.

### 2.5 OpenUltron Fork Delta (`/Users/khalid/OpenUltron`)
Inspecting `/Users/khalid/OpenUltron/tests/test_desktop_open_skydive_ideas.py` (457 lines) shows that OpenUltron added a Windows-specific Skydive-inspired desktop control layer on top of OpenJarvis (`desktop_control`, `ultron_brain`, `vision_mode`, `voice_id`) featuring:
1. One-call cached UIA snapshot prioritizing in-page document elements ahead of browser chrome.
2. Numbered UI items (`#1`, `#2`) with pre-click re-snapshot staleness checks.
3. Post-click UI polling + OCR verification (`"the page changed"` vs `"nothing on the page changed"`) + modal dialog detection.
4. Set-of-Mark (SoM) vision fallback for unnamed icon buttons with a hard password-field screenshot block.
5. Task-only context pruning (stripping stale assistant chatter on action turns), dead-click repeat guard, 2-click spray circuit breaker, checked `"Done."` rejection, and target-type-aware confirmation (typing into `"Post body text field"` allowed; clicking `"Post"` button requires confirmation).

---

## 3. Repository 2: FreeFall (`/Users/khalid/Downloads/freefall-main`)

### 3.1 Actual Purpose (Established from Source Code)
FreeFall is a **production-grade, MIT-licensed, model-agnostic real-time voice-and-screen computer-use agent** engineered specifically as an open-source counterpart to OpenAI Skydive (`README.md`, `BENCHMARKS.md`). Unlike OpenJarvis, **every layer of FreeFall is purpose-built for low-latency macOS desktop perception, grounding, safe input injection, human takeover, and verification**.

### 3.2 Project Structure Diagram

```mermaid
flowchart LR
    subgraph Swift["app/ (Swift 6, macOS 14+ Native Client)"]
        Core["FreefallCore (38 files)\nProtocol, Commands, Mapping,\nEventPlan, ElementTable, Safety,\nPasswordManagers, SeenCommands"]
        Client["FreefallClient (36 files)\nScreenCapturer, FrameGate,\nAX.swift, Elements, SecureFieldMask,\nExecutor, EventPoster, InputTap,\nKeyboardLayout, DrawOverlay"]
        App["FreefallApp (24 files)\nMenu-bar UI, Onboarding,\nKeychain, BrainProcess"]
        CLI["freefall-client (6 files)\nHeadless CLI + FixtureApp"]
    end

    WS["WebSocket ws://127.0.0.1:8765/v1/session\nprotocol/freefall-protocol.v1.json\nHMAC-SHA256 mutual auth + 13B binary frames"]

    subgraph Python["src/freefall/ (Python >=3.11 Brain)"]
        Loop["brain/loop.py (4,249 LOC)\nStreaming line-by-line Brain,\nStreamGuard, ActOrWait, first_press"]
        Gate["safety/gate.py (3,026 LOC)\nSafetyGate, TypedLine, fast_allow,\negres.py, killswitch.py"]
        Decide["decide/ (8 fast questions)\nOpenAI/Gemini/LocalDecider"]
        Prov["providers/ (14 providers)\nOpenAI, Anthropic, Gemini,\nOllama, Codex, Live"]
        Instant["instant.py + point/dexter.py\nZero-model shortcuts + 0.8B pointer"]
    end

    Swift <--> WS <--> Python
```

### 3.3 Entry Points, Dependencies & Wire Protocol
- **Entry Points:**
  - Python Brain/CLI: `freefall = "freefall.cli:main"` (`src/freefall/cli.py`: `run`, `doctor`, `models`, `replay`, `bench`, `serve`, `speech-model`, `mcp`, `notes`).
  - macOS Native App: `app/Sources/FreefallApp/main.swift` (`AppDelegate`, spawns local brain via `BrainProcess`).
  - Headless Client & Test Target: `app/Sources/freefall-client/main.swift` (`connect`, `act`, `ax`, `locate`, `read`, `elements`) and `app/Sources/FixtureApp/main.swift`.
- **Dependencies (`pyproject.toml`):** Strictly exact-pinned supply-chain deps (`httpx==0.29.0`, `websockets==15.0.1`, `pillow==13.0.0`, `mss==10.2.0`, `mcp==1.30.0`, `msgpack==1.2.4`, `pyobjc-framework-*==13.1` on macOS). **Zero LLM vendor SDKs.**
- **Protocol (`protocol/freefall-protocol.v1.json`):** JSON Schema Draft 2020-12 over loopback WebSocket with HMAC-SHA256 mutual owner proof, 19 client→brain events, 16 brain→client events, and 13-byte big-endian binary media frames (`>BdI`: `screen_frame` JPEG, `audio_in` PCM16 24kHz, `voice_out` PCM16 24kHz).
- **Tests & Benchmarks:** 303 Python `pytest` files, 100 macOS E2E JSON specs (`tests/e2e_macos/`), 104 Swift tests (`app/Tests/`), 16 Rust parity tests (`clients/`), and rigorous `BENCHMARKS.md` + `benchmarks/` raw JSON runs (explicitly tagging simulator vs real-model runs!).

### 3.4 Architectural Crown Jewels (Exact Code Citations)
1. **Screen Perception & Grounding:**
   - `ScreenCapturer` (`app/Sources/FreefallClient/Capture.swift`): `ScreenCaptureKit` at 4 FPS / `1280px` max edge / 70% JPEG, quiet-stream `SCScreenshotManager` watchdog for static external displays, Private Mode bound to `ProcessIdentity` (`pid` + kernel `kp_proc.p_starttime` in `ProcessIdentity+Darwin.swift`) with window-rect cropping and CoreImage masking.
   - `FrameGate` (`app/Sources/FreefallClient/FrameGate.swift`): 256×160 integer luma diff grid (`threshold=6`), computing exact `changedRect` (Python `src/freefall/capture/gate.py` adds 3-stage cascade filtering blinking `<=4×48 px` carets).
   - `AX.swift` + `LiveSupport.swift` (`AXSearch.collect`) + `Elements.swift` + `ElementTable.swift`: Async AX tree walk per frame prioritizing transient layers (`AXMenu`, `AXPopover`, `AXSheet`, `AXDialog`) ahead of main window, capturing ancestor/tooltip/dialog context (`ElementContext.swift`), emitting `#1..#150` numbered elements with live `AXNode` handles and pre-execution staleness checks (`ElementCheck.changed` rejecting >1 pt shift or role/name change).
   - `Mapping.swift` + `src/freefall/commands.py`: HiDPI pixel-center-to-Quartz-logical-point mapping (`Mapping.toGlobal`) + per-model coordinate space auto-selection (`qwen3.5`, `qwen3-vl`, `gemini` → `norm1000`; `qwen2.5vl` → `pixels`).
2. **Fail-Closed Password & Vault Privacy:**
   - `SecureFieldMask.swift`: Fail-closed focused-element + `AXWebArea` nested-frame/caret/page-scan check (`AXManualAccessibility` dynamically enabled & crash-restored via `ManualLedger` for Chromium/Electron); drops frames whenever password presence cannot be disproven.
   - `PasswordManagers.swift`: Detects 1Password, Bitwarden, KeePassXC, Apple Passwords, Keychain Access, SecurityAgent, and System Settings Passwords pane; blacks out visible window portions before JPEG compression.
3. **Safe Execution, Background Mode & Human Takeover:**
   - `Executor.swift` + `EventPoster.swift` + `EventPlan.swift` + `KeyboardLayout.swift`: Background mode runs **AX-first** (`AXPress`, `AXFocused`, `AXSelectedText`/`AXValue` with 200 ms async settle polling for Chromium `contenteditable`, `AXConfirm` for address bars), falling back to `CGEventPostToPid` with undocumented window-ID fields `91`/`92` and layout-aware Carbon TIS keycode mapping (`KeyboardLayout.swift`).
   - `InputTap.swift` + `Safety.swift` + `InjectedInput.swift`: `.listenOnly` `CGEventTap` tagging Freefall's own events with `0x05C7_D1FE`; **Esc twice in 1.0 s = universal kill switch** releasing held keys/dragging held mouse back to press origin; immediate human takeover on user key/click/scroll/3-move pointer; 0.3 s anti-self-approval grace window.
4. **Streaming Dual-Model Brain & Safety Gate:**
   - `brain/loop.py` (`Brain`, 4,249 LOC): **Stateless per-turn context** (always 2 messages: byte-identical system prompt + bounded sliding-window context + 1 latest frame), plain-text line-by-line DSL parsed incrementally by `LineParser`, concurrent per-line `SafetyGate.assess` + serial `finalize`, `ActOrWait` settling (`settle.py`), speculative early `step_done` overlap, mid-stream `needs_replan` watcher, and `instant.py` 1 ms zero-model shortcuts.
   - `safety/gate.py` (`SafetyGate`, 3,026 LOC): Hard anti-evasion shell/PowerShell deny rules + `TypedLine` cross-command command-line assembler + unbypassable `always_ask` (credentials, payments, signatures, quit/close, double-sends) + microsecond `fast_allow` for safe named text fields + deterministic risk floors + `egress.py:keep_local` preventing silent cloud fallback.

---

## 4. Repository 3: SkyDive (`/Users/khalid/.codex/skydive/Skydive.app`)

### 4.1 Actual Nature & Licensing Boundary
Inspection of `/Users/khalid/.codex/skydive/` and `/Users/khalid/Documents/Skydive` confirms **there is no open-source SkyDive source repository on this machine**:
- `/Users/khalid/.codex/skydive/Skydive.app` is OpenAI's **closed-source, proprietary, Apple-signed macOS application** (`com.openai.sky.dive`, version `26.1222.1002638`, commit SHA `559411cb4ea59507c487f110ab3cbad1780654fb`, 18.26 MB Mach-O binary).
- `/Users/khalid/Documents/Skydive` contains only a personal document (`Social Issues Assignment 2_Khaled_202614421.docx`).
- **Compliance & Ethics:** Zero disassembly, decompilation, or asset extraction was performed or is permitted. Only public bundle metadata (`Info.plist`, directory layout, `LICENSES/` notices) and third-party public comparisons (`freefall-main/docs/freefall-vs-openai-skydive/`, `OpenUltron/tests/test_desktop_open_skydive_ideas.py`) were analyzed.

### 4.2 Public Bundle Structure & High-Level Architectural Signals

```text
/Users/khalid/.codex/skydive/
├── receipt                                          # 230B SHA-256 bundle integrity receipt
└── Skydive.app/Contents/
    ├── Info.plist                                   # com.openai.sky.dive, macOS >= 26.0, mic + screen usage strings
    ├── Frameworks/LiveKitWebRTC.framework           # 12.37 MB — Apache-2.0 LiveKit WebRTC SDK (real-time A/V stream)
    ├── Library/LaunchAgents/SkydiveHelper.plist     # Mach service com.openai.sky.dive.agent (KeepAlive daemon)
    ├── SharedSupport/SkydiveHelper.app              # 253 KB headless LSUIElement background helper
    └── Resources/
        ├── Package_SkyPermissions.bundle            # Dedicated macOS permission onboarding module
        ├── LICENSES/Inkwash.txt                     # MIT License (Jonathan Whitaker, 2026)
        ├── FestiveLights.metallib, SubmittedInk.metallib
        └── Skydive_Skydive.bundle/                  # Shaders (*.metal), VoiceSounds (48kHz CAF), CUACursor.tiff
```

### 4.3 Key Architectural Insights Observable from Public Metadata & Docs
1. **Real-Time Media Transport:** Bundling `LiveKitWebRTC.framework` confirms SkyDive treats computer use as a **continuous bidirectional WebRTC video+audio stream** to OpenAI's cloud models — fundamentally different from REST request/response loops, and **unnecessary for a 100%-local Mac agent** (where local loopback WebSocket or in-process IPC has <1 ms latency without WebRTC encoding overhead).
2. **Background LaunchAgent Split:** Separates the main UI (`Skydive.app`) from a tiny headless `LSUIElement` Mach service helper (`SkydiveHelper.app`, 253 KB) for instant wake-up and background launch (`SkydiveSupportsBackgroundLaunch`, `SkydiveSupportsHostReturn`).
3. **Visual Feedback & Permission UX:** Uses a dedicated visual computer-use cursor (`CUACursor.tiff`), GPU-rendered ink/overlay annotations (`SubmittedInk.metallib`), crisp audio toggle cues (`start.caf`/`end.caf`), and a first-class permissions module (`Package_SkyPermissions.bundle`).
4. **Known Limitations (from public comparison docs):** Proprietary closed-source, OpenAI cloud models only, macOS 26+ Apple Silicon only, ChatGPT Pro / Business Premium paywall, and requires streaming user screen and microphone to OpenAI servers.

---

## 5. OPERATOR Current Baseline Audit (`/Users/khalid/khalid-ai/operator`)

OPERATOR is already further along than an empty scaffold — it is currently at **v2.0 (6,090 LOC, 35/35 offline unit tests passing, 25 registered tools)**:

| Layer | Current Files (LOC) | What Works Today | Critical Gaps for True Computer-Use |
| :--- | :--- | :--- | :--- |
| **LLM & Planning** | `app/llm/{ollama_client,prompts,schemas}.py` (165), `app/agent/planner.py` (34) | Ollama `/api/chat` + `/api/embed`, `keep_alive="15m"`, `think=False`, Pydantic `ExecutionPlan`, smart-planning skip heuristic | **No multimodal `images` support in `OllamaClient`**; `stream=False`; single model only (no fast/heavy/vision router) |
| **Orchestration** | `app/agent/orchestrator.py` (253) | Plan-then-execute, `max_steps=8`, single-signature consecutive duplicate guard, SQLite audit hooks, UI event emission | **No post-action observation/verification**; no mid-task cancel/kill switch; no ping-pong loop detection; stateless across turns |
| **Perception** | `app/tools/desktop.py` (partial), `app/tools/browser.py` (196) | Frontmost app name, `lsappinfo` running apps, `screencapture` saved to disk (blind to LLM), static `requests` HTML text/link fetch | **Zero vision-to-LLM pipeline**, **zero macOS `AXUIElement` tree**, **zero numbered UI grounding**, **zero Playwright/DOM**, **zero password blackout** |
| **Interaction** | `app/tools/{filesystem,desktop,browser}.py` (922) | 6 workspace-sandboxed FS tools, `open_application`, `open_browser_tab`, `open_url`, `press_shortcut` (1 alphanumeric char), `ping_host`, `get_network_info`, `scan_wifi_networks`, `send_notification`, `set_clipboard` | **Zero mouse click/double/drag/scroll**, **zero text typing**, **zero Enter/Tab/Arrow keys**, **zero background AX execution**, **zero human-takeover tap** |
| **Security & Storage** | `app/security/permissions.py` (140), `app/storage/database.py` (159) | `safe`/`approval_required`/`blocked`, `standard`/`auto`/`strict` modes, session `trust_tool()`, SQLite `tasks` + `tool_events` | **No target-aware risk policy** (cannot tell `"Send"`/`"Delete"`/`"Pay"` button from safe button); `auto` mode has no unbypassable tier; plaintext args logged to SQLite (no secret scrubbing); `browser.py` lacks DNS-resolution SSRF guard; 3 separate SQLite connections without WAL |
| **Memory & RAG** | `app/agent/memory.py` (154), `app/rag/{embeddings,retrieval}.py` (297) | SQLite KV memories + chunked SQLite cosine RAG with Ollama `/api/embed` + 256-dim blake2b fallback | Pure-Python O(N) JSON cosine scan; `[a-z0-9_]+` hash embedder drops Arabic/Unicode tokens |
| **Voice & UI** | `app/voice/*` (897), `app/ui/*` (1,512) | Native Apple Silicon Swift STT (`SFSpeechRecognizer`), sentence-queued `say` TTS with barge-in, PySide6 4-tab UI + Markdown renderer + Floating Voice HUD | Window-local shortcuts (not global macOS hotkeys); half-duplex mic/TTS; `window.py` is 1,057-LOC monolith |
| **Evaluation** | `tests/eval_suite.py` (298), `tests/test_*.py` (927) | 35 solid unit tests + 7 scripted stub eval cases | **Zero real-model computer-use benchmarks**; no trajectory export; `README.md` tool table lags code (22 vs 25 tools) |
