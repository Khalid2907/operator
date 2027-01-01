# Rivo (formerly OPERATOR) — Engineering Log

Tracks architecture decisions, modules built, concepts learned, tests run, bugs fixed, and next steps.

## 2026-12-27 — Spec Lock-In & Phase 1 Upgrade

### Decisions Locked
- **Target product:** OPERATOR v1.0 — advanced local AI desktop agent.
- **Hardware constraint:** 16GB RAM MacBook Air → start with `qwen3.5:4b`, benchmark `qwen3.5:9b`, avoid running multiple large models simultaneously.
- **UI choice:** `PySide6` (keeps stack in Python) after the agent engine is working.
- **Security model:** LLM proposes actions; Python application enforces permissions and approvals.
- **Documentation:** Keep `README.md` as the spec overview and this file as the running engineering log.

### Environment Verified
- Python `3.14.10` in `.venv` (`~/khalid-ai/operator`)
- Installed packages: `requests`, `pydantic`, `python-dotenv`, `PySide6`
- Local Ollama models verified via API: `qwen3.5:4b`, `qwen3.5:2b`, `qwen3.5:9b`, `deepseek-coder-v2:latest`

---

## 2026-12-28 — Phases 2–10 Complete (OPERATOR v1.0)

### Modules Implemented
- **Phase 2 (Planning):** `app/llm/schemas.py` (`PlanStep`, `ExecutionPlan`), `app/llm/prompts.py`, `app/agent/planner.py` using Ollama structured JSON output (`format` + `think=False`).
- **Phase 3 (Tool-Calling & Security):** `app/security/permissions.py` (`PermissionChecker` with `safe` / `approval_required` / `blocked` + pluggable `approval_handler` for CLI or UI), `app/tools/registry.py` (`ToolRegistry` with Pydantic validation and Ollama tool schema export).
- **Phase 4 (Filesystem):** `app/tools/filesystem.py` — 5 sandboxed tools (`list_directory`, `read_file`, `search_files`, `create_file`, `move_file`) with strict path-traversal and symlink-escape protection.
- **Phase 5 (Browser):** `app/tools/browser.py` — read-only `fetch_webpage` and `extract_links` with SSRF protection (blocks private/loopback IPs and non-HTTP schemes), HTML stripping, and untrusted-content warnings.
- **Phase 6 (Orchestration & Auditing):** `app/agent/orchestrator.py` (plan-then-execute loop, duplicate failed-call loop guard, max-step guard, live event callback), `app/storage/database.py` (SQLite `tasks` and `tool_events` audit log).
- **Phase 7 (macOS Desktop):** `app/tools/desktop.py` — safe inspection (`get_active_app`, `list_running_apps`, sandboxed `take_screenshot`) and approval-gated actions (`open_application`, `send_notification`, `set_clipboard`) using fixed argv lists with zero arbitrary shell execution.
- **Phase 8 (Memory & RAG):** `app/agent/memory.py` (SQLite key-value preference store + tools), `app/rag/embeddings.py` (Ollama `/api/embed` + deterministic offline `LocalHashEmbedder` + cosine similarity), `app/rag/retrieval.py` (`KnowledgeBase` chunking, SQLite vector persistence, and semantic search tools).
- **Phase 9 (Desktop UI):** `app/ui/window.py` — PySide6 dark-mode control center (`python -m app.main --ui`) with Agent Workspace, live Execution Monitor, thread-safe Approval Center (`ApprovalBridge`), SQLite Task History viewer, and Settings/RAG controls.
- **Phase 10 (Testing & Evaluation):** 26 offline unit tests (`tests/test_core.py`, `tests/test_browser.py`, `tests/test_desktop.py`, `tests/test_memory_rag.py`) and benchmark scorecard harness (`tests/eval_suite.py`).

### Verification Results
- `python -m unittest discover -s tests -p "test_*.py" -v`: **26/26 passed** (0.011s)
- `python -m tests.eval_suite`: **7/7 benchmark cases**, 100% task completion, 100% tool selection, 100% verification, **0 unauthorized actions**, 1/1 failure recovery.

---

## 2026-12-28 — OPERATOR v2.0 (Voice Control & Floating HUD)

### Reference Analysis (Freefall & OpenUltron)
- **From Freefall (`freefall-main`):** Adopted Apple on-device `SFSpeechRecognizer` + `AVAudioEngine` (runs natively on Apple Silicon without API keys or heavy Whisper downloads), compact always-on-top companion HUD, `Esc` barge-in, readiness diagnostics, and bundling the speech executable inside `OPERATOR.app/Contents/MacOS/` so macOS permissions attach to the app bundle.
- **From OpenUltron (`OpenUltron`):** Adopted silence-based RMS endpointing (auto-finalize after pause in hands-free mode) and sentence-chunked queued TTS playback with instant cancellation.

### Modules Implemented
- `app/voice/macos_speech.swift` & `app/voice/stt.py`: Native Swift speech helper emitting NDJSON (`ready`, `level`, `partial`, `final`, `error`) + Python `MacOSSpeechRecognizer`.
- `app/voice/tts.py`: Markdown-stripping, sentence-chunked `VoiceSpeaker` over macOS `say` with instant barge-in `stop()`.
- `app/voice/commands.py`: Bilingual (English & Arabic) spoken approval (`approve`/`deny`) and stop-command detection.
- `app/ui/voice_hud.py`: Skydive-style draggable translucent `FloatingVoiceHUD` pill with animated state orb, 7-bar reactive mic waveform, live streaming transcript, and inline Approve/Deny buttons.
- `app/ui/markdown_render.py` & `app/ui/window.py`: Full Markdown table/list/code rendering, structured Execution Monitor cards, `Ctrl+Space` & `Esc` voice controls, and Settings & Voice readiness checks.
- `scripts/install_macos_app.sh`: Compiles `operator-speech` into `/Applications/OPERATOR.app/Contents/MacOS/` with `NSMicrophoneUsageDescription` and `NSSpeechRecognitionUsageDescription`.

---

## 2026-12-29 — Project Renamed from OPERATOR to Rivo

- Rebranded the local AI desktop agent across prompts, CLI, PySide6 UI (`RivoMainWindow`, Floating Voice HUD), native macOS speech helper (`rivo-speech`), macOS app bundle (`/Applications/Rivo.app`, `com.khalid.rivo`), `.env.example`, tests, and GitHub repository (`Khalid2907/rivo`).
- Preserved backwards-compatible env var fallbacks (`OPERATOR_WORKSPACE`, `OPERATOR_DB_PATH`, `OPERATOR_SPEECH_BIN`) and `OperatorMainWindow` class alias while keeping `qwen3.5:4b` as the local Ollama LLM model.

---

## 2026-12-29 — Structured Personal Memory & Contextual Retrieval Engine

### Architecture Implemented
- **`app/memory/models.py`:** Pydantic schemas (`MemoryRecord`, `MemoryRelation`, `RetrievalHit`) across 12 standard categories + isolated `restricted_sensitive`, 7 classifications (`FACT`, `PREFERENCE`, `GOAL`, `PROJECT`, `HISTORICAL`, `INFERENCE`, `UNKNOWN`), 3 scopes (`personal`, `project`, `interaction`), confidence scores, confirmation timestamps, and review dates.
- **`app/memory/store.py`:** `PersonalMemoryStore` backed by SQLite WAL (`personal_memories`, `memory_history`, `memory_optouts`) plus local-only categorized JSON mirror (`data/personal_memory/{profile,knowledge,projects,interactions,retrieval,feedback}/` + `memory_manifest.json`). Enforces credential blocking, topic opt-outs, non-destructive edit/delete history, supersede linking, and prevents silent `INFERENCE → FACT` promotion.
- **`app/memory/retriever.py` & `app/rag/embeddings.py`:** Upgraded `LocalHashEmbedder` with Arabic/English Unicode normalization and n-gram hashing; built `MemoryRetriever` with domain routing, proportional dynamic project matching, 1-hop relation graph expansion, dynamic relative cutoff, and `[HISTORICAL]` / `[UNKNOWN]` / `[NEEDS_CONFIRMATION]` prompt tagging.
- **`app/agent/memory.py`, `app/agent/orchestrator.py`, `app/main.py`, `app/ui/window.py`:** Wired task-scoped contextual retrieval (`query=goal`) into every `Orchestrator` turn, added `save_structured_memory` tool (26 total tools), added CLI `memory [query]` inspection, and added the **Personal Memory** tab (filter, retrieval tester, confirm, delete, JSON export) in `RivoMainWindow`.
- **`tests/test_personal_memory.py`:** Added 7 offline unit tests covering CRUD/history, inference confirmation guards, supersede linking, credential/opt-out blocking, restricted isolation, bilingual Arabic/English contextual retrieval, and `Orchestrator` query-scoped injection.

---

## 2026-12-29 — Computer-Use Infrastructure & First Contact Mission

### Modules Implemented
- **`app/computer/native/rivo_computer.swift` & `app/computer/native.py`:** Zero-dependency native macOS Swift helper (`rivo-computer`, `174 KB`) using built-in `AppKit`, `ApplicationServices` (AXUIElement tree walk, semantic `find`, `AXPress`, `AXSetValue`, secure password field refusal), `CoreGraphics` (`CGEvent` mouse/keyboard/scroll, `CGWindowList`), and `Vision` (bilingual English/Arabic OCR). Also compiled into `/Applications/Rivo.app/Contents/MacOS/rivo-computer` via `scripts/install_macos_app.sh`.
- **`app/computer/system_info.py` & `app/computer/fs_index.py`:** Passive host hardware/OS/browser/app discovery (`151` apps) and SQLite WAL `FilesystemIndex` with strict exclusions for `.ssh`, `.env`, `*.pem`/`*.key`, `Keychains`, `Cookies`, and financial records.
- **`app/computer/perception.py`, `app/computer/cdp.py`, `app/computer/controllers.py`:** `PerceptionEngine` (TCC probing, full/window/region `screencapture`, SHA-256 visual diffing, Vision OCR, Qwen 3.5 VLM analysis), semantic-first `DesktopController` / `ApplicationController`, and dual-backend isolated `BrowserController` (Playwright when installed + zero-dependency ephemeral Chrome CDP fallback).
- **`app/computer/session_state.py`, `app/security/permissions.py`, `app/tools/registry.py`, `app/tools/computer.py`:** Temporary session state separated from `PersonalMemoryStore`, configurable autonomy levels (`assisted`/`balanced`/`autonomous`) with 11 permission categories and optional `data/autonomy_policy.json`, deterministic tool verifiers, and 26 new computer-use tools (`52` total tools).
- **`docs/computer_use/`:** Delivered all 6 reports (`SYSTEM_RECONNAISSANCE.md`, `DEVICE_RESOURCE_INVENTORY.md`, `COMPUTER_USE_ARCHITECTURE.md`, `PERMISSION_AND_SECURITY_AUDIT.md`, `COMPUTER_USE_IMPLEMENTATION_ROADMAP.md`, `FIRST_CONTACT_EXECUTION_REPORT.md`) including live Apple M5 `qwen3.5` (2B/4B/9B) vision benchmarks and First Contact execution trace.

---

## 2026-12-31 — Model Optimization & Agent Intelligence Upgrade (4.31× Speedup)

### Bottlenecks Diagnosed & Fixed
1. **52-Tool Prompt Bloat (`6,521` prompt tokens / `6.76 s` per call on `qwen3.5:4b`):** Added `ToolRouter` (`app/tools/router.py`) + dynamic `discover_tools` escape hatch, cutting prompt schemas to `4–12` relevant tools per turn (`1,311` avg prompt tokens, **-79.9%** tokens, **`1,570 ms`** avg latency = **`4.31×` faster** on Apple M5, and fixed `browser_navigate` vs `open_browser_tab` confusion).
2. **Real Ollama `qwen3.5` XML Tool-Call Bug Discovered & Fixed:** Empirically discovered on Ollama `0.40.26` (`mlx`) that setting `repeat_penalty > 1.0` penalizes repeated closing XML tokens (`</function>` vs `</parameter>`) inside Qwen 3.5's native tool-call format, causing HTTP 500 `XML syntax error`. Locked `repeat_penalty=1.0` across all `InferenceProfile` presets (`app/llm/profiles.py`) and added automatic XML-glitch retry self-healing in `OllamaClient.chat_messages()`.
3. **Multi-Turn Memory & Context Compaction (`app/agent/context.py`):** Added bounded `ConversationBuffer` (`max_turns=6`, resettable via UI `Clear` / CLI `clear`) and `compact_tool_outcome()` to prevent large JSON tool outputs from blowing up the 4B KV cache.
4. **Argument Auto-Repair, Dynamic Replanning & Hybrid Grounding:** Added safe single-field alias auto-repair (`app→app_name`, `file→path`, etc.) + concise 1-line validation errors in `ToolRegistry`, `Planner.replan()` triggered once on recoverable multi-step failures, 3-tier Retina-scaled `ground_ui_target` (`AX → Vision fast OCR → VLM`), and real token/speed telemetry in SQLite `TaskStore` and the PySide6 Execution Monitor.

---

## 2026-12-31 — OpenAI SkyDive-Inspired Voice & Computer Handoff System

- **Research & Architecture (`docs/computer_use/SKYDIVE_HANDOFF_ARCHITECTURE.md`):** Researched OpenAI Skydive (Software Applications Inc. "Sky" acquisition: live visual/audio co-piloting, seamless human↔agent takeover, mid-action voice redirection, visual overlays/annotations) and mapped every core UX pillar into a 100%-local Apple Silicon implementation.
- **Handoff & Live Steering (`app/computer/handoff.py`, `app/voice/commands.py`, `app/agent/orchestrator.py`):** Added thread-safe `HandoffController` (`agent_acting` / `paused_human` / `waiting_approval` / `cancelled`), physical mouse takeover detection (`QCursor.pos()` delta with agent-move grace window), bilingual spoken handoff commands (`take over`/`pause`/`continue`/`cancel`/`استنى`/`كمل`/`الغي`), live `[LIVE VOICE REDIRECT]` mid-action steering with dynamic tool re-routing, and automatic frontmost-window context injection at task start.
- **Screen Overlay & Voice Clicking (`app/ui/screen_overlay.py`, `app/ui/voice_hud.py`, `app/ui/window.py`, `app/tools/computer.py`):** Built click-through transparent `ScreenOverlayHUD` (glowing control border, animated target ring/box, floating captions), `click_on_screen` (3-tier ground → highlight → AX/coordinate click), `annotate_screen` (visual guidance without clicking), `Take Over`/`Hand Back`/`Redirect` HUD buttons, and non-blocking macOS sound cues.

---

## 2026-12-31 — Isolated Personal Data & Training Vault (`~/.rivo-private/`) + Git Privacy Hooks

- **Isolated Out-of-Repo Storage (`app/security/vault.py`):** Moved personal SQLite DB (`rivo.db`), `personal_memory/`, `autonomy_policy.json`, and dedicated `training_data/{conversations,writing_samples,voice_recordings,eval_sets}` completely outside the public Git repo into `~/.rivo-private/` with enforced owner-only permissions (`chmod 700` dirs / `chmod 600` files).
- **Automated Pre-Commit & Pre-Push Privacy Gate (`scripts/privacy_guard.py`, `scripts/install_git_hooks.sh`):** Installed local Git hooks blocking forbidden directories/extensions (`data/`, `training_data/`, `*.db`, `*.wav`, `.env`, `*.pem`), credential patterns, and user-local blocklist terms stored exclusively inside `~/.rivo-private/privacy_blocklist.txt` (never committed to Git).
- **Hardened Exclusions:** Updated `.gitignore` and `FilesystemIndex` (`EXCLUDED_DIR_NAMES`) so private vault and training folders are never staged or scanned by workspace indexing.

---

## 2026-12-31 — Real Desktop Screen Control First & Handoff Bug Fixes

### Root Causes Fixed From Live Audit Logs
1. **Invisible Headless Browser Chosen Over Real Mac Apps:** Fixed `ToolRouter` (`app/tools/router.py`) and prompts (`app/llm/prompts.py`) to dynamically include installed macOS app names and route `desktop_screen` (`focus_window`, `open_browser_tab`, `click_on_screen`, `type_text`, `capture_screen`, `request_human_handoff`) while suppressing invisible headless `browser_navigate` for app/account/screen tasks.
2. **12-Step Repeat-Call Loop on `ok=True` (404 Pages):** Upgraded `Orchestrator` loop guard to block 3 consecutive identical tool calls even when `ok=True`.
3. **False Mouse Takeover While Thinking & Missing Cancel Controls:** Armed physical mouse-takeover monitoring in `HandoffController` ONLY after Rivo actually moves/clicks the cursor, hid the glowing overlay border during plain text chat, added `request_human_handoff` tool + HUD **Stop Task** button.
4. **Native Mach-O `Rivo.app` Launcher + One-Click macOS Permission Button:** Replaced the bash launcher script with compiled Swift Mach-O binary (`app/ui/macos_launcher.swift`, ad-hoc signed with `com.khalid.rivo`) so macOS TCC properly binds Accessibility & Screen Recording permissions to `/Applications/Rivo.app`, paired with a live `Grant AX+Screen` / `Screen: Ready` header button in `RivoMainWindow`.


---

## 2026-12-31 — Deep Reference Research Integration (Freefall, OpenClaw & OpenUltron)

Analyzed all three locally downloaded reference repositories (`References/freefall-main`, `References/openclaw-main`, `References/OpenUltron-main`) in read-only mode (`docs/research/REFERENCES_ANALYSIS.md`) and integrated the highest-ROI security, native macOS, voice, and 4B LLM improvements directly into Rivo while excluding heavy multi-channel/cloud/Win32 bloat:

### Native macOS & Signing Upgrades (from Freefall, MIT)
- **Stable Local Code Signing (`scripts/local_signing_identity.sh`, `scripts/Rivo.entitlements`, `scripts/install_macos_app.sh`):** Provisioned a persistent self-signed `"Rivo Local Signing"` identity inside `~/Library/Keychains/rivo-signing.keychain-db` (keychain passphrase stored `0600` inside `~/.rivo-private/signing-keychain.pass`) so macOS TCC permissions (`Accessibility`, `Screen Recording`, `Microphone`, `Speech Recognition`) persist across `/Applications/Rivo.app` rebuilds.
- **Native Computer Helper (`app/computer/native/rivo_computer.swift`):** Fixed `NSSecureTextField` (`role` + `subrole == "AXSecureTextField"`) and Carbon `IsSecureEventInputEnabled()` password blocking; enabled `AXManualAccessibility` & `AXEnhancedUserInterface` with `0.25s` IPC timeout for Electron/Chromium apps (`Discord`, `Chrome`, `VS Code`, `Cursor`, `Notion`); added Carbon TIS (`UCKeyTranslate` + ASCII-capable fallback) layout-aware shortcut resolution for Arabic keyboards; switched to `CGEventSource(.privateState)` tagged with `userData = 0x5249564F`; added hybrid `kAXSelectedTextAttribute` typing and `multiline_safe` (`Shift+Return`).
- **Native Speech Helper (`app/voice/macos_speech.swift`):** Fixed AirPods/Bluetooth sample-rate mismatch crashes by using hardware `inputFormat(forBus: 0)` with safe fallback, clean `removeTap` on start error, and macOS 14+ hardware voice processing (`setVoiceProcessingEnabled(true)`).
- **Overlay Capture Pause (`app/ui/screen_overlay.py`, `app/tools/computer.py`, `app/ui/window.py`):** Temporarily hides `ScreenOverlayHUD` around `capture_screen` so Rivo's own banner text never pollutes Vision OCR.

### Security, 4B Loop Reliability & Playbooks (from OpenClaw, MIT & OpenUltron, Apache 2.0)
- **Indirect Prompt-Injection Defense (`app/security/untrusted.py`, `app/security/permissions.py`):** Added per-call 8-byte random-nonce `<<<EXTERNAL_UNTRUSTED_CONTENT>>>` fencing, ChatML/Llama special-token & BiDi/homoglyph stripping, web turn-taint escalation (downgrades sensitive write/input/launch actions to explicit approval for the rest of a web-tainted turn), and context-aware semantic UI risk gates (`Delete`/`Send`/`Post`/`Buy`/`Pay`/`Submit`/`Cmd+Q` + Arabic equivalents always prompt even in `autonomous` mode).
- **Value-Based Secret Redaction (`app/security/redactor.py`):** Masks runtime env/registered secret values (raw, URL-encoded, JSON-escaped) plus Bearer/API/PEM patterns before persisting SQLite audit logs or displaying Execution Monitor cards.
- **4B LLM Loop & Bounded Tool Execution (`app/agent/orchestrator.py`, `app/llm/ollama_client.py`, `app/tools/registry.py`):** Folded all system sections into ONE single leading `messages[0]` for Qwen 3.5 chat-template fidelity (sending mid-run replans as `user` `[RUNTIME PLAN UPDATE]`), scrubbed Qwen `/think` tokens, added period-2/3 ping-pong loop detection + two-stage repeat warning, rescued leaked plain-text JSON/`<tool_call>` payloads, and bounded `ToolRegistry.execute()` with a concurrency semaphore + daemon timeout guard (`ToolSpec.timeout_seconds`).
- **Progressive `SKILL.md` Playbooks (`app/skills/loader.py`, `skills/*/SKILL.md`):** Added compact `< 650`-char skill catalog + on-demand `read_skill(name)` tool (`58` total tools) with `~/.rivo-private/skills/` private override support.
- **Voice Echo Rejection & Zero-LLM Fast-Path (`app/voice/tts.py`, `app/voice/fast_path.py`):** Added sequence-aware 20 s software echo filtering (`remember_said`/`is_own_echo`), STT phonetic transcript normalization, and permission-aware instant execution (`~50 ms`, `0` tokens) for clock/date and single-app open commands.

---

## 2026-12-31 — Background Menu-Bar Mode & Always-On "Hey Rivo" Voice Wake

- **Native Wake-Word Mode (`app/voice/macos_speech.swift`):** Added `rivo-speech wake` (`WakeController`) — an energy-gated, 100% on-device Apple Speech listener with a 14-buffer PCM pre-roll ring (prevents clipping the first syllable of `"Hey Rivo"`), `contextualStrings` boosting for `"Rivo"`/`"ريفو"`, automatic 45 s recognition task rotation (avoids Apple's 60 s task cap), and live stdin `"pause"`/`"resume"` control that cleanly releases `AVAudioEngine` during dictation and TTS playback.
- **Wake Matcher & Background Preferences (`app/voice/wake.py`, `app/voice/background.py`):** Implemented bilingual English/Arabic wake phrase extraction (`"Hey Rivo"`, `"OK Rivo"`, `"Rivo"`, `"يا ريفو"`, `"ريفو"`, plus prefixed STT homophones while blocking casual false positives like `"river"`), one-shot trailing command splitting (`"Hey Rivo, open Calculator"`), `WakeWordDaemon` with software echo rejection, private preference persistence (`~/.rivo-private/voice_settings.json`), and an optional macOS `~/Library/LaunchAgents/com.khalid.rivo.plist` login toggle.
- **macOS Menu Bar Tray & `--background` Launch (`app/ui/window.py`, `app/main.py`, `app/ui/macos_launcher.swift`):** Added persistent `QSystemTrayIcon` status menu, close-to-background behavior (hides window + HUD to menu bar while keeping `"Hey Rivo"` active; explicit **Quit Rivo Completely** in tray menu), header **`Wake: "Hey Rivo"`** toggle, `--background` CLI/Mach-O launcher support, and instant wake → chime → HUD activation / one-shot command execution.

---

## 2026-12-31 — Local Personal Voice Engine, Private Vault Export Pipeline & `rivo-personal` Model

- **Strict Data Isolation & Hardened Privacy Guard (`.gitignore`, `scripts/privacy_guard.py`, `app/security/vault.py`, `pyrightconfig.json`):** Isolated personal conversation exports strictly outside the public Git repo inside `~/.rivo-private/training_data/` (`chmod 700/600`) and expanded both `.gitignore` and `privacy_guard.py` to block `*-data/`, `chatgpt_export/`, `conversations-*.json`, `export_manifest.json`, `user_settings.json`, `personal_voice_profile.json`, `Modelfile.*`, `*.jsonl`, and `*.dat`.
- **Personal Voice & Conversation Intelligence (`app/personal_voice/`):**
  - `sanitizer.py` & `importer.py`: Local idempotent ChatGPT export parser that walks active `current_node` branches, honors `is_do_not_remember`, attaches `message_feedback.json` scores, skips credential/token/card turns, and scrubs emails/phones/URL tokens before indexing into SQLite WAL + FTS5 (`~/.rivo-private/personal_voice.db`, `chmod 600`).
  - `language.py` & `analyzer.py`: Measures real language mix (`en`, `ar`, `mixed`, `arabizi`), context distribution (`programming`, `technical`, `design`, `business`, `academic`, `professional`, `casual`), message types (commands, questions, follow-ups, corrections), and generates a versioned `~/.rivo-private/personal_voice_profile.json`.
  - `trainer.py` & `scripts/train_personal_voice.py`: Exports curated, secret-scrubbed ChatML JSONL (`train.jsonl` / `valid.jsonl`) into `~/.rivo-private/training_data/sft/` (ready for `mlx_lm.lora` fine-tuning) and builds a personalized local Ollama model (`rivo-personal`, derived from `qwen3.5:4b` with `repeat_penalty=1.0`, `num_ctx=8192`).
  - `engine.py`, `app/agent/orchestrator.py`, `app/tools/router.py`, `app/ui/window.py`: Injects `< 550`-char context-matched style adaptation into `messages[0]`, learns continuously from live Rivo chats (toggleable), registers `search_past_conversations` and `get_personal_voice_profile` (`60` tools total), adds `rivo-personal` to the UI model selector, and adds the **Personal Voice** management tab.

---

## 2026-12-31 — Rivo Brand Identity, Vector Logo Suite & Smart Visual UI Redesign

- **Custom Brand Identity & Vector Mark (`assets/brand/`, `docs/BRAND_IDENTITY.md`, `scripts/build_app_icon.py`):** Designed the *Precision Kinetic Signal* monogram-pulse logo across master SVGs (`rivo-app-icon.svg`, `rivo-mark.svg`, `rivo-wordmark-dark.svg`, `rivo-wordmark-light.svg`), rasterized 512 px preview (`rivo-icon-512.png`), and compiled multi-resolution macOS `Rivo.icns` (`16 px–1024 px`) embedded directly into `/Applications/Rivo.app/Contents/Resources/Rivo.icns` (`CFBundleIconFile=Rivo`).
- **Centralized Design Token System (`app/ui/theme.py`):** Consolidated all surfaces (4-tier obsidian elevation), hairline borders, typography stacks, semantic signal states (`Signal Mint`, `Flow Cyan`, `Deep Focus`, `Signal Amber`, `Signal Rose`), `RIVO_STYLESHEET`, and HiDPI `QSvgRenderer` helpers (including Rivo's branded macOS menu-bar tray icon with live status dot).
- **Smart Desktop Command Center (`app/ui/window.py`, `app/ui/voice_hud.py`, `app/ui/screen_overlay.py`, `app/ui/markdown_render.py`):** Replaced cramped horizontal tabs with a modern 232 px obsidian sidebar navigation rail (`QStackedWidget` + live `Approvals (1)` badge + compact sidebar model/autonomy/permissions/wake card), added an empty-state Welcome Hero with 4 one-click smart workflow chips, a collapsible **Execution Inspector** toggle, unified pill composer dock, and unified brand styling across the Floating Voice HUD and Screen Overlay.
