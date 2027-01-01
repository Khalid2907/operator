# RIVO — Desktop UI/UX Architecture Audit

**Audit Date:** 2027-01-01  
**Git Checkpoint:** tag `pre-rivo-ui-redesign` (commit `4e50d3e`)  
**Framework:** PySide6 (Qt 6.12) native macOS desktop application (`/Applications/Rivo.app`)  
**Runtime Environment:** MacBook Air M5, 16 GB unified memory, macOS 27.2.1 (arm64), Python 3.14.10

---

## 1. Existing UI Inventory & Architecture

| File | Lines | Responsibility | Reuse / Redesign Verdict |
|---|---:|---|---|
| `app/ui/window.py` | 2,510 | Monolithic `QMainWindow` containing sidebar, chat, monitor, approvals, history, memory, personal voice, settings, bridges, tray icon, and voice lifecycle | **Decompose & Redesign** — preserve backend bridges/tray/voice lifecycle, split views into modular panels |
| `app/ui/theme.py` | 348 | Single dark palette (`RivoTokens`), flat QSS stylesheet, SVG HiDPI icon & tray helpers | **Expand** — formalize full Design System (Dark + Light palettes, typography/spacing/radius/motion tokens, clean vector icons) |
| `app/ui/markdown_render.py` | 176 | Markdown → HTML converter (headings, lists, tables, plain `<pre>` code blocks) | **Upgrade** — add lightweight syntax highlighting (Python, JS/TS, Bash, JSON) and clean editorial typography |
| `app/ui/voice_hud.py` | 323 | Frameless always-on-top SkyDive voice pill + 7-bar reactive waveform (`VoiceVisualizerWidget`) | **Upgrade** — extend to all 8 distinct real voice states + reduced-motion support |
| `app/ui/screen_overlay.py` | 235 | Full-screen click-through translucent border & element highlight ring | **Reuse directly** — already clean, non-blocking, and capture-pause aware |
| `app/ui/macos_launcher.swift` | 55 | Native Mach-O bundle launcher keeping `com.khalid.rivo` TCC attribution | **Reuse directly** |

### Backend-to-UI Communication Pattern (Verified Working)
- **Execution:** `AgentWorker(QThread)` executes `Orchestrator.run(goal)` off the Qt main thread and emits structured event dicts (`plan`, `plan_progress`, `tool_call`, `tool_result`, `recovery`, `verification`, `metrics`, `redirect`, `overlay_highlight`, `overlay_capture_pause`, `token`, `answer`, `error`) via Qt queued `Signal(dict)`.
- **Approvals:** `ApprovalBridge(QObject)` blocks the worker thread on `threading.Event` while emitting `approval_requested(tool_name, args_json)` to the Qt UI thread until the user clicks Approve / Deny (or speaks `"approve"`/`"deny"`).
- **Voice:** `WakeWordDaemon` (`rivo-speech live`) and `VoiceListenerWorker(QThread)` stream real RMS mic levels, partial transcripts, and final utterances over `WakeSignalBridge` / Qt signals; `VoiceSpeaker` (`say`) emits speaking state via `SpeakerSignalBridge`.
- **Handoff:** `HandoffController` emits live state transitions (`idle`, `agent_acting`, `paused_human`, `waiting_approval`, `cancelled`) via `HandoffSignalBridge`.

---

## 2. Identified UX, Structural, and Functional Gaps

| # | Area | Finding | Impact |
|---|---|---|---|
| **U-01** | **Architecture** | `app/ui/window.py` is a 2,510-line monolith mixing 6 unrelated views with business orchestration and inline HTML strings. | High maintenance friction; hard to test and keep responsive. |
| **U-02** | **Conversations** | No persistent conversation storage in SQLite. Clicking "New Chat" permanently wipes messages; no recent conversations list, search, rename, delete, or history switching in the sidebar. | Users cannot return to prior sessions or manage multiple threads. |
| **U-03** | **Sidebar** | Fixed 232 px width (not collapsible) and cluttered with footer dropdowns/buttons instead of a clean navigation rail + recent conversations. | Wastes horizontal space on smaller laptop windows and adds visual noise. |
| **U-04** | **Conversation UX** | Single `QTextEdit` dumping raw HTML bubbles: no message copy button, no code-block copy button, no syntax highlighting, no streaming text rendering, no file/image attachment support, no inline collapsible tool indicators. | Feels like a debug log rather than a modern commercial AI desktop product. |
| **U-05** | **Voice States** | Visualizer only distinguishes 6 coarse states; lacks explicit **Transcribing**, **Understanding**, **Executing**, and **Interrupted** indicators, and lacks an inline voice control bar inside the main workspace. | Voice feedback is hidden in the floating HUD or buried in the sidebar button. |
| **U-06** | **Computer Activity** | No dedicated Computer Activity view displaying active app, active window, browser page, real captured screenshot preview, recent OS interactions, and verification status. | Computer-use capabilities feel invisible unless reading raw JSON in the monitor. |
| **U-07** | **Task Management** | Task History is only a flat 6-column table + plain text dump; lacks structured task status views, live step progress, recovery counters, status filtering, and direct Pause/Resume/Stop/Cancel controls. | Users cannot monitor or steer multi-step workflows cleanly. |
| **U-08** | **File Management** | No dedicated File Workspace UI despite having a full `FileScope` + `DirectoryOrganizer` + `TransactionStore` backend. Users cannot visually browse `Downloads`/workspace, preview files, inspect Before→After dry-run organization plans, approve/execute, or click Rollback. | Major backend capability has zero dedicated UI surface. |
| **U-09** | **Settings** | 14 ungrouped settings jammed into one flat `QFormLayout`; lacks categorized sections (General / AI Models / Voice / Autonomy / Memory / Computer Access), Dark/Light appearance switch, reduced-motion preference, per-category tool permission controls, and execution budget (`max_steps`). | Hard to navigate; several backend controls (`max_steps`, per-category overrides, `FileScope` roots) are invisible in UI. |
| **U-10** | **Approvals Flow** | `_on_approval_requested` forcibly switches the whole window to a separate Approvals tab, breaking conversational & visual context. | Jarring context switch during active workflows. |
| **U-11** | **Performance** | Chat HTML grows unbounded via `QTextEdit.append()` on long sessions; `_refresh_settings_info()` queries DB + RAG + memory synchronously after every turn even when Settings isn't visible. | Unnecessary UI-thread work after every response. |

---

## 3. Target Redesign Plan

1. **Design System (`app/ui/theme.py`):** Formal Obsidian Dark & Porcelain Light palettes, typography scale, spacing/radius/duration tokens, refined low-noise styling (no heavy borders, no gimmicky gradients), and reduced-motion flag.
2. **Backend Support (`app/storage/database.py`, `app/voice/background.py`):** Add SQLite `conversations` + `conversation_messages` tables (create, list, search, rename, delete, load) and persist UI preferences (`appearance`, `reduced_motion`, `model_routing`, `max_steps`).
3. **Reusable Component Library (`app/ui/components.py`):** `StatusBadge`, `EditorialMessageWidget` (copy message, syntax-highlighted code blocks with copy buttons, live streaming updates, inline tool chips), `InlineApprovalBanner`, `VoiceActivityBar` (all 8 true backend states), `PlanStepItem`, and `EmptyState`.
4. **Modular Views:**
   - `app/ui/sidebar.py` — Smoothly collapsible rail (`Cmd+\`), `New Chat` (`Cmd+N`), core nav, searchable Recent Conversations (rename/delete/switch), minimal status footer.
   - `app/ui/activity_panel.py` — Expandable right Activity Panel (objective, structured plan checklist, active tool, observations, verification, errors/recovery).
   - `app/ui/computer_view.py` — Live Computer Activity view (active app/window, browser URL, real screenshot preview, live action feed, macOS permissions).
   - `app/ui/tasks_view.py` — Structured Tasks & Workflows view (live active task controls Pause/Resume/Stop/Cancel/Resume Interrupted + filterable task cards & step audit).
   - `app/ui/files_view.py` — Dedicated File Management Workspace (root switcher, search, metadata, safe text/image previews, Before→After dry-run organization planner, one-click verified execution & Rollback).
   - `app/ui/settings_view.py` — 6-section Settings experience (General, AI Models, Voice, Autonomy, Memory & Personal Voice, Computer Access) backed 100% by real runtime state.
5. **Main Shell (`app/ui/window.py`):** Clean coordinator integrating all views, file/image attachments, streaming tokens, real-time events, keyboard shortcuts (`Cmd+N`, `Cmd+\`, `Cmd+K`, `Cmd+,`, `Ctrl+Space`, `Esc`), menu-bar tray, and `FloatingVoiceHUD`.
