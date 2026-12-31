# Reference Projects Deep Technical Analysis & Rivo Integration Report

Source-code-level analysis of the three open-source local AI agent reference repositories stored locally under `References/` (read-only, excluded from Git), and the exact engineering improvements integrated into **Rivo**.

---

## 1. Repository Overview & Licensing

| Repository | License | Primary Stack | Core Purpose |
| --- | --- | --- | --- |
| **Freefall** (`References/freefall-main`) | MIT | Native macOS Swift (`SwiftUI` / `AppKit` / `Carbon` / `AVFoundation` / `ScreenCaptureKit`) + Python backend (`FastAPI`, ONNX STT) | Open-source macOS SkyDive-style voice + screen computer-use companion |
| **OpenClaw** (`References/openclaw-main`) | MIT | TypeScript / Node.js gateway monorepo + macOS companion suite | Local-first multi-channel AI assistant platform with hardened security, skills, and loop recovery |
| **OpenUltron** (`References/OpenUltron-main`) | Apache 2.0 | Python (`FastAPI`, Ollama/MLX, `openjarvis` fork) + Tauri/React UI + Rust helpers | Local voice-first desktop assistant ("Pilot") forked from Stanford OpenJarvis |

> All code integrated into Rivo is cleanly re-implemented in Rivo's own Python/Swift architecture using only ideas and patterns compatible with MIT / Apache 2.0 licensing, targeting Apple Silicon M5 (16 GB unified RAM) with zero heavy runtime dependencies.

---

## 2. Deep Source Findings by Repository

### A. Freefall (`References/freefall-main`, MIT)
Key source modules audited:
- **`app/scripts/local-identity.sh`**: Creates a persistent self-signed local Code Signing identity (`Freefall Local Signing`) in a dedicated user keychain so macOS TCC permissions (`Accessibility`, `Screen Recording`, `Microphone`, `Speech Recognition`) survive rebuilds instead of silently resetting on every ad-hoc `codesign --sign -`.
- **`app/Sources/FreefallClient/KeyboardLayout.swift`**: Resolves hardware virtual keycodes via Carbon `TISCopyCurrentKeyboardLayoutInputSource` + `UCKeyTranslate` with `TISCopyCurrentASCIICapableKeyboardLayoutInputSource` fallback — critical for macOS bilingual users whose keyboard is frequently switched to Arabic!
- **`app/Sources/FreefallClient/InputInjector.swift` & `AccessibilityTree.swift`**:
  - Uses isolated `CGEventSource(stateID: .privateState)` with `localEventsSuppressionInterval = 0` and synthetic `eventSourceUserData` tags so physically held modifiers don't corrupt injected shortcuts.
  - Checks **both** `role == "AXSecureTextField"` AND `subrole == "AXSecureTextField"` (standard macOS `NSSecureTextField` reports `role="AXTextField"`, `subrole="AXSecureTextField"`) plus Carbon `IsSecureEventInputEnabled()`.
  - Enables `AXManualAccessibility = true` and `AXEnhancedUserInterface = true` on Electron/Chromium apps (`Chrome`, `Discord`, `VS Code`, `Cursor`, `Slack`, `Notion`) which otherwise return empty AX trees, with `AXUIElementSetMessagingTimeout` to prevent wedged IPC calls.
  - Hybrid typing tries `kAXSelectedTextAttribute` with brief readback verification before falling back to chunked Unicode `CGEvent`.
- **`app/Sources/FreefallClient/AudioCapture.swift`**: Uses `inputNode.inputFormat(forBus: 0)` (not `outputFormat`) + `setVoiceProcessingEnabled(true)` to prevent AirPods / Bluetooth sample-rate mismatch crashes and leverage Apple hardware AEC.

### B. OpenClaw (`References/openclaw-main`, MIT)
Key source modules audited:
- **`src/security/external-content.ts` & `packages/agent-core/src/turn-taint.ts`**:
  - Wraps untrusted external web/DOM/screen payloads inside per-call random-nonce fences (`<<<EXTERNAL_UNTRUSTED_CONTENT id="<hex>">>>`), strips model template control tokens (`<|im_start|>`, `<|im_end|>`, `[TOOL_CALLS]`), folds zero-width/homoglyph fence spoofers, and tracks turn-level taint to escalate sensitive tool permissions from `allow` → `ask`.
- **`src/logging/secret-redaction-registry.ts`**:
  - Value-based + linear-time regex redaction registry that masks known secret values (including URL-encoded and JSON-escaped variants) and token formats (`Bearer`, `sk-`, `ghp_`, `AKIA`, PEM blocks) before persisting logs or displaying tool output.
- **`packages/agent-core/src/tool-repeat-guard.ts` & `tool-call-repair/promote.ts`**:
  - Two-stage loop guard (warn before block) + period-2/3 ping-pong oscillation cycle detector (`A→B→A→B`, `A→B→C→A→B→C`), paired with a plain-text JSON / `<tool_call>` promoter for local models that occasionally emit raw tool calls in assistant prose.
- **`skills/*/SKILL.md` progressive disclosure**:
  - Injects only a compact 1-line-per-skill index into the system prompt and lets the model load full procedural playbooks on demand via a `read_skill(name)` tool — keeping local 4B prompt token budgets tiny.

### C. OpenUltron (`References/OpenUltron-main`, Apache 2.0)
Key source modules audited:
- **`src/openjarvis/agents/_stubs.py` & `src/openjarvis/engine/ollama.py`**:
  - **Single-System-Message Folding**: Documents and fixes Qwen 3.5 chat-template degradation when multiple `role: "system"` messages appear after index 0 by folding all system context into `messages[0]`.
  - **Qwen `/think` scrubbing**: Strips leaked `/think` / `/no_think` directives from model outputs and tool arguments.
- **`server/desktop_control.py` (`_RISKY`, `multiline_safe`)**:
  - Context-aware semantic UI risk gating: high-impact UI labels (`Delete`, `Send`, `Post`, `Buy`, `Pay`, `Submit`, `Sign Out`, plus Arabic equivalents) and destructive shortcuts (`Cmd+Q`, `Cmd+Shift+Delete`) always escalate to explicit user confirmation even in autonomous mode.
  - Multi-line safe typing converts `\n` to `Shift+Return` so chat apps don't prematurely submit incomplete messages.
- **`server/pilot_voice.py` (`_instant`, `_fix_heard`, `remember_said` / `is_own_echo`)**:
  - Zero-LLM deterministic fast-path (~50 ms, 0 tokens) for unambiguous time/date/single-app commands.
  - STT transcript normalization for common phonetic mishearings of app/agent names.
  - Software echo rejection tracking recently spoken TTS words over a 20 s sliding window so speaker bleed never triggers self-reply loops.
- **Bounded tool execution timeout guard**: Protects the agent loop from hanging indefinitely on wedged AX/network calls.

---

## 3. Comparative Integration Matrix (Adopted vs. Intentionally Rejected)

| Capability | Source Repo | Decision for Rivo | Target Rivo Module(s) |
| --- | --- | --- | --- |
| Stable local Code Signing identity for TCC persistence | Freefall | **Adopted** | `scripts/local_signing_identity.sh`, `scripts/Rivo.entitlements`, `scripts/install_macos_app.sh` |
| `AXManualAccessibility`, `subrole` password guard, `IsSecureEventInputEnabled`, Carbon TIS Arabic-safe shortcuts, `.privateState`, hybrid AX typing | Freefall | **Adopted** | `app/computer/native/rivo_computer.swift`, `app/computer/native.py`, `app/computer/controllers.py` |
| `inputFormat` AirPods crash fix + hardware AEC (`setVoiceProcessingEnabled`) | Freefall | **Adopted** | `app/voice/macos_speech.swift` |
| Overlay auto-pause during `capture_screen` | Freefall | **Adopted** | `app/ui/screen_overlay.py`, `app/tools/computer.py`, `app/ui/window.py` |
| Random-nonce external-content fencing, ChatML token stripping, & web turn-taint escalation | OpenClaw | **Adopted** | `app/security/untrusted.py`, `app/security/permissions.py`, `app/agent/orchestrator.py` |
| Value-based + regex runtime secret redactor | OpenClaw | **Adopted** | `app/security/redactor.py`, `app/agent/orchestrator.py` |
| Two-stage loop guard + period-2/3 ping-pong cycle detector + plain-text tool-call promoter | OpenClaw | **Adopted** | `app/agent/orchestrator.py` |
| Progressive-disclosure `SKILL.md` playbooks (`skills/` + `~/.rivo-private/skills/`) | OpenClaw | **Adopted** | `app/skills/loader.py`, `skills/*/SKILL.md`, `app/tools/router.py` |
| Single-System-Message folding + Qwen `/think` scrubbing | OpenUltron | **Adopted** | `app/agent/orchestrator.py`, `app/llm/ollama_client.py` |
| Semantic UI risk gates (`Send`/`Delete`/`Buy`/`Cmd+Q`) + `multiline_safe` (`Shift+Return`) | OpenUltron | **Adopted** | `app/security/permissions.py`, `app/computer/native/rivo_computer.swift`, `app/tools/computer.py` |
| Software TTS echo rejection, STT transcript normalization, & permission-aware zero-LLM fast-path | OpenUltron | **Adopted** | `app/voice/tts.py`, `app/voice/fast_path.py`, `app/ui/window.py` |
| Bounded concurrency + daemon timeout guard on tool execution | OpenUltron | **Adopted** | `app/tools/registry.py` |
| Continuous 4 fps WebSocket video stream & 670 MB ONNX STT models | Freefall | **Skipped** | Unnecessary RAM/disk overhead on 16 GB M5; Rivo uses native Apple Speech + on-demand AX/OCR |
| Multi-channel messaging gateway daemon, 189 plugins, Postgres, P2P Tailscale mesh | OpenClaw | **Skipped** | Out of scope for a single-user local macOS desktop agent |
| Dual-brain Tauri/React webview, Win32 automation, Rust PyO3 crates, cloud OmniRoute proxy | OpenUltron | **Skipped** | Heavy bloat; Rivo stays lean, native macOS Swift + Python/PySide6 |

---

## 4. Security & Privacy Architecture Impact

1. **Indirect Prompt-Injection Defense in Depth:**
   - Every external web and screen perception tool output is stripped of ChatML/Llama control tokens (`<|im_start|>`, `<|im_end|>`, `[TOOL_CALLS]`), BiDi zero-width spoofers, and homoglyph fences, then wrapped with a fresh 8-byte random hex nonce.
   - Remote web tools (`fetch_webpage`, `extract_links`, `browser_*`) additionally flip `turn_tainted = True` for the remainder of that turn, automatically downgrading `input_control`, `filesystem_write`, `filesystem_delete`, `app_launch`, and `downloads` from `allow` → `ask` and bypassing session-trust.
2. **Context-Aware Semantic UI Risk Gates:**
   - Even in `autonomous` mode, high-impact UI interactions (`Delete`, `Send`, `Post`, `Buy`, `Pay`, `Submit`, `Sign Out`, Arabic equivalents `امسح`/`ابعت`/`ادفع`, `Cmd+Q`, `Cmd+Shift+Delete`) are caught deterministically outside the LLM by `detect_semantic_ui_risk()` and forced to explicit user approval.
3. **Hardened Native Password Protection:**
   - `rivo-computer` now checks `role == "AXSecureTextField"`, `subrole == "AXSecureTextField"`, AND Carbon `IsSecureEventInputEnabled()`, refusing to inspect values or inject keystrokes into any password field.
4. **Zero-Leak Audit Logging:**
   - `SecretRedactor` scrubs known secret env values (plus URL/JSON-encoded forms) and common key/token formats before tool outcomes or arguments reach `TaskStore` SQLite or the PySide6 Execution Monitor.
