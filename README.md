<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/brand/rivo-wordmark-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/brand/rivo-wordmark-light.svg">
  <img alt="Rivo — Local macOS Computer-Use AI Agent" src="assets/brand/rivo-wordmark-dark.svg" width="420">
</picture>

**A local-first, model-flexible, voice-controlled macOS autonomous computer-use AI agent.**  
Closed-loop Computer Use Engine · Durable TaskGraph & Idempotent Resume · Verified Gmail & Calendar OAuth · Bilingual Voice Coordinator · Local Qwen 3.5 via Ollama.

[![macOS Apple Silicon](https://img.shields.io/badge/macOS-Apple%20Silicon-000000?logo=apple&logoColor=white)](https://github.com/Khalid2907/rivo)
[![Python 3.14+](https://img.shields.io/badge/Python-3.14%2B-3776AB?logo=python&logoColor=white)](https://github.com/Khalid2907/rivo)
[![Swift Native](https://img.shields.io/badge/Swift-AX%20%C2%B7%20Vision%20%C2%B7%20Speech-F05138?logo=swift&logoColor=white)](https://github.com/Khalid2907/rivo)
[![Ollama Qwen 3.5](https://img.shields.io/badge/Ollama-Qwen%203.5%20(2B%2F4B%2F9B)-111827)](https://ollama.com)
[![Tests](https://img.shields.io/badge/Tests-223%20passing-10B981)](tests/)
[![Tools](https://img.shields.io/badge/Tools-92%20routed-3B82F6)](docs/architecture/RIVO_MASTER_ARCHITECTURE.md)
[![Local First](https://img.shields.io/badge/Privacy-Local%20First-6366F1)](#security--privacy-by-design)

</div>

---

## Why Rivo?

Most local AI projects stop at text chat. **Rivo** is engineered to operate a real Mac desktop directly — listening quietly in the macOS menu bar until you call **"Hey Rivo"**, understanding what is on your screen through native Apple **Accessibility** and **Vision OCR**, clicking buttons and controlling real desktop apps, pausing instantly when you move your mouse or say **"pause"**, and enforcing strict deterministic security boundaries outside the LLM.

Zero cloud API keys. Zero subscription fees. Designed from the ground up to run fast inside **16 GB unified memory** on Apple Silicon.

---

## Highlights

| Pillar | What Rivo Does |
| --- | --- |
| **Background Menu-Bar Mode & Always-On Voice Wake** | Closes silently to the macOS menu bar while an energy-gated on-device Apple Speech daemon (`rivo-speech wake`) listens for **"Hey Rivo"** / **"Rivo"** / **"يا ريفو"** with 14-buffer pre-roll audio, 45 s auto-rotation, echo rejection, and an optional macOS LaunchAgent login toggle. |
| **SkyDive-Style Voice & Screen Handoff** | Seamless Human ↔ Agent screen control with a click-through full-screen glowing control border (auto-paused during screenshots), animated target rings (`click_on_screen` / `annotate_screen`), automatic physical mouse takeover detection, **Take Over** / **Hand Back** HUD buttons, and live mid-action voice steering. |
| **Native macOS Swift Control (`rivo-computer`)** | Zero-dependency compiled Swift helper covering Accessibility tree inspection (`AXManualAccessibility` for Electron/Chromium apps like Chrome, Discord, VS Code, Notion), Retina-scaled Apple Vision OCR, Carbon TIS layout-aware shortcuts (works while typing in Arabic), private-state `CGEvent` injection, and `multiline_safe` (`Shift+Return`) chat typing. |
| **4B-Optimized Durable Agent Engine** | Dynamic intent-based `ToolRouter` (`92 → ≤14` tools per turn, `-83.3%` schema bytes + cached schemas + `discover_tools`), validated `TaskGraph` DAG with honest completion gate, `ActionReceipt` verification, `SideEffectLedger` idempotent resume, `ModelProvider` abstraction, budgets (steps/deadline/tokens/retries), and a `~50–200 ms` zero-LLM fast-path. |
| **Verified Gmail & Calendar Integrations** | Official OAuth 2.0 PKCE loopback connector (`app/integrations/`, zero Google SDK), 0600 vault token store, minimum scopes (`gmail.readonly` + `gmail.compose`, opt-in `calendar.events`), RFC 2047 UTF-8/Arabic MIME decoding, digest-bound approval previews with inline/voice draft revision, and post-send `SENT` verification. |
| **Structured Memory, Personal Voice & Local RAG** | SQLite WAL task audit logs, query-scoped bilingual English/Arabic structured memory retrieval, local **Personal Voice Engine** (`app/personal_voice/` — ChatGPT export ingestion, FTS5 style retrieval, ChatML SFT/LoRA JSONL export, and personalized `rivo-personal` Ollama model builder), and local document RAG search. |
| **Defense-in-Depth Security & Privacy** | Out-of-repo `~/.rivo-private/` vault (`chmod 700/600`), automated Git `pre-commit` & `pre-push` privacy hooks, per-call random-nonce prompt-injection fencing, web turn-taint escalation, semantic UI risk gates (`Delete`/`Send`/`Buy`/`Pay`/`Cmd+Q`), value-based secret redaction, and persistent local code signing so macOS TCC permissions survive rebuilds. |

---

## Example Workflows

```text
# Wake from background in one breath (English or Arabic)
"Hey Rivo, open Calculator"
"Hey Rivo, check now"
"يا ريفو افتح سفاري"

# Bare wake -> Floating Voice HUD pops up and listens
"Hey Rivo"  ->  "Open Safari and open a new tab"

# Real desktop screen control & live handoff
"Open Calculator and click 7"
"Highlight the Settings button on screen"
  ↳ Move your mouse, press Esc, or say "pause" / "استنى" to take over instantly
  ↳ Say "continue" / "كمل" or click "Hand Back" to resume

# Workspace organization & local RAG
"Organize my workspace files by extension into folders and verify the result"
"Index workspace documents and summarize the architecture notes"
```

---

## Architecture

```mermaid
flowchart TD
    User["Voice ('Hey Rivo' / Push-to-Talk) · Desktop Control Center · Floating HUD · CLI"] --> Wake["rivo-speech (Swift)<br/>Energy-Gated Wake + On-Device STT + AEC"]
    User --> FastPath["Zero-LLM Fast-Path<br/>Clock · Readiness · Single-App Focus (~50–200 ms)"]
    Wake --> FastPath
    FastPath -- "Complex / Multi-Step" --> Orch["Orchestrator<br/>Single-System Folding · ConversationBuffer · Replanner"]
    Orch --> Router["ToolRouter (92 → ≤14 tools)<br/>+ discover_tools + SKILL.md Playbooks"]
    Orch --> LLM["OllamaClient (Local Qwen 3.5)<br/>XML-Safe Profiles · /think Scrub · JSON Repair"]
    Orch --> Guards["Safety & Reliability Layer<br/>PermissionChecker · Turn Taint · Nonce Fencing<br/>Semantic UI Gates · SecretRedactor · Loop/Timeout Guards"]
    Guards --> Native["rivo-computer (Swift)<br/>AX Tree · Vision OCR · Carbon TIS · CGEvent"]
    Guards --> Browser["BrowserController<br/>Isolated Chrome CDP / Playwright (SSRF-Guarded)"]
    Guards --> FS["Sandboxed Workspace FS<br/>+ Excluded-Paths Index"]
    Guards --> Mem["Structured Memory & Local RAG<br/>SQLite WAL · Bilingual Hybrid Retriever"]
    Mem -. "Owner-Only (chmod 700/600)<br/>Outside Git Repo" .-> Vault["~/.rivo-private/<br/>rivo.db · personal_memory · skills · voice_settings"]
```

---

## Measured Benchmarks & Verification

All measurements recorded locally on **Apple MacBook Air M5 (16 GB unified RAM, macOS)** using `qwen3.5:4b` via Ollama:

| Metric | Measured Result | Notes |
| --- | --- | --- |
| **Schema Payload Reduction** | **`-83.3%`** (`44,265 → 7,373` avg bytes; `92 → 14` tools) | Cached dynamic `ToolRouter` (`0.021 ms` median routing) |
| **Single-Turn Inference Latency** | **`4.31×` faster** (`6,760 ms → 1,570 ms`) | On `qwen3.5:4b` with `repeat_penalty=1.0` |
| **Zero-LLM Fast-Path Latency** | **`~50–200 ms`** (`0` tokens) | Time/date, permission readiness check, single-app focus |
| **Offline Automated Test Suite** | **`223 / 223` passing** (`~14.5 s`) | Core, computer-use engine, Gmail/Calendar OAuth, durable task graph, voice coordinator, memory, UI, final acceptance |
| **Offline Peak RSS (Runtime + Bench)** | **`66.83 MB`** (`29.84 ms` warm startup) | Reproducible via `scripts/eval/benchmark_transformation.py` |

---

## Quick Start

### Prerequisites
- **macOS (Apple Silicon recommended)** with Xcode Command Line Tools (`swiftc`)
- **Python 3.12+** (tested on `3.14`)
- **[Ollama](https://ollama.com)** running locally with `qwen3.5:4b` (plus optional `qwen3.5:2b` for faster replies or `qwen3.5:9b` for heavier reasoning):
  ```bash
  ollama pull qwen3.5:4b
  ```

### Installation
```bash
git clone https://github.com/Khalid2907/rivo.git
cd rivo

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env

# Install portable local Git privacy hooks (pre-commit & pre-push)
./scripts/install_git_hooks.sh
```

### Build & Install Native `/Applications/Rivo.app` (Recommended)
Compiles the native Swift Mach-O launcher, `rivo-speech` (STT + wake), and `rivo-computer` (AX + Vision OCR + CGEvent), and signs the bundle with a persistent local **`Rivo Local Signing`** certificate so macOS permissions persist across rebuilds:
```bash
./scripts/install_macos_app.sh
open /Applications/Rivo.app
```

### Launch Modes
```bash
# Desktop Control Center + Floating Voice HUD + macOS Menu Bar
python -m app.main --ui

# Floating Voice HUD pill only
python -m app.main --hud

# Silent background mode in macOS menu bar with always-on "Hey Rivo" wake
python -m app.main --background
# (or /Applications/Rivo.app/Contents/MacOS/Rivo --background)

# Interactive terminal CLI (supports 'voice', 'memory', 'history', 'index', 'clear')
python -m app.main
```

### Controls & Shortcuts
| Trigger | Action |
| --- | --- |
| **`"Hey Rivo"` / `"Rivo"` / `"يا ريفو"`** | Wake Rivo from the menu bar (or pass a one-shot command like `"Hey Rivo, open Calculator"`) |
| **`Ctrl + Space`** | Start / stop listening, or redirect Rivo live mid-action |
| **`Esc`** | Instant barge-in — silence speech, cancel listening, or take back screen control |
| **Red Window Close (`X`)** | Minimize silently to macOS menu bar (keeps `"Hey Rivo"` active) |
| **`Cmd + Q` / Tray → Quit** | Stop background wake listener and quit Rivo completely |

---

## Security & Privacy by Design

1. **Out-of-Repo Private Vault (`~/.rivo-private/`):** Personal memories, SQLite audit DB (`rivo.db`), private skills, voice preferences, signing keychain passphrase, and future training datasets live strictly outside the Git repository with enforced `0700` directory / `0600` file permissions (`app/security/vault.py`).
2. **Automated Git Privacy Gate (`scripts/privacy_guard.py`):** Installed `pre-commit` and `pre-push` hooks block private paths, databases, audio files, `.env` files, API/PEM keys, and user-defined local blocklist terms from ever entering public Git history.
3. **Indirect Prompt-Injection Defense (`app/security/untrusted.py`):** Strips Qwen ChatML/Llama template control tokens (`<|im_start|>`, `<|im_end|>`, `[TOOL_CALLS]`), BiDi invisibles, and homoglyph spoofers; wraps external web and screen tool outputs in per-call 8-byte random-nonce fences; and flips `turn_tainted = True` after remote web reads so sensitive writes/inputs automatically escalate from `allow` → `ask`.
4. **Context-Aware Semantic UI Risk Gates (`app/security/permissions.py`):** Even in **`Autonomous`** mode, clicking high-impact targets (`Delete`, `Send`, `Post`, `Buy`, `Pay`, `Submit`, `Sign Out`, `امسح`, `ابعت`, `ادفع`) or pressing destructive shortcuts (`Cmd+Q`, `Cmd+Shift+Delete`) always requires explicit user confirmation.
5. **Hardened Native Password Guard (`rivo_computer.swift`):** Checks `role == "AXSecureTextField"`, `subrole == "AXSecureTextField"`, and Carbon `IsSecureEventInputEnabled()`, refusing to inspect values or inject keystrokes into password fields.
6. **Value-Based Secret Redaction (`app/security/redactor.py`):** Masks known env/registered secret values (raw, URL-encoded, JSON-escaped) plus Bearer/API/PEM tokens before persisting to SQLite or rendering in the Execution Monitor.

---

## macOS Permissions (`System Settings → Privacy & Security`)

Click **Grant AX+Screen** in Rivo's header (or open System Settings manually) and enable **`Rivo.app`** in:
- **Microphone** & **Speech Recognition** — required for voice control and `"Hey Rivo"` wake.
- **Accessibility** — required for inspecting UI trees, clicking elements, typing, and shortcuts.
- **Screen & System Audio Recording** — required for workspace screenshots, window titles, and Retina Vision OCR.
- **Automation (System Events)** — for active app focus and browser tab shortcuts.
- **Location Services** *(optional)* — allows macOS to unmask `<redacted>` Wi-Fi SSIDs.

---

## Registered Tools (92)

<details>
<summary><strong>Click to expand tool categories (92 registered tools; ≤14 dynamically routed per turn)</strong></summary>

| Category | Tools | Default Autonomy Policy |
| --- | --- | --- |
| **System, Discovery & Skills (8)** | `get_system_info`, `check_computer_permissions`, `list_applications`, `get_active_window`, `list_windows`, `get_app_profile`, `discover_tools`, `read_skill` | Safe (`screen_observation`) |
| **Perception, Guidance & Handoff (9)** | `capture_screen`, `ocr_screenshot`, `analyze_screen`, `ground_ui_target`, `annotate_screen`, `request_human_handoff`, `inspect_accessibility_tree`, `find_ui_element`, `set_navigation_mode` | Safe (`screen_observation` / `accessibility`; respects macOS TCC) |
| **Desktop Control (9)** | `focus_window`, `open_application`, `open_browser_tab`, `open_url`, `get_active_app`, `list_running_apps`, `take_screenshot`, `send_notification`, `set_clipboard` | Safe (`app_launch` / `screen_observation`; fixed argv, no shell) |
| **Direct Input & Screen Clicking (8)** | `click_on_screen`, `click_element`, `click_coordinates`, `type_text`, `press_key`, `press_shortcut`, `scroll`, `execute_command_line` | Closed-loop `ComputerUseEngine`; ask in `balanced`/`assisted`; semantic risks always ask |
| **Browser Intelligence v2 (13)** | `browser_navigate`, `browser_search`, `browser_click`, `browser_fill`, `browser_scroll`, `browser_tabs`, `browser_read_page`, `browser_screenshot`, `browser_wait_for`, `browser_semantic_snapshot`, `browser_auth_check`, `browser_upload_file`, `browser_download_file`, plus `fetch_webpage`, `extract_links` | Ephemeral Playwright/Chrome CDP, SSRF-guarded, nonce-fenced; submits & uploads always ask |
| **Gmail & Google Calendar (13)** | `gmail_status`, `gmail_connect`, `gmail_disconnect`, `gmail_search_threads`, `gmail_read_thread`, `gmail_list_drafts`, `gmail_create_draft`, `gmail_create_reply_draft`, `gmail_update_draft`, `gmail_send_draft`, `calendar_status`, `calendar_list_events`, `calendar_create_event` | Official OAuth PKCE REST API; `gmail_send_draft`, `gmail_disconnect` & `calendar_create_event` always require explicit approval with full preview + post-action verification |
| **Workspace Filesystem, Organization & Index (15)** | `inspect_directory`, `list_directory`, `read_file`, `search_files`, `find_duplicate_files`, `create_directory`, `create_file`, `copy_file`, `move_file`, `rename_file`, `delete_file`, `plan_directory_organization`, `execute_directory_organization`, `rollback_organization`, `filesystem_index_scan`, `filesystem_search_index` | Scoped `FileScope` + SHA-256 transactions + rollback; deletions always ask |
| **macOS Network (3)** | `ping_host`, `get_network_info`, `scan_wifi_networks` | Safe (fixed argv, no arbitrary shell) |
| **Memory, Personal Voice & Local RAG (10)** | `save_memory`, `recall_memory`, `list_memories`, `save_structured_memory`, `audit_personal_memories`, `get_factual_profile`, `search_past_conversations`, `get_personal_voice_profile`, `index_workspace_documents`, `search_knowledge_base` | Safe (local SQLite + Schema v2 provenance + verified-outcome hook in `~/.rivo-private/`) |

</details>

---

## Running Tests & Quality Checks

```bash
# Full automated test suite (223 tests, including end-to-end acceptance)
QT_QPA_PLATFORM=offscreen .venv/bin/pytest tests/ -q

# Reproducible deterministic transformation benchmark
.venv/bin/python scripts/eval/benchmark_transformation.py --out docs/benchmarks/transformation_benchmark.json

# Bytecode compile check
.venv/bin/python -m compileall -q app tests scripts
```

---

## Project Structure

```text
rivo/
├── app/
│   ├── agent/         # Orchestrator, TaskGraph runtime, ActionReceipt, TraceRecorder, Planner, MemoryManager
│   ├── computer/      # ComputerUseEngine, CompatibilityRegistry, NativeBridge, Perception, CDP, Handoff
│   ├── fs/            # Scoped FileScope, Classifier, Organizer, SHA-256 Transactions & Rollback
│   ├── integrations/  # Google OAuth 2.0 PKCE loopback, 0600 CredentialStore, Gmail REST v1, Calendar REST v3
│   ├── llm/           # ModelProvider/OllamaProvider, RAM-aware ModelRouter, Profiles, Schemas
│   ├── memory/        # Schema v2 PersonalMemoryStore, MemoryRetriever & VerifiedOutcomeMemoryHook
│   ├── personal_voice/# Local Personal Voice Engine, ChatGPT export importer, SFT/LoRA exporter & Modelfile builder
│   ├── rag/           # Local embeddings, chunking & SQLite KnowledgeBase
│   ├── security/      # PermissionChecker, Capabilities & Previews, Untrusted Nonce Fencing, Redactor, PrivateVault
│   ├── skills/        # Progressive-disclosure SKILL.md loader + read_skill tool
│   ├── storage/       # SQLite TaskStore (tasks, task_steps, tool_events, side_effect_ledger, task_traces, conversations)
│   ├── tools/         # ToolRegistry (cached schemas + timeouts), ToolRouter & 92 tool registrations
│   ├── ui/            # PySide6 Desktop Shell, Theme, Components, HUD/Overlay, Workers & views/
│   ├── voice/         # VoiceSessionCoordinator, VoicePersonality, 11-state FSM, WakeWordDaemon, Longform, TTS
│   ├── runtime.py     # Composition root (build_runtime / close_runtime)
│   └── main.py        # Unified CLI, --ui, --hud & --background entry point
├── native/macos/      # Native Swift bridges (rivo_computer, macos_speech, macos_launcher) & Rivo.entitlements
├── assets/brand/      # Master vector SVGs (mark, app tile, light/dark wordmarks) & compiled Rivo.icns
├── skills/            # Bundled progressive SKILL.md playbooks
├── scripts/           # App installer, Git privacy guard/hooks, eval/, macos/ & maintenance/ utilities
├── tests/             # Automated unit, UI, integration & end-to-end acceptance tests
├── docs/              # Organized into architecture/, audits/, benchmarks/ & archive/
├── pyproject.toml     # Project metadata, Pytest & Ruff configuration
├── pyrightconfig.json # Pyright & Pyrefly type-checking configuration
└── requirements.txt   # Pinned Python dependencies
```

---

## Engineering & Transformation Documentation

See [docs/README.md](docs/README.md) for the full documentation index:

- **[Master Architecture](docs/architecture/RIVO_MASTER_ARCHITECTURE.md)** & **[Implementation Log](docs/audits/RIVO_IMPLEMENTATION_LOG.md)**
- **[Computer Use Engine](docs/architecture/RIVO_COMPUTER_USE_ENGINE.md)** & **[Browser Automation](docs/architecture/RIVO_BROWSER_AUTOMATION.md)**
- **[Agent Orchestration](docs/architecture/RIVO_AGENT_ORCHESTRATION.md)** & **[Model Routing](docs/architecture/RIVO_MODEL_ROUTING.md)**
- **[Email & Calendar Integration](docs/architecture/RIVO_EMAIL_INTEGRATION.md)** & **[Voice Architecture](docs/architecture/RIVO_VOICE_ARCHITECTURE.md)**
- **[Memory Integration](docs/architecture/RIVO_MEMORY_INTEGRATION.md)** & **[Product Design System](docs/architecture/RIVO_PRODUCT_DESIGN_SYSTEM.md)**
- **[Security & Permissions](docs/architecture/RIVO_SECURITY_AND_PERMISSIONS.md)** & **[Known Limitations](docs/audits/RIVO_KNOWN_LIMITATIONS.md)**
- **[Performance Report](docs/benchmarks/RIVO_PERFORMANCE_REPORT.md)** & **[Benchmark Report](docs/benchmarks/RIVO_BENCHMARK_REPORT.md)**
- **[System Audit](docs/audits/RIVO_SYSTEM_AUDIT.md)**, **[Reference Research](docs/audits/RIVO_REFERENCE_RESEARCH.md)**, **[Architecture Assessment](docs/audits/RIVO_ARCHITECTURE_ASSESSMENT.md)**, **[Technology Decisions](docs/audits/RIVO_TECHNOLOGY_DECISIONS.md)** & **[Roadmap](docs/audits/RIVO_TRANSFORMATION_ROADMAP.md)**
