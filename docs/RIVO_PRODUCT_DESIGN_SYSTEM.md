# RIVO Product Design System & Desktop UI

**Modules:** `app/ui/theme.py`, `app/ui/components.py`, `app/ui/window.py`, `app/ui/sidebar.py`, `app/ui/activity_panel.py`, `app/ui/tasks_view.py`, `app/ui/computer_view.py`, `app/ui/files_view.py`, `app/ui/integrations_view.py`, `app/ui/settings_view.py`, `app/ui/voice_hud.py`, `app/ui/screen_overlay.py`, `app/ui/markdown_render.py`  
**Tests:** `tests/test_ui_transformation.py`, `tests/test_ui_redesign.py`, `tests/test_ui_markdown.py`

---

## 1. Design Philosophy & Visual Tokens

RIVO's PySide6 desktop shell (`app/ui/theme.py`, `RivoTokens`) follows a calm, functional, dual-theme desktop identity (**Obsidian Dark** and **Porcelain Light**) with zero decorative clutter:
- **Typography & Hierarchy:** native macOS system UI sans + monospace (`FONT_MONO`) strictly for digests, tool signatures, metrics, and code blocks; syntax-highlighted markdown rendering (`app/ui/markdown_render.py`).
- **Accessible Motion:** subtle state indicators only when the agent or voice subsystem is active; full `reduced_motion` support disabling waveform pulse and sidebar slide animations.
- **Semantic Status Badges (`StatusBadge`):** distinct high-contrast badges for `ready`/`verified`/`completed` (emerald), `running` (indigo), `waiting_approval`/`paused`/`partial`/`unverified`/`budget_exceeded` (amber), `failed`/`error`/`blocked` (rose), and `pending`/`cancelled`/`not_configured` (slate).

---

## 2. Product Workspaces (7 Real Destinations)

| Nav Index | View | Real Backend Wiring |
| --- | --- | --- |
| 0 | **Workspace** | Persistent SQLite conversations, editorial messages, integrated `VoiceActivityBar`, collapsible `ActivityPanel`, and structured `InlineApprovalBanner` |
| 1 | **Tasks** (`TasksView`) | Live Pause/Resume/Stop/Resume-Checkpoint controls, status filter chips (`All`, `Running`, `Completed`, `Partial`, `Blocked`, `Failed`, `Cancelled`, `Interrupted`), durable `task_steps` graph evidence, and `ActionReceipt` status tags (`VERIFIED`, `UNVERIFIED`, `BLOCKED`, `ERROR`) |
| 2 | **Computer Activity** (`ComputerActivityView`) | Real TCC permission badges (Accessibility/Screen/Automation), active app + compatibility category (`CompatibilityRegistry`), real captured screenshots (never fabricated), and Pause/Take-Control/Resume/Stop buttons wired to `HandoffController` |
| 3 | **Files** (`FilesWorkspaceView`) | Scoped directory browser, duplicate detection, and dry-run Before → After folder organization preview + SHA-256 transactional rollback |
| 4 | **Memory** (Settings §4) | Searchable structured memory table, provenance/verification inspection, Confirm/Delete/Export controls, Personal Voice Engine controls |
| 5 | **Settings** (`SettingsView`) | 6 sections: General, AI Models (Ollama status + pinned/auto router + max steps), Voice (CoreAudio mic, VAD, wake, speaker verification, AND persisted `VoicePersonality` tone/verbosity/progress narration), Autonomy, Memory & Style, Computer Access |
| 6 | **Integrations** (`IntegrationsView`) | Live Gmail & Calendar OAuth status (`Not Configured` / `Not Connected` / `Awaiting OAuth` / `Connected` / `Auth Error`), granted scopes, 0600 store check, loopback Connect / Refresh / Disconnect actions, and explicitly labeled unavailable future connectors |

---

## 3. Evidence-First Honesty & Approval UX

- **No fake verified checkmarks:** `ActivityPanel.update_tool_result()` displays an amber `Unverified` badge whenever `verification_required=True` and `verified=False`, and `set_verification()` surfaces exact `Verified / Unverified / Failed / Blocked` counts plus warnings.
- **Structured `InlineApprovalBanner`:** for email sends, renders `From Account`, `To`, `Cc`, `Bcc`, `Subject`, `Attachments`, `Thread/Draft ID`, full `Body` preview, 16-char `Digest`, risk rationale, explicit digest-invalidation notice, hides `Trust for Session`, and provides an inline **Request Revision** input that invalidates the pending send and injects a live redirect.
- **No dead controls:** unconfigured OAuth connect buttons are disabled with actionable setup instructions (`RIVO_GOOGLE_CLIENT_ID`).
