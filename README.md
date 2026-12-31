<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/brand/rivo-wordmark-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/brand/rivo-wordmark-light.svg">
  <img alt="Rivo — Local macOS Computer-Use AI Agent" src="assets/brand/rivo-wordmark-dark.svg" width="420">
</picture>

**A 100% local, voice-controlled macOS computer-use AI agent.**  
Always-on **"Hey Rivo"** background wake · SkyDive-style screen handoff · Native Swift Accessibility & Vision OCR · Local Qwen 3.5 via Ollama.

[![macOS Apple Silicon](https://img.shields.io/badge/macOS-Apple%20Silicon-000000?logo=apple&logoColor=white)](https://github.com/Khalid2907/rivo)
[![Python 3.14+](https://img.shields.io/badge/Python-3.14%2B-3776AB?logo=python&logoColor=white)](https://github.com/Khalid2907/rivo)
[![Swift Native](https://img.shields.io/badge/Swift-AX%20%C2%B7%20Vision%20%C2%B7%20Speech-F05138?logo=swift&logoColor=white)](https://github.com/Khalid2907/rivo)
[![Ollama Qwen 3.5](https://img.shields.io/badge/Ollama-Qwen%203.5%20(2B%2F4B%2F9B)-111827)](https://ollama.com)
[![Tests](https://img.shields.io/badge/Tests-84%20passing-10B981)](tests/)
[![Pyright](https://img.shields.io/badge/Pyright-0%20errors-3B82F6)](pyrightconfig.json)
[![Local Only](https://img.shields.io/badge/Privacy-100%25%20Local-6366F1)](#security--privacy-by-design)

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
| **4B-Optimized Agent Engine** | Dynamic intent-based `ToolRouter` (`58 → 4–12` tools per turn + `discover_tools`), single-system-message folding for Qwen 3.5, XML-safe inference profiles (`repeat_penalty=1.0`), progressive `SKILL.md` playbooks (`read_skill`), period-2/3 ping-pong & spam loop guards, plain-text tool-call repair, and a `~50–200 ms` zero-LLM fast-path. |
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
    Orch --> Router["ToolRouter (58 → 4–12 tools)<br/>+ discover_tools + SKILL.md Playbooks"]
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
| **Prompt Token Reduction** | **`-79.9%`** (`6,521 → 1,311` avg tok/turn) | Dynamic `ToolRouter` vs. sending all tool schemas |
| **Single-Turn Inference Latency** | **`4.31×` faster** (`6,760 ms → 1,570 ms`) | On `qwen3.5:4b` with `repeat_penalty=1.0` |
| **Zero-LLM Fast-Path Latency** | **`~50–200 ms`** (`0` tokens) | Time/date, permission readiness check, single-app focus |
| **Offline Unit Test Suite** | **`84 / 84` passing** (`~1.8 s`) | Core, browser, desktop, voice, wake, handoff, personal voice, memory, security |
| **Evaluation Scorecard** | **`7 / 7` (`100%`)** | `100%` completion, `100%` tool selection, **`0` unauthorized actions** |
| **Static Type Checking** | **`0 errors, 0 warnings`** | Verified with `npx pyright` |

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

## Registered Tools (60)

<details>
<summary><strong>Click to expand all 60 tools across 10 categories</strong></summary>

| Category | Tools | Default Autonomy Policy |
| --- | --- | --- |
| **System, Discovery & Skills (7)** | `get_system_info`, `check_computer_permissions`, `list_applications`, `get_active_window`, `list_windows`, `discover_tools`, `read_skill` | Safe (`screen_observation`) |
| **Perception, Guidance & Handoff (8)** | `capture_screen`, `ocr_screenshot`, `analyze_screen`, `ground_ui_target`, `annotate_screen`, `request_human_handoff`, `inspect_accessibility_tree`, `find_ui_element` | Safe (`screen_observation` / `accessibility`; respects macOS TCC) |
| **Desktop Control (9)** | `focus_window`, `open_application`, `open_browser_tab`, `open_url`, `get_active_app`, `list_running_apps`, `take_screenshot`, `send_notification`, `set_clipboard` | Safe (`app_launch` / `screen_observation`; fixed argv, no shell) |
| **Direct Input & Screen Clicking (7)** | `click_on_screen`, `click_element`, `click_coordinates`, `type_text`, `press_key`, `press_shortcut`, `scroll` | Ask in `balanced`/`assisted`; auto in `autonomous` (high-impact targets always ask) |
| **Isolated Web Research (7)** | `browser_navigate`, `browser_search`, `browser_click`, `browser_read_page`, `browser_screenshot`, `fetch_webpage`, `extract_links` | Safe (`browser_interaction`; ephemeral Chrome CDP/Playwright, SSRF-guarded, nonce-fenced) |
| **Browser Form Input (1)** | `browser_fill` | Approval required (`input_control`; submit always asks) |
| **Workspace Filesystem & Index (8)** | `list_directory`, `read_file`, `search_files`, `create_directory`, `create_file`, `copy_file`, `filesystem_index_scan`, `filesystem_search_index` | Safe (`filesystem_read` / `filesystem_write`; sandboxed to `workspace/`, sensitive dirs excluded) |
| **Filesystem Move / Delete (2)** | `move_file`, `delete_file` | Approval required (`filesystem_delete` always asks by default) |
| **macOS Network (3)** | `ping_host`, `get_network_info`, `scan_wifi_networks` | Safe (fixed argv, no arbitrary shell) |
| **Memory, Personal Voice & Local RAG (8)** | `save_memory`, `recall_memory`, `list_memories`, `save_structured_memory`, `search_past_conversations`, `get_personal_voice_profile`, `index_workspace_documents`, `search_knowledge_base` | Safe (local SQLite WAL + FTS5 + bilingual retriever in `~/.rivo-private/`) |

</details>

---

## Running Tests & Quality Checks

```bash
# Static type check (0 errors)
npx --yes pyright

# Offline unit test suite (84 tests)
.venv/bin/python -m unittest discover -s tests -p "test_*.py" -v

# Agent evaluation scorecard (7 benchmark scenarios)
.venv/bin/python -m tests.eval_suite
```

---

## Project Structure

```text
rivo/
├── app/
│   ├── agent/         # Orchestrator, Planner, ConversationBuffer, MemoryManager
│   ├── computer/      # Native Swift helper (rivo_computer.swift), Perception, CDP, Handoff, Controllers
│   ├── llm/           # OllamaClient, Qwen-safe InferenceProfiles, Prompts, Pydantic schemas
│   ├── memory/        # Structured PersonalMemoryStore & bilingual MemoryRetriever
│   ├── personal_voice/# Local Personal Voice Engine, ChatGPT export importer, SFT/LoRA exporter & Modelfile builder
│   ├── rag/           # Local embeddings, chunking & SQLite KnowledgeBase
│   ├── security/      # PermissionChecker, untrusted nonce fencing, SecretRedactor, PrivateVault
│   ├── skills/        # Progressive-disclosure SKILL.md loader + read_skill tool
│   ├── storage/       # SQLite TaskStore with token & latency telemetry
│   ├── tools/         # ToolRegistry (bounded timeouts), ToolRouter & 58 tool registrations
│   ├── ui/            # PySide6 Obsidian Control Center, RivoTokens theme, FloatingVoiceHUD, ScreenOverlayHUD
│   ├── voice/         # Native Swift rivo-speech (STT + wake), WakeWordDaemon, TTS, Fast-Path
│   └── main.py        # Unified CLI, --ui, --hud & --background entry point
├── assets/brand/      # Master vector SVGs (mark, app tile, light/dark wordmarks) & compiled Rivo.icns
├── skills/            # Bundled progressive SKILL.md playbooks
├── scripts/           # App builder, persistent local code signing, Git privacy hooks, personal voice trainer
├── tests/             # 84 offline unit tests + 7-case evaluation scorecard
└── docs/              # Engineering log, computer-use audit & reference research reports
```

---

## Engineering & Research Documentation

- **[Brand Identity & Visual System](docs/BRAND_IDENTITY.md)** — geometric monogram mark, 4-tier obsidian design tokens, semantic states & icon specs
- **[Engineering Log](docs/ENGINEERING_LOG.md)** — chronological architecture decisions, empirical bug fixes, and release history
- **[Reference Projects Analysis](docs/research/REFERENCES_ANALYSIS.md)** — source-code comparative analysis (Freefall, OpenClaw, OpenUltron) and integration matrix
- **[SkyDive Handoff Architecture](docs/computer_use/SKYDIVE_HANDOFF_ARCHITECTURE.md)** — local voice & screen handoff design
- **[Computer-Use Architecture](docs/computer_use/COMPUTER_USE_ARCHITECTURE.md)** & **[Permission & Security Audit](docs/computer_use/PERMISSION_AND_SECURITY_AUDIT.md)**
- **[First Contact Execution Report](docs/computer_use/FIRST_CONTACT_EXECUTION_REPORT.md)** — real Apple M5 host reconnaissance and Qwen 3.5 (2B/4B/9B) vision benchmarks
