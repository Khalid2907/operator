# Rivo v2.0

A locally running **voice-controlled AI desktop agent** built with Python, Ollama (`qwen3.5`), Apple on-device Speech, SQLite, and PySide6. Rivo listens to live voice commands or text prompts, plans multi-step tasks, invokes permission-checked tools, indexes local documents with RAG, speaks concise answers aloud with instant barge-in, and verifies outcomes before reporting success.

## What's New in v2.0 (Voice Control & Floating HUD)
- **Native macOS On-Device Speech Recognition (`app/voice/macos_speech.swift`):** Compiled Apple Silicon Swift helper (`rivo-speech`) using `AVAudioEngine` + `SFSpeechRecognizer` (`requiresOnDeviceRecognition`) streaming live microphone RMS levels, word-by-word partial transcripts, and auto-silence finalization — zero cloud API keys, zero multi-GB downloads.
- **Floating Voice HUD (`app/ui/voice_hud.py`):** Draggable always-on-top translucent dark pill with animated state orb, 7-bar mic-reactive waveform, live streaming transcript, inline Approve/Deny buttons, and instant `Esc` / Talk barge-in.
- **Sentence-Queued Local TTS (`app/voice/tts.py`):** Markdown-aware speech cleaner (condenses tables and code blocks naturally) + queued macOS `say` engine with instant interruption.
- **Spoken Approval Commands (`app/voice/commands.py`):** Approve or deny sensitive actions via voice (`"approve"` / `"deny"` / `"موافق"` / `"لا"`) or click directly on the floating HUD.
- **Formatted Markdown UI (`app/ui/markdown_render.py`):** Renders real HTML tables, lists, code blocks, and structured Execution Monitor cards.
- **Structured Personal Memory & Isolated Private Vault (`app/memory/`, `app/security/vault.py`):** Personal memory, SQLite DB, and future training/voice datasets live strictly **outside the Git repository** in `~/.rivo-private/` (`chmod 700` dirs / `chmod 600` files), protected by hardened `.gitignore` rules and automated Git `pre-commit` & `pre-push` privacy hooks (`scripts/privacy_guard.py` + `./scripts/install_git_hooks.sh`) that block private paths, credentials, audio/DB files, and local-only blocklist terms from ever entering public GitHub.
- **4B Model & Agent Intelligence Engine (`app/tools/router.py`, `app/llm/profiles.py`, `app/agent/context.py`):** Dynamic intent-based tool routing (prunes `56` tools down to `~4–12` relevant tools per turn with on-demand `discover_tools` expansion — cutting `qwen3.5:4b` prompt tokens by **`79.9%`** and cutting single-turn latency **`4.31×`** on Apple M5), Qwen 3.5 XML-safe deterministic inference profiles (`repeat_penalty=1.0`), multi-turn sliding-window conversation history, tool output compaction, alias auto-repair, hybrid 3-tier UI grounding (`ground_ui_target`), dynamic failure replanning, and SQLite token/speed telemetry.
- **SkyDive-Style Voice & Computer Handoff (`app/computer/handoff.py`, `app/ui/screen_overlay.py`, `app/ui/voice_hud.py`):** Seamless Human ↔ Agent screen control with click-through full-screen glowing control border (auto-paused during `capture_screen` so overlay text never pollutes Vision OCR), animated target rings & `annotate_screen` visual callouts, one-call `click_on_screen` (AX → Retina OCR → click), automatic physical mouse takeover detection, `Take Over` / `Hand Back` pill buttons, live mid-action voice redirection (`Ctrl+Space` while Rivo is acting), bilingual spoken handoff commands (`pause`/`continue`/`استنى`/`كمل`), and live frontmost-window context injection.
- **Background Menu-Bar Mode & Always-On Voice Wake (`app/voice/wake.py`, `app/voice/background.py`, `app/voice/macos_speech.swift`):** Closing the window minimizes Rivo into the macOS menu bar while an energy-gated on-device Apple Speech wake listener (`rivo-speech wake`) silently listens for **"Hey Rivo"** / **"Rivo"** / **"يا ريفو"** (with pre-roll buffering, 45 s auto-rotation, and zero mic contention). Calling **"Hey Rivo"** pops the Floating Voice HUD into live listening; one-shot commands like **"Hey Rivo, open Calculator"** execute immediately. Supports `--background` launch and an optional macOS LaunchAgent login toggle in *Settings & Voice*.
- **Reference-Engineered Security, Native macOS & 4B Reliability Upgrades (`docs/research/REFERENCES_ANALYSIS.md`):**
  - **Stable Local Code Signing (`scripts/local_signing_identity.sh`, `scripts/Rivo.entitlements`):** Persistent local signing identity so macOS TCC permissions (`Accessibility`, `Screen Recording`, `Microphone`, `Speech Recognition`) survive `/Applications/Rivo.app` rebuilds.
  - **Hardened Native Swift Control & Audio (`rivo_computer.swift`, `macos_speech.swift`):** `AXManualAccessibility` for Electron/Chromium apps (`Discord`, `Chrome`, `VS Code`, `Notion`), complete `NSSecureTextField` (`role` + `subrole`) & `IsSecureEventInputEnabled()` password blocking, Carbon TIS Arabic/non-Latin keyboard layout shortcut resolution, isolated `CGEventSource(.privateState)` events, hybrid AX-first + `multiline_safe` (`Shift+Return`) typing, and AirPods-safe `inputFormat` + hardware voice processing (AEC).
  - **Prompt-Injection & Secret Defense (`app/security/untrusted.py`, `app/security/redactor.py`, `app/security/permissions.py`):** Per-call random-nonce external content fencing, ChatML/Llama special-token & homoglyph stripping, web turn-taint permission escalation, context-aware semantic UI risk gates (`Delete`/`Send`/`Buy`/`Pay`/`Cmd+Q` always prompt even in `autonomous` mode), and value-based + regex runtime secret redaction before SQLite/UI logging.
  - **4B Agent Loop, Progressive `SKILL.md` Playbooks, Echo Rejection & Fast-Path (`app/skills/`, `app/voice/fast_path.py`):** Single-system-message folding for Qwen 3.5, Qwen `/think` scrubbing, period-2/3 ping-pong loop detector, plain-text tool-call repair promoter, bounded daemon tool timeouts, on-demand `read_skill(name)` playbooks, software TTS echo rejection, and permission-aware zero-LLM instant commands (`~50 ms`, `0` tokens).

## Quick Start
```bash
source .venv/bin/activate
cp .env.example .env

# Launch Desktop Control Center + Floating Voice HUD
python -m app.main --ui

# Launch directly into the Floating Voice HUD pill
python -m app.main --hud

# Launch silently in the macOS menu bar with always-on "Hey Rivo" voice wake
python -m app.main --background

# Or run the interactive CLI (supports 'voice', 'history', 'index')
python -m app.main

# Install local Git pre-commit & pre-push privacy guard hooks
./scripts/install_git_hooks.sh

# Install /Applications/Rivo.app (with native macOS speech helper & permissions)
./scripts/install_macos_app.sh
open /Applications/Rivo.app
```

### Keyboard Shortcuts (Desktop UI & HUD)
- **`Ctrl + Space`** — Start / stop listening (and interrupt speech)
- **`Esc`** — Instant barge-in (stop speaking or cancel listening)

### Running Tests & Evaluation Scorecard
```bash
# Offline unit test suite (79 tests)
python -m unittest discover -s tests -p "test_*.py" -v

# Benchmark evaluation scorecard
python -m tests.eval_suite
```

## Registered Tools (58)
| Category | Tools | Default Risk / Autonomy Policy |
| --- | --- | --- |
| **System, Discovery & Skills** | `get_system_info`, `check_computer_permissions`, `list_applications`, `get_active_window`, `list_windows`, `discover_tools`, `read_skill` | Safe (`screen_observation`) |
| **Perception, Guidance & Handoff** | `capture_screen`, `ocr_screenshot`, `analyze_screen`, `ground_ui_target`, `annotate_screen`, `request_human_handoff`, `inspect_accessibility_tree`, `find_ui_element` | Safe (`screen_observation` / `accessibility`; respects macOS TCC) |
| **Desktop Control** | `focus_window`, `open_application`, `open_browser_tab`, `open_url`, `get_active_app`, `list_running_apps`, `take_screenshot`, `send_notification`, `set_clipboard` | Safe (`app_launch` / `screen_observation`, fixed argv, no shell) |
| **Direct Input & Screen Clicking** | `click_on_screen`, `click_element`, `click_coordinates`, `type_text`, `press_key`, `press_shortcut`, `scroll` | Approval required in `balanced`/`assisted`; auto in `autonomous` (`input_control`) |
| **Browser Automation (Isolated)** | `browser_navigate`, `browser_search`, `browser_click`, `browser_read_page`, `browser_screenshot`, `fetch_webpage`, `extract_links` | Safe (`browser_interaction`; isolated ephemeral Chrome CDP / Playwright, SSRF-guarded) |
| **Browser Form Input** | `browser_fill` | Approval required in `balanced`/`assisted` (`input_control`) |
| **Filesystem & Safe Index** | `list_directory`, `read_file`, `search_files`, `create_directory`, `create_file`, `copy_file`, `filesystem_index_scan`, `filesystem_search_index` | Safe (`filesystem_read` / `filesystem_write`, sandboxed to `workspace/`, sensitive paths excluded) |
| **Filesystem Move / Delete** | `move_file`, `delete_file` | Approval required (`filesystem_delete` always asks by default) |
| **macOS Network** | `ping_host`, `get_network_info`, `scan_wifi_networks` | Safe (fixed argv, no shell) |
| **Memory & RAG** | `save_memory`, `recall_memory`, `list_memories`, `save_structured_memory`, `index_workspace_documents`, `search_knowledge_base` | Safe (Local SQLite WAL + contextual retriever) |

## macOS Permissions (`System Settings → Privacy & Security`)
After running `./scripts/install_macos_app.sh`, enable **`/Applications/Rivo.app`** in:
- **Microphone** & **Speech Recognition** — required for voice control.
- **Accessibility** & **Automation (System Events)** — for active app inspection and shortcuts.
- **Screen & System Audio Recording** — for workspace screenshots.
- **Location Services** *(optional)* — allows macOS to unmask `<redacted>` Wi-Fi SSIDs.

See [`docs/ENGINEERING_LOG.md`](docs/ENGINEERING_LOG.md) for architecture decisions, test results, and release history, [`docs/computer_use/`](docs/computer_use/) for host reconnaissance, security audit, and the First Contact report, and [`docs/research/`](docs/research/) for the v3.0 computer-use research suite.
