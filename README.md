# OPERATOR v2.0

A locally running **voice-controlled AI desktop agent** built with Python, Ollama, Apple on-device Speech, SQLite, and PySide6. OPERATOR listens to live voice commands or text prompts, plans multi-step tasks, invokes permission-checked tools, indexes local documents with RAG, speaks concise answers aloud with instant barge-in, and verifies outcomes before reporting success.

## What's New in v2.0 (Voice Control & Skydive-Style HUD)
Inspired by architectural analysis of **Freefall** (on-device Apple Speech + floating companion pill + instant Esc barge-in) and **OpenUltron** (silence-based VAD endpointing + sentence-chunked TTS queue):
- **Native macOS On-Device Speech Recognition (`app/voice/macos_speech.swift`):** Compiled Apple Silicon Swift helper using `AVAudioEngine` + `SFSpeechRecognizer` (`requiresOnDeviceRecognition`) streaming live microphone RMS levels, word-by-word partial transcripts, and auto-silence finalization — zero cloud API keys, zero multi-GB downloads.
- **Skydive-Style Floating Voice HUD (`app/ui/voice_hud.py`):** Draggable always-on-top translucent dark pill with animated state orb, 7-bar mic-reactive waveform, live streaming transcript, inline Approve/Deny buttons, and instant `Esc` / Talk barge-in.
- **Sentence-Queued Local TTS (`app/voice/tts.py`):** Markdown-aware speech cleaner (condenses tables and code blocks naturally) + queued macOS `say` engine with instant interruption.
- **Spoken Approval Commands (`app/voice/commands.py`):** Approve or deny sensitive actions via voice (`"approve"` / `"deny"` / `"موافق"` / `"لا"`) or click directly on the floating HUD.
- **Formatted Markdown UI (`app/ui/markdown_render.py`):** Renders real HTML tables, lists, code blocks, and structured Execution Monitor cards.

## Quick Start
```bash
source .venv/bin/activate
cp .env.example .env

# Launch Desktop Control Center + Floating Voice HUD
python -m app.main --ui

# Launch directly into the Floating Voice HUD pill
python -m app.main --hud

# Or run the interactive CLI (supports 'voice', 'history', 'index')
python -m app.main

# Install /Applications/OPERATOR.app (with native macOS speech helper & permissions)
./scripts/install_macos_app.sh
open /Applications/OPERATOR.app
```

### Keyboard Shortcuts (Desktop UI & HUD)
- **`Ctrl + Space`** — Start / stop listening (and interrupt speech)
- **`Esc`** — Instant barge-in (stop speaking or cancel listening)

### Running Tests & Evaluation Scorecard
```bash
# Offline unit test suite (34 tests)
python -m unittest discover -s tests -p "test_*.py" -v

# Benchmark evaluation scorecard
python -m tests.eval_suite
```

## Registered Tools (22)
| Category | Tools | Risk Policy |
| --- | --- | --- |
| **Filesystem** | `list_directory`, `read_file`, `search_files`, `create_directory`, `create_file` | Safe (sandboxed to `workspace/`) |
| **Filesystem** | `move_file` | Approval required |
| **Browser** | `fetch_webpage`, `extract_links` | Safe (public HTTP/HTTPS only, SSRF-guarded) |
| **macOS Desktop & Network** | `get_active_app`, `list_running_apps`, `take_screenshot`, `ping_host`, `get_network_info`, `scan_wifi_networks` | Safe (fixed argv, no shell) |
| **macOS Desktop Actions** | `open_application`, `send_notification`, `set_clipboard` | Approval required |
| **Memory** | `save_memory`, `recall_memory`, `list_memories` | Safe (SQLite) |
| **RAG** | `index_workspace_documents`, `search_knowledge_base` | Safe (SQLite vector store) |

## macOS Permissions (`System Settings → Privacy & Security`)
After running `./scripts/install_macos_app.sh`, enable **`/Applications/OPERATOR.app`** in:
- **Microphone** & **Speech Recognition** — required for voice control.
- **Accessibility** & **Automation (System Events)** — for active app inspection and notifications.
- **Screen & System Audio Recording** — for workspace screenshots.
- **Location Services** *(optional)* — allows macOS to unmask `<redacted>` Wi-Fi SSIDs.

See [`docs/ENGINEERING_LOG.md`](docs/ENGINEERING_LOG.md) for architecture decisions, test results, and release history.
