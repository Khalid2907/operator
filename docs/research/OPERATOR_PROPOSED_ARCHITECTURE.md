# OPERATOR — Proposed Computer-Use Architecture (v3.0 Target)

This architecture evolves OPERATOR from its working v2.0 foundation (`app/` — 25 tools, SQLite audit/memory/RAG, PySide6 UI + Floating Voice HUD, native Swift STT) into a **modular, testable, model-independent, local-first macOS computer-use agent** grounded in the verified lessons from **FreeFall**, **OpenJarvis**, **OpenUltron**, and our Apple M5 16 GB benchmarks.

---

## 1. High-Level System Architecture Diagram

```mermaid
flowchart TB
    subgraph UI["Presentation & Human-in-the-Loop Layer"]
        CLI["CLI (app/main.py)"]
        GUI["PySide6 Control Center + Floating Voice HUD"]
        Voice["Voice Engine (Swift STT + Sentence TTS + Global Hotkey)"]
        Kill["Kill Switch & Human Takeover Tap (Esc x2 / User Input)"]
    end

    subgraph Brain["Agent Intelligence & Control Layer"]
        TU["1. Task Understanding & Instant Lane (0-LLM fast path)"]
        Plan["2. Adaptive Task Planner"]
        Router["4. Model Router & Tool-Group Selector"]
        LLM["3. Model-Independent LLM/VLM Engine (Ollama / Cloud)"]
        Ctx["12. Context Manager (Stateless GUI Window + Chat Memory)"]
        Mem["11. Memory & Local RAG Manager"]
    end

    subgraph Loop["Execution, Safety & Verification Core"]
        Orch["Orchestrator Loop + LoopGuard (Ping-Pong / Spray / Cancel)"]
        Pol["13. Policy & Target-Aware Permission Engine + Taint / TypedLine"]
        Reg["7. Tool Registry (Compact Schemas + Validation)"]
        Exec["14. Action Executor"]
        Obs["15. Observation Engine (ActOrWait + AX/Frame Diff)"]
        Ver["16. Verification Engine (Checked Done + Dialog Detect)"]
        Rec["17. Failure Recovery Engine"]
    end

    subgraph Perception["Computer Perception & Grounding Engine"]
        Perc["5. Perception Engine (ScreenCaptureKit + FrameGate + Password Mask)"]
        Ground["6. UI Element Grounding (Tier1 AX #N -> Tier2 DOM -> Tier3 SoM/norm1000 -> Tier4 OCR)"]
    end

    subgraph Controllers["OS & Environment Controllers"]
        Desk["9. Desktop Controller (Compiled Swift operator-desktop: AX + CGEvent)"]
        Brw["8. Browser Controller (Live Safari/Chrome AX + Optional Playwright DOM)"]
        FS["10. Filesystem Controller (Workspace Sandbox + Symlink Guards)"]
    end

    subgraph Data["Storage, Telemetry & Evaluation"]
        Log["18. Unified SQLite WAL Store (Tasks, Scrubbed Traces, Metrics, RAG)"]
    end

    UI --> TU
    Kill -.->|Abort / Release All| Exec
    Kill -.->|Cancel Run| Orch
    TU -->|Instant Match| Pol
    TU -->|Needs Reasoning| Plan --> Orch
    Orch <--> Ctx
    Ctx <--> Mem
    Orch <--> Router --> LLM
    Orch <--> Perception
    Orch --> Reg --> Pol --> Exec
    Exec --> Controllers
    Controllers --> Obs --> Ver
    Ver -->|Failed / No Change| Rec --> Orch
    Ver -->|Verified Done| UI
    Orch --> Log
    Obs --> Log
    LLM --> Log
```

---

## 2. The 9-Stage Execution Cycle

```mermaid
flowchart LR
    O1["1. OBSERVE\nCapture active app, AX #1..#150,\noptional redacted frame"] --> U["2. UNDERSTAND\nParse intent, resolve refs,\ncheck 0-LLM instant lane"]
    U --> P["3. PLAN\nSkip for 1-step; structured\nExecutionPlan for multi-step"]
    P --> S["4. SELECT TOOL\nDynamic tool-group subset +\nQwen 3.5 4B (or 9B escalate)"]
    S --> V1["5. VALIDATE\nPydantic args + staleness check\n+ target-aware SafetyPolicy\n+ Taint / TypedLine"]
    V1 -->|Denied| R["FAILURE RECOVERY\nExplain, adjust, or stop"]
    V1 -->|Allowed| A["6. ACT\nAX-first -> CGEvent / Playwright\n/ Sandboxed FS"]
    A --> O2["7. OBSERVE AGAIN\nActOrWait settle, AX diff,\nFrameGate diff, modal check"]
    O2 --> V2["8. VERIFY\nConfirm state delta;\nblock premature 'Done'"]
    V2 -->|Goal Unmet| C["9. CONTINUE\nUpdate ledger, check LoopGuard,\nnext step or escalate"]
    C --> O1
    V2 -->|Verified Complete| Done["RETURN VERIFIED RESULT"]
```

---

## 3. Responsibilities & Interfaces of All 18 Components

### 1. Task Understanding & Instant Lane (`app/agent/intent.py`)
- **Responsibility:** Classifies incoming text/voice requests into domains (`filesystem`, `browser`, `desktop_gui`, `network`, `memory_rag`, `chat`), resolves deictic references, and routes unambiguous single-step commands (e.g., `"scroll down"`, `"new tab in Safari"`, `"open Notes"`, `"list workspace files"`, `"ping 8.8.8.8"`) to a **zero-LLM deterministic fast lane** (adapted from FreeFall's `src/freefall/instant.py`), finishing in `<50 ms` while still passing through the Policy Engine.
- **Interface:** `understand(goal: str, env_state: EnvSummary) -> IntentResult(domains, needs_plan, instant_call | None)`.

### 2. Task Planner (`app/agent/planner.py`)
- **Responsibility:** Invoked only for genuine multi-step tasks (`_needs_planning`). Produces a Pydantic-validated `ExecutionPlan` with ordered milestones, expected tool categories, and preliminary risk flags. Never blocks single-step actions.
- **Interface:** `create_plan(goal: str, context: str) -> ExecutionPlan`.

### 3. LLM / VLM Inference Engine (`app/llm/base.py`, `app/llm/ollama_client.py`)
- **Responsibility:** Model-independent `ModelAdapter` protocol supporting text, tool calls, structured JSON `format`, **multimodal `images: list[str]`** (base64 JPEG), streaming deltas, `keep_alive`, explicit unload (`keep_alive=0`), and per-call telemetry (`prompt_tokens`, `eval_tokens`, `ttft_ms`, `total_ms`, `vram_mb`).
- **Critical M5 Rule:** Always defaults `think=False` for Qwen 3.5 action turns (preventing silent 60–90 s reasoning stalls) and normalizes Qwen `<think>` / malformed XML tool-call errors with a 1-shot retry (adapted from FreeFall `providers/base.py` & OpenJarvis `engine/ollama.py`).
- **Interface:** `chat(request: ModelRequest) -> ModelResponse`, `unload(model: str) -> None`.

### 4. Model Router & Tool-Group Selector (`app/llm/router.py`)
- **Responsibility:**
  1. **Model selection under 16 GB RAM budget:** Keeps **`qwen3.5:4b` (`nvfp4`, 3.77 GB)** warm as the primary workhorse for tool selection, AX grounding, vision inspection, and planning. Escalates to **`qwen3.5:9b` (`nvfp4`, 7.27 GB)** *only* on explicit complex synthesis or when `4b` hits a recovery deadlock — **always unloading `4b` first (`keep_alive=0`) so both never occupy unified memory simultaneously** (enforcing an 8 GB model ceiling).
  2. **Dynamic Tool-Group Subsetting:** Instead of dumping all 25+ tool schemas into every call, selects only the active domain groups (typically 5–9 tools + always-available `inspect_screen`/`recall_memory`), cutting prompt tokens ~60% and reducing `qwen3.5:4b` latency from `2.44s` → `~1.3s`.
  3. **Strict Local Egress Lock:** Inspired by FreeFall `safety/egress.py:keep_local` — when configured for local-only mode, guarantees zero screenshots or context ever leave loopback.
- **Interface:** `route(intent: IntentResult, stuck_count: int) -> RouteDecision(model, tool_subset, use_vision)`.

### 5. Computer Perception Engine (`app/perception/screen.py` + `app/desktop_helper/operator_desktop.swift`)
- **Responsibility:** On-demand macOS screen capture and AX tree reading via a single compiled native Swift helper (`operator-desktop`, bundled in `OPERATOR.app/Contents/MacOS/` just like `operator-speech`):
  - Captures active window or display via `ScreenCaptureKit` / `CGWindowListCreateImage`, resized to `max_edge=1280` JPEG (quality 70%).
  - **Fail-closed Privacy Shield (FreeFall pattern):** Before encoding any screenshot, probes focused element + visible `AXSecureTextField` nodes + password-manager windows (`1Password`, `Bitwarden`, `Keychain Access`, Apple `Passwords`, `SecurityAgent`) and blacks out sensitive rects (or drops the frame fail-closed if focus is indeterminate).
  - Computes 256×160 luma diff grid (`FrameGate`) ignoring blinking carets (`<=4×48 px`) and returning `changed_rect`.
  - Runs macOS `AXUIElement` walk prioritizing transient layers (`AXDialog`, `AXSheet`, `AXMenu`, `AXPopover`) ahead of main windows, with automatic `AXManualAccessibility` ledger for Chromium/Electron apps (restored on exit/crash).
- **Interface:** `observe(app_scope: str | None, include_image: bool) -> ScreenObservation(app, windows, elements, ax_hash, frame_b64 | None, changed_rect, redacted_regions)`.

### 6. UI Element Grounding (`app/perception/grounding.py`)
- **Responsibility:** Implements the 4-tier deterministic-first grounding hierarchy proven by our M5 benchmarks:
  - **Tier 1 (macOS AX `#N`):** Maps `#1..#150` to `ElementEntry(id, role, name, value, enabled, layer, ancestor, dialog_text, bbox_pt, pid)` with pre-click staleness check (`ElementCheck.changed`: role/name match + center drift `<= 2 pt`).
  - **Tier 2 (Browser DOM `#dN`):** For Playwright pages, injects `[data-op-id]` attributes + multi-rung fallback locator (`CSS → exact text → regex → ARIA`).
  - **Tier 3 (Visual Set-of-Mark / `norm1000`):** Draws high-contrast numbered badges over unnamed AX/icon rects for VLM selection, OR converts Qwen 3.5 `[0..1000]` normalized coords to logical Quartz points via HiDPI `Mapping.toGlobal`.
  - **Tier 4 (Apple Vision OCR):** `VNRecognizeTextRequest` inside `operator-desktop` for non-AX text surfaces.
- **Interface:** `resolve_target(ref: TargetRef, obs: ScreenObservation) -> ResolvedTarget(method, ax_ref | dom_id | point_pt, context)`.

### 7. Tool Registry (`app/tools/registry.py`)
- **Responsibility:** Central typed registry exporting compact OpenAI/Ollama schemas (stripping Pydantic `title` bloat), grouped by capability domain (`filesystem`, `browser`, `desktop_inspect`, `desktop_act`, `network`, `memory`, `rag`), enforcing Pydantic argument validation and timing.
- **Interface:** `register(spec: ToolSpec)`, `to_ollama_tools(groups: set[str] | None)`, `execute(name, args, policy_ctx) -> ToolOutcome`.

### 8. Browser Controller (`app/tools/browser.py` + `app/tools/browser_playwright.py`)
- **Responsibility:** Dual-path browser control:
  - **Live Browser Path (Default):** `open_browser_tab`, `open_url`, plus Safari/Chrome AX inspection & element clicking (shares user's existing tabs without spinning up a 400 MB headless Chromium).
  - **Autonomous Web Path (Optional Playwright):** Lazy-started Chromium session (auto-closed after 2 min idle to protect 16 GB RAM!) with DNS-resolving SSRF checks, DOM `[data-op-id]` grounding, OpenJarvis-style multi-rung click/type fallback, and untrusted-content fencing.
- **Interface:** `fetch_webpage`, `extract_links`, `open_browser_tab`, `browser_navigate`, `browser_snapshot`, `browser_click`, `browser_type`.

### 9. Desktop Controller (`app/tools/desktop.py` + `operator-desktop` Swift Helper)
- **Responsibility:** Executes macOS desktop operations safely:
  - **AX-first execution:** `click_element(#N)` invokes `AXPress`/`AXFocused`; `type_into_element(#N, text)` writes via `AXSelectedText`/`AXValue` with 200 ms async settle verification for Chromium/Electron.
  - **Tagged `CGEvent` fallback:** `click_point(x, y)`, `scroll(dx, dy)`, `type_text(text)` (20-UTF16 chunked), `press_key(key, modifiers)` (Carbon TIS layout-aware, supports `Return`, `Tab`, `Escape`, arrows, combos) — all stamped with `eventTag` (`0x054F_5052`).
  - **High-level macOS tools:** `open_application`, `open_browser_tab`, `list_running_apps`, `ping_host`, `get_network_info`, `scan_wifi_networks`, `send_notification`, `set_clipboard`.
  - **Global Kill Switch & Takeover Tap:** `.listenOnly` `CGEventTap` ignoring own `eventTag`; **Esc × 2 within 1.0 s** immediately aborts execution and releases all held keys/mouse; user mouse/key input pauses active GUI driving.
- **Interface:** NDJSON request/response bridge to persistent `operator-desktop` helper process.

### 10. Filesystem Controller (`app/tools/filesystem.py`)
- **Responsibility:** Deterministic workspace-sandboxed file operations (`list_directory`, `read_file`, `search_files`, `create_directory`, `create_file`, `move_file`, plus approval-gated `delete_file` to macOS Trash rather than permanent `rm`). Enforces symlink resolution + sensitive-file policy (`.env`, `.ssh`, `.keychain`, credentials).
- **Interface:** Sandboxed path resolver + Pydantic-validated handlers.

### 11. Memory Manager (`app/agent/memory.py`) & RAG (`app/rag/`)
- **Responsibility:** Persistent SQLite user preferences (`memories`), task history summaries, and workspace document RAG (`rag_chunks`) using Unicode-safe tokenization (supporting both English and Arabic!) plus Ollama `/api/embed` when available.
- **Interface:** `save`, `recall`, `format_context`, `index_directory`, `search`.

### 12. Context Manager (`app/agent/context.py`)
- **Responsibility:** Separates **Chat Mode** (bounded conversation history with OpenJarvis's 4-stage `compress_context()`) from **GUI Execution Mode** (FreeFall/OpenUltron's stateless **2-message task-only window**: byte-identical system prompt + goal + structured action ledger + latest AX table + optional 1 screenshot, stripping unverified prior prose). Guarantees Ollama KV-cache hits and prevents context drift on `qwen3.5:4b`.
- **Interface:** `build_messages(mode, goal, plan, ledger, observation, memories) -> list[dict]`.

### 13. Permission & Policy Engine (`app/security/permissions.py`, `app/security/policy.py`)
- **Responsibility:** Upgrades OPERATOR's static `(tool_name, risk_level)` checker into a **target-aware, defense-in-depth Policy Engine**:
  1. **Unbypassable `always_ask` tier (FreeFall pattern):** Credentials/password fields (`AXSecureTextField`), payments/checkout/buy, permanent delete, outbound email/message send, quit/close window (`Cmd+Q`/`Cmd+W`), and double-sends **always** require explicit confirmation even in `Auto-Approve` mode.
  2. **Target-aware deterministic risk floor:** Inspects element label, role, ancestor, tooltip, and enclosing dialog text (e.g., typing into `"Post body text field"` is safe; clicking `"Post"` button requires approval; `"Close friends"` is safe; `"Close tab"` requires approval).
  3. **`TypedLine` cross-command scanner + Taint Tracking (FreeFall + OpenJarvis):** Assembles multi-step typed text before Return to block dangerous shell commands; prevents secrets/PII read from local files from flowing into outbound web/notification tools; scrubs secrets before SQLite audit logging.
  4. **DNS-resolving SSRF guard** in `app/security/ssrf.py`.
- **Interface:** `evaluate(action: ActionRequest, target_ctx: ElementContext | None, session_taint: set[str]) -> PermissionDecision`.

### 14. Action Executor (`app/agent/executor.py`)
- **Responsibility:** Decouples execution mechanics from `Orchestrator`: performs pre-action staleness checks, invokes the target controller with timeout + cancellation token checks (`threading.Event`), manages `InjectedInput` anti-self-approval grace (`0.3 s`), and guarantees `release_all()` on cancellation or exception.
- **Interface:** `execute(call: ToolCall, cancel_event: Event) -> RawActionResult`.

### 15. Observation Engine (`app/agent/observer.py`)
- **Responsibility:** Implements FreeFall's `ActOrWait` + OpenUltron's post-click polling: after any mutating desktop/browser action, polls AX/frame state (up to `1.5–2.5 s`, stopping immediately on first settled state change), ignores blinking carets and pre-existing animated churn regions, detects newly opened modal dialogs (`AXDialog`/`AXSheet`), and produces a structured `StateDelta(changed: bool, summary: str, new_dialogs: list, ax_diff_count: int)`.
- **Interface:** `observe_after_action(before: ScreenObservation, action: ToolCall) -> StateDelta`.

### 16. Verification Engine (`app/agent/verifier.py`)
- **Responsibility:** Deterministic-first verification gate that enforces OPERATOR's core rule (*"never claim success without evidence"*):
  - Filesystem tools: verifies path exists/moved (`Path.exists()`).
  - GUI/Browser actions: checks `StateDelta.changed` and active app match (`_app_check`).
  - **Checked `"Done."` Gate:** If the model attempts to finish immediately after a `no_change` action or failed tool without acknowledging failure, blocks completion and injects explicit corrective feedback (`"Last action produced no visible or AX change — verify or try another approach."`).
- **Interface:** `verify_step(action, outcome, delta) -> StepVerification`, `verify_done(ledger, proposed_answer) -> DoneVerification`.

### 17. Failure Recovery Engine (`app/agent/recovery.py`)
- **Responsibility:** Handles structured recovery instead of blind retries:
  - Integrates upgraded **`LoopGuard`** (OpenJarvis's SHA-256 duplicate cap + period-2/3 `A-B-A-B` ping-pong detector + OpenUltron's 2-dead-click spray breaker).
  - Maps known client refusals (`stale_target`, `ax_focus_failed`, `off_target_window`, `secure_field`, `no_change`) to concrete deterministic recovery hints (e.g., refresh AX table → try Set-of-Mark vision fallback → escalate to `qwen3.5:9b` → or stop cleanly and report to user).
- **Interface:** `on_failure(step_result, loop_state) -> RecoveryDirective(action="retry_with_hint" | "fallback_vision" | "escalate_9b" | "abort", message)`.

### 18. Unified Logging, Telemetry & Evaluation Store (`app/storage/database.py`, `app/eval/`)
- **Responsibility:** Consolidates OPERATOR's 3 separate SQLite connections (`TaskStore`, `MemoryManager`, `KnowledgeBase`) onto **one thread-safe WAL-mode SQLite database** (`PRAGMA journal_mode=WAL; busy_timeout=5000;` with lock), adding:
  - Secret-scrubbed tool audit logs (`typed_text` masked on sensitive fields).
  - Full per-step telemetry (`model`, `ttft_ms`, `prompt_tokens`, `eval_tokens`, `tok_per_s`, `vram_mb`, `observation_ms`, `verified`).
  - Privacy-safe **JSONL Trajectory Export** for offline benchmark replay and future dataset curation.
- **Interface:** `DatabaseManager` (shared WAL connection pool), `TaskStore`, `TrajectoryExporter`.

---

## 4. Recommended Architecture Decisions (ADRs)

| # | Decision | Rationale |
| :--- | :--- | :--- |
| **ADR-1** | **Extend compiled Swift helper pattern (`operator-desktop`) instead of PyObjC or PyAutoGUI** | Proven by `app/voice/macos_speech.swift` (compiles cleanly with Swift `6.4.4`, zero Python `3.14` ABI breakage, direct access to `ScreenCaptureKit`, `AXUIElement`, `CGEvent`, `Carbon TIS`, and `Vision` OCR inside `OPERATOR.app`). |
| **ADR-2** | **AX `#N` Element Grounding first; Set-of-Mark / `norm1000` Vision strictly as fallback** | Empirically proven on Apple M5: AX `#N` achieved **100% exact center in 0.43 s** vs **0% raw pixels** and **~42 px drift** with `norm1000` vision. |
| **ADR-3** | **Keep `qwen3.5:4b` (`nvfp4`) as primary resident model; mutually exclusive `qwen3.5:9b` escalation** | `4b` uses 3.77 GB RAM (vs 7.27 GB for `9b`), is 2×–4× faster, and matched `9b` on 20-tool selection & AX grounding. Unloading before swap prevents 16 GB RAM thrashing. |
| **ADR-4** | **Stateless 2-message sliding window for GUI action loops** | Adopted from FreeFall + OpenUltron; preserves Ollama KV-cache prefix reuse and prevents 4B models from being misled by their own earlier unverified prose. |
| **ADR-5** | **Unbypassable `always_ask` safety floor + Esc×2 `CGEventTap` kill switch BEFORE enabling mouse/keyboard injection** | Mandatory prerequisite so even `Auto-Approve` mode can never silently leak passwords, authorize payments, send emails, or get stuck in an unstoppable click loop. |
| **ADR-6** | **Single WAL-mode SQLite database with lock + scrubbed arguments** | Fixes current 3-connection concurrency hazard across PySide6 UI + worker threads and prevents plaintext credential persistence. |
