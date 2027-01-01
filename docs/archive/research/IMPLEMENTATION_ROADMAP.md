# OPERATOR — Prioritized Implementation Roadmap & Backlog

**Hardware & Runtime Constraints:** Apple M5 (16 GB unified memory), macOS `27.2.1`, Python `3.14.10`, Swift `6.4.4` CLT, local Ollama (`qwen3.5:4b` primary, `qwen3.5:9b` escalation).  
**Guiding Rule:** Zero heavy model downloads, zero Python `3.14`-incompatible dependencies (avoid `PyObjC`, `onnx-asr`, `torch`, `openjarvis` package), and **never enable mouse/keyboard injection before the kill switch and target-aware safety gate are in place**.

---

## Track 1 — Immediate Improvements (High ROI, Pure Python, 1–2 Days)

| ID | Change | Priority | Expected Benefit | Difficulty | Dependencies |
| :--- | :--- | :---: | :--- | :---: | :--- |
| **I-1** | **Unify SQLite WAL Storage + Secret Scrubbing** | **P0** | Eliminates 3-connection concurrency crashes across UI/workers; prevents plaintext secrets/passwords in `tool_events`. | Low | stdlib `sqlite3`, `re` |
| **I-2** | **DNS-Resolving SSRF Guard + Prompt-Injection Fencer** | **P0** | Closes DNS-rebinding SSRF hole in `browser.py`; wraps untrusted web/doc text in structured safety fences (OpenJarvis pattern). | Low | stdlib `socket`, `ipaddress` |
| **I-3** | **Dynamic Tool-Group Subsetting + Zero-Model Instant Lane** | **P0** | Cuts `qwen3.5:4b` tool latency ~40% (`2.44 s → ~1.4 s`) and drops simple commands (`open Safari`, `new tab`, `list files`, `ping`) to `<50 ms`. | Low–Med | None |
| **I-4** | **Multimodal `images` Support + Telemetry in `OllamaClient`** | **P0** | Unlocks `qwen3.5:4b` native vision (`0.43 s` on M5) and captures `ttft_ms`, `eval_tps`, `vram_mb` per call + `unload()`. | Low | `requests` |
| **I-5** | **Fix Arabic/Unicode RAG Tokenization + Sync `README.md`** | **P1** | Fixes `[a-z0-9_]+` dropping Arabic tokens in `LocalHashEmbedder`; brings tool count & docs in sync with code. | Low | None |

### Implementation Steps, Files & Acceptance Criteria (Track 1)
- **Files to Create:** `app/storage/db_manager.py`, `app/security/scrubber.py`, `app/security/ssrf.py`, `app/agent/intent.py`, `tests/test_security_hardening.py`, `tests/test_instant_lane.py`.
- **Files to Modify:** `app/storage/database.py`, `app/agent/memory.py`, `app/rag/retrieval.py`, `app/rag/embeddings.py`, `app/tools/browser.py`, `app/tools/registry.py`, `app/llm/ollama_client.py`, `app/agent/orchestrator.py`.
- **Acceptance Criteria:**
  - Single WAL connection with `threading.RLock()` passes concurrent read/write stress test (10 threads × 50 ops, 0 `OperationalError: database is locked`).
  - `check_ssrf("http://127.0.0.1.nip.io")` and octal/hex/IPv6-mapped loopback addresses are blocked.
  - Secrets (`sk-...`, `gho_...`, `password=...`) are masked before SQLite write.
  - Instant lane handles `"open Safari"`, `"new tab in Safari"`, `"list workspace files"` with `0` LLM calls in `<100 ms`.
  - `OllamaClient.chat_messages(..., images=[b64])` passes live vision smoke test on `qwen3.5:4b`.

---

## Track 2 — Core Architecture Improvements (2–3 Days)

| ID | Change | Priority | Expected Benefit | Difficulty | Dependencies |
| :--- | :--- | :---: | :--- | :---: | :--- |
| **C-1** | **Model-Independent `ModelAdapter` + `ModelRouter`** | **P0** | Clean protocol isolating Qwen-specific quirks (`think=False`, `norm1000`, `<think>` strip, XML retry) and enforcing mutually exclusive `4b`/`9b` memory loading. | Medium | None |
| **C-2** | **Mid-Task Cancellation (`cancel_event`) & Upgraded `LoopGuard`** | **P0** | Lets `Esc` abort a running `AgentWorker` immediately; adds OpenJarvis period-2/3 ping-pong (`A-B-A-B`) detection + OpenUltron 2-dead-click spray breaker. | Medium | None |
| **C-3** | **Target-Aware Policy Engine + Unbypassable `always_ask` + `TypedLine`** | **P0** | Enables safe GUI interaction: distinguishes clicking `"Save"` from `"Delete"`/`"Send"`/`"Pay"`; keeps credentials/payments/quits unbypassable even in `Auto-Approve` mode. | Medium | None |
| **C-4** | **Modularize `app/ui/window.py` (1,057 LOC → Focused Modules)** | **P1** | Splits Workspace, Approval Center, History, Settings, and Workers into maintainable modules under `app/ui/`. | Low–Med | `PySide6` |

### Implementation Steps, Files & Acceptance Criteria (Track 2)
- **Files to Create:** `app/llm/base.py`, `app/llm/router.py`, `app/agent/loop_guard.py`, `app/agent/context.py`, `app/security/policy.py`, `app/security/taint.py`, `tests/test_policy_and_loop_guard.py`.
- **Files to Modify:** `app/llm/ollama_client.py`, `app/agent/orchestrator.py`, `app/security/permissions.py`, `app/ui/window.py`.
- **Acceptance Criteria:**
  - `LoopGuard` catches `A-B-A-B` ping-pong on cycle 2 and 2 consecutive `no_change` clicks.
  - `PolicyEngine` allows typing into `"Post body text field"`, requires confirmation on clicking `"Post"` or `"Delete"` button, and forces confirmation on `AXSecureTextField` even when `mode="auto"`.
  - Clicking Stop / pressing `Esc` cancels an in-flight multi-step run within `<200 ms` and logs status `"cancelled"`.

---

## Track 3 — Computer Perception Engine (3–4 Days, Biggest Capability Leap)

| ID | Change | Priority | Expected Benefit | Difficulty | Dependencies |
| :--- | :--- | :---: | :--- | :---: | :--- |
| **P-1** | **Native macOS Swift Perception Helper (`operator-desktop`)** | **P0** | Unlocks real macOS `AXUIElement` `#1..#150` element tables (transient dialogs/menus first!), `AXManualAccessibility` ledger for Chrome/Electron, and `ScreenCaptureKit` 1280px capture with zero Python 3.14 ABI risk. | High | Apple Swift CLT (`swiftc`, already installed) |
| **P-2** | **Fail-Closed `SecureFieldMask` + Password-Manager Blackout** | **P0** | Prevents passwords, 2FA codes, and vault windows (1Password, Keychain, Apple Passwords) from ever entering screenshots or LLM prompts. | High | Swift `ApplicationServices`, `CoreImage` |
| **P-3** | **256×160 `FrameGate` Diffing + `Mapping.toGlobal` HiDPI Geometry** | **P1** | Detects genuine screen changes (`changed_rect`) while filtering blinking carets; maps `norm1000` and pixel centers accurately across Retina/multi-display setups. | Medium | Swift `CoreGraphics` |
| **P-4** | **Set-of-Mark (SoM) Visual Tag Overlay + Apple Vision OCR Fallback** | **P1** | Lets `qwen3.5:4b` click unlabeled icon buttons accurately via numbered visual tags + read custom-rendered text via `VNRecognizeTextRequest`. | Medium | Swift `Vision`, `CoreGraphics` |

### Implementation Steps, Files & Acceptance Criteria (Track 3)
- **Files to Create:** `app/desktop_helper/operator_desktop.swift`, `app/perception/__init__.py`, `app/perception/bridge.py`, `app/perception/grounding.py`, `app/perception/models.py`, `tests/test_perception.py`.
- **Files to Modify:** `scripts/install_macos_app.sh` (compile `operator-desktop` into `OPERATOR.app/Contents/MacOS/`), `app/main.py`.
- **Acceptance Criteria:**
  - `operator-desktop ax` returns `#1..#150` JSON for Finder/Safari/FixtureApp in `<100 ms`, listing open `AXDialog`/`AXSheet` items before main window chrome.
  - Focusing a password field (`AXSecureTextField`) or opening Apple Passwords returns `frame_held: true` / blacked-out rect — zero password pixels in JPEG.
  - `Mapping.toGlobal` unit tests pass for 1× standard, 2× Retina, and negative-coordinate secondary displays.
  - `observe_screen` tool returns compact AX table by default (`include_image=False`) and redacted JPEG + SoM tags only on fallback.

---

## Track 4 — Browser & Desktop Control (3–4 Days)

| ID | Change | Priority | Expected Benefit | Difficulty | Dependencies |
| :--- | :--- | :---: | :--- | :---: | :--- |
| **D-1** | **Global Kill Switch (`Esc × 2`) + Human Takeover `CGEventTap`** | **P0 (Blocker for D-2!)** | Non-negotiable safety prerequisite: instant human override, `eventTag` self-filtering, `releaseAll()` on exit/crash, and system-wide `Ctrl+Space` voice hotkey! | High | Swift `CoreGraphics` (`CGEventTap`) |
| **D-2** | **AX-First + Tagged `CGEvent` Desktop Actions** | **P0** | Real `click_element(#N)`, `type_into_element(#N, text)` (with 200 ms Chromium AX settle), `click_point`, `scroll`, `press_key` (`Return`/`Tab`/`Esc`/arrows, Carbon TIS layout-aware), and pre-click `ElementSnapshot` staleness checks. | High | `operator-desktop` Swift helper |
| **D-3** | **Optional Playwright DOM Controller (`app/tools/browser_playwright.py`)** | **P1** | Unlocks multi-step JS web workflows (T04–T06, T10) with injected `[data-op-id]` tags + OpenJarvis multi-rung locator ladder + 2-min idle browser auto-shutdown (protecting 16 GB RAM). | Medium | Optional `playwright` (verify cp314 wheel first) |
| **D-4** | **Trash-Safe `delete_file` Tool (Approval-Required)** | **P2** | Lets OPERATOR clean up files safely via macOS Trash (`NSFileManager.trashItem` / Finder) instead of permanent `unlink`. | Low | None |

### Implementation Steps, Files & Acceptance Criteria (Track 4)
- **Files to Create:** `app/tools/desktop_gui.py`, `app/tools/browser_playwright.py`, `tests/test_desktop_gui.py`, `tests/test_browser_playwright.py`.
- **Files to Modify:** `app/desktop_helper/operator_desktop.swift`, `app/tools/desktop.py`, `app/tools/filesystem.py`, `app/llm/prompts.py`, `app/main.py`.
- **Acceptance Criteria:**
  - Pressing `Esc` twice within `1.0 s` immediately aborts active action queue, releases held modifiers/mouse, and transitions HUD to idle.
  - Clicking `#N` after the button moves `>2 pt` fails safely with `stale_target` instead of clicking wrong coordinates.
  - `type_into_element` types cleanly into Chrome/Safari/Notes without duplicating characters.
  - Playwright browser auto-closes after idle timeout and passes DNS SSRF tests.

---

## Track 5 — Agent Reliability & Verification (2–3 Days)

| ID | Change | Priority | Expected Benefit | Difficulty | Dependencies |
| :--- | :--- | :---: | :--- | :---: | :--- |
| **R-1** | **`ActOrWait` Post-Action Observer + Modal Dialog Detector** | **P0** | Polls AX/FrameGate after GUI clicks (up to `2.0 s`), waits out spinners/page loads, ignores blinking carets, and immediately reports newly opened `AXDialog`/`AXSheet`. | Medium | Track 3 (`operator-desktop`) |
| **R-2** | **Deterministic `Verifier` + Checked `"Done."` Gate** | **P0** | Prevents `qwen3.5:4b` from falsely declaring success after `no_change` or denied actions; verifies filesystem/app postconditions. | Medium | Track 5 (`R-1`) |
| **R-3** | **4-Rung `RecoveryEngine` (Refresh → Vision SoM → `9b` Escalate → Abort)** | **P1** | Turns dead clicks, stale targets, and unexpected modals into structured self-correction; cleanly swaps `4b → 9b` only when stuck. | Medium | Tracks 2, 3, 5 |
| **R-4** | **Deterministic PySide6 `FixtureApp` + 12-Task Benchmark Runner** | **P0** | Implements `BENCHMARKING_PLAN.md` so every prompt/architecture change is empirically scored on `qwen3.5:4b` vs `9b`. | Medium | `PySide6`, `unittest` |

### Implementation Steps, Files & Acceptance Criteria (Track 5)
- **Files to Create:** `app/agent/observer.py`, `app/agent/verifier.py`, `app/agent/recovery.py`, `tests/bench/fixture_app.py`, `tests/bench/tasks_v1.json`, `tests/bench/runner.py`, `tests/bench/report.py`, `tests/test_verification_recovery.py`.
- **Files to Modify:** `app/agent/orchestrator.py`.
- **Acceptance Criteria:**
  - Simulated `no_change` click followed by `"Done."` is rejected by `Verifier` in unit tests.
  - Live `qwen3.5:4b` passes T01–T12 benchmark suite at `>= 85%` completion and `0` unauthorized actions.

---

## Track 6 — Memory, Observability & Learning (2 Days)

| ID | Change | Priority | Expected Benefit | Difficulty | Dependencies |
| :--- | :--- | :---: | :--- | :---: | :--- |
| **M-1** | **Per-App Notes & Session-Scoped Task Context** | **P1** | Stores sanitized per-app tips (e.g., *"In Safari, use Cmd+L for address bar"*) injected only when that app is active (FreeFall `AppNotes` pattern). | Low | Unified SQLite |
| **M-2** | **SQLite FTS5 + Hybrid BM25/Cosine RAG Search** | **P1** | Replaces O(N) Python cosine scan with SQLite FTS5 lexical + vector RRF hybrid retrieval (works cleanly for English + Arabic, zero new deps!). | Medium | stdlib `sqlite3` FTS5 |
| **M-3** | **Privacy-Safe Trajectory Exporter + Failure Diagnostics Report** | **P1** | Exports secret-scrubbed JSONL trajectories and aggregates failure causes (wrong tool, stale target, no_change, refusal) to drive prompt/tool fixes. | Low | Track 1 (`I-1`) |

### Implementation Steps, Files & Acceptance Criteria (Track 6)
- **Files to Create:** `app/storage/trajectories.py`, `tests/test_hybrid_rag_and_traces.py`.
- **Files to Modify:** `app/agent/memory.py`, `app/rag/retrieval.py`, `app/storage/database.py`.
- **Acceptance Criteria:**
  - Hybrid FTS5 + cosine search retrieves exact keyword and semantic matches across English and Arabic docs in `<15 ms`.
  - Exported JSONL trajectories contain zero raw passwords/tokens and replay cleanly in simulator benchmark mode.

---

## Track 7 — Advanced Model Optimization (Deferred — Only After Tracks 1–6)

| ID | Change | Priority | Expected Benefit | Difficulty | Dependencies |
| :--- | :--- | :---: | :--- | :---: | :--- |
| **A-1** | **Prompt & Tool-Description A/B Optimization on Real Benchmark** | **P2** | Data-driven iteration on `ORCHESTRATOR_SYSTEM_PROMPT` and tool descriptions scored directly on T01–T12 (keeping only changes that strictly improve pass rate & safety). | Low–Med | Track 5 (`R-4`) |
| **A-2** | **Streaming Response Tokens + Live Audio Cues + Action Highlight Overlay** | **P2** | Streams partial text to Workspace + TTS sentence queue (cutting time-to-first-spoken-word ~50%) and flashes a brief target highlight border on clicked AX rects. | Medium | `PySide6`, `OllamaClient` SSE |
| **A-3** | **Optional MLX LoRA on Verified Trajectories (Gated!)** | **P3 (Gated)** | Only pursue if `qwen3.5:4b` plateaus `<85%` on reasoning/selection after Tracks 1–6 AND ≥500 verified trajectories exist; prefer Apple-Silicon-native `mlx-lm` over PyTorch/`bitsandbytes`. | High | `mlx-lm` (deferred) |

---

## Recommended Execution Order ("First, Second, Third")

```mermaid
flowchart LR
    S1["1st: Track 1 + Track 2\nWAL DB, Secret Scrub, SSRF,\nInstant Lane, Tool Subsetting,\nOllama Vision, LoopGuard,\nTarget-Aware Policy"] --> S2["2nd: Track 3 + D-1\nSwift operator-desktop:\nAX #1..#150, Password Mask,\nFrameGate, Esc x2 Kill Switch"]
    S2 --> S3["3rd: Track 4 (D-2/D-3) + Track 5\nAX/CGEvent Actions, ActOrWait,\nVerifier + Checked Done,\nFixtureApp + 12-Task Benchmark"]
    S3 --> S4["4th: Track 6 + Track 7\nHybrid FTS5 RAG, Per-App Notes,\nTrajectory Export, Streaming,\nA/B Benchmark Tuning"]
```

1. **Implement FIRST (Foundation & Safety):** Track 1 (`I-1..I-4`) + Track 2 (`C-1..C-3`) — immediately makes OPERATOR v2 faster, thread-safe, vision-capable, and policy-hardened without breaking anything.
2. **Implement SECOND (Eyes + Emergency Brake):** Track 3 (`P-1..P-3`) + Track 4 (`D-1` Kill Switch & Takeover Tap) — gives OPERATOR real macOS AX `#N` eyes, fail-closed password redaction, and an unbreakable `Esc × 2` kill switch before a single mouse click is enabled.
3. **Implement THIRD (Hands + Verification + Proof):** Track 4 (`D-2`, optional `D-3`) + Track 5 (`R-1..R-4`) — enables AX-first desktop control, post-action verification, self-correction, and live `qwen3.5:4b` vs `9b` benchmark scoring against the 12-task `FixtureApp` suite.
4. **Implement FOURTH (Polish & Learning):** Track 6 + Track 7 — hybrid FTS5 RAG, trajectory diagnostics, response streaming, and empirical A/B optimization.

---

*Ready for your review and approval. No existing OPERATOR application files have been modified.*
