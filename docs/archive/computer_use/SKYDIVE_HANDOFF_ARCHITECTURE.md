# Rivo — OpenAI SkyDive-Inspired Voice & Computer Handoff Architecture

## 1. What OpenAI SkyDive Introduced (Research Summary)

OpenAI's **Skydive** (built from the acquisition of Software Applications Inc., creators of the macOS assistant "Sky") redefined desktop computer-use agents around **real-time voice + screen co-piloting** rather than slow, isolated screenshot chat loops:

1. **Continuous Screen & Audio Context:** Instead of asking the user to describe what is on screen, the agent knows what app and window are currently in focus the moment you speak.
2. **Seamless Human ↔ Agent Handoff:** You can let the agent drive the cursor, grab back your physical mouse/keyboard at any micro-moment without fighting the cursor, finish a manual step (such as typing a password), and hand control back.
3. **Mid-Action Voice Redirection:** You can speak *while* the agent is working (*"actually put it on the right"*, *"pause"*, *"click Cancel instead"*) and the agent pivots mid-task without restarting.
4. **On-Screen Visual Overlays & Annotations:** A visible target cursor, glowing active border, and screen annotations show exactly what the agent is clicking or pointing out, paired with crisp tactile sound cues and approval gates on risky actions.

---

## 2. How Rivo Implements the Same Experience 100% Locally on Apple Silicon

SkyDive streams raw desktop video and microphone audio over `LiveKitWebRTC` to cloud GPT models behind a paid tier. **Rivo delivers the same handoff UX 100% locally** on a 16 GB Apple M5 Mac without cloud streaming or WebRTC overhead:

| SkyDive Concept | Rivo Local Implementation | File |
| --- | --- | --- |
| **Human ↔ Agent Handoff State Machine** | `HandoffController` (`idle` ↔ `agent_acting` ↔ `paused_human` ↔ `waiting_approval` ↔ `cancelled`) | [handoff.py](file:///Users/khalid/khalid-ai/operator/app/computer/handoff.py) |
| **Physical Mouse Takeover** | `150 ms` `QCursor.pos()` delta monitor (ignores Rivo's own `mark_agent_cursor_move` grace window; moving the mouse `≥ 65 px` immediately pauses Rivo and flashes **"YOU HAVE CONTROL"**) | [window.py](file:///Users/khalid/khalid-ai/operator/app/ui/window.py), [handoff.py](file:///Users/khalid/khalid-ai/operator/app/computer/handoff.py) |
| **Mid-Action Voice Redirection** | Clicking **Talk / Redirect** (`Ctrl+Space`) works *while* Rivo is running; spoken handoff commands (`pause`, `take over`, `continue`, `cancel`, Arabic `استنى`/`كمل`/`الغي`) execute instantly, and any other utterance injects a `[LIVE VOICE REDIRECT]` straight into the active loop with dynamic tool re-routing | [commands.py](file:///Users/khalid/khalid-ai/operator/app/voice/commands.py), [orchestrator.py](file:///Users/khalid/khalid-ai/operator/app/agent/orchestrator.py) |
| **On-Screen Cursor Ring, Glow Border & Ink Annotations** | Click-through transparent full-screen macOS PySide6 overlay (`WindowTransparentForInput`) drawing pulsing screen edge status, animated target rings/boxes over clicked buttons, and non-destructive `annotate_screen` callouts | [screen_overlay.py](file:///Users/khalid/khalid-ai/operator/app/ui/screen_overlay.py) |
| **One-Call Voice Screen Clicking** | `click_on_screen(target)` chains 3-tier grounding (`AXUIElement` → fast Retina-scaled Apple Vision OCR → optional VLM) → visual target ring highlight → cursor mark → `AXPress` / `CGEvent` click | [computer.py](file:///Users/khalid/khalid-ai/operator/app/tools/computer.py), [perception.py](file:///Users/khalid/khalid-ai/operator/app/computer/perception.py) |
| **Live Active-Screen Context** | Fast (`< 20 ms`) `get_active_window()` snapshot injected automatically on every task start so references like *"here"* or *"this window"* resolve immediately | [orchestrator.py](file:///Users/khalid/khalid-ai/operator/app/agent/orchestrator.py) |
| **Floating Handoff Companion Pill & Audio Cues** | Always-on-top `FloatingVoiceHUD` with reactive waveform, inline **Take Over** / **Hand Back** / **Redirect** / **Approve** / **Deny** controls, `Esc` takeover/cancel, and non-blocking macOS system audio cues | [voice_hud.py](file:///Users/khalid/khalid-ai/operator/app/ui/voice_hud.py), [commands.py](file:///Users/khalid/khalid-ai/operator/app/voice/commands.py) |

---

## 3. Honest Local vs. Cloud Tradeoffs

- **What Rivo matches or exceeds locally:** Instant native Apple Silicon STT (`SFSpeechRecognizer`), zero cloud privacy exposure, `< 30 ms` native Accessibility interaction, `~200 ms` Apple Vision OCR, click-through visual overlays, physical mouse takeover, mid-action voice steering, and strict `AXSecureTextField` password protection.
- **Where cloud models still lead:** OpenAI's cloud models process continuous multi-FPS video streams at massive parameter scale, whereas local `qwen3.5:4b` runs on-demand multimodal snapshots (`~15 s` VLM). Rivo compensates by prioritizing **deterministic DOM (`0–16 ms`) → native AX (`< 30 ms`) → Apple Vision fast OCR (`~200 ms`)** and invoking VLM only as a last resort.
- **Required macOS Permissions for Live Desktop Clicking:** Enable **`/Applications/Rivo.app`** in `System Settings → Privacy & Security → Accessibility` and `Screen & System Audio Recording`.
