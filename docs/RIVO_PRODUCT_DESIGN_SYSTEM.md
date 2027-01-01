# RIVO Product Design System & Desktop UI

**Modules:** `app/ui/theme.py`, `app/ui/components.py`, `app/ui/window.py`, `app/ui/sidebar.py`, `app/ui/activity_panel.py`, `app/ui/tasks_view.py`, `app/ui/computer_view.py`, `app/ui/files_view.py`, `app/ui/integrations_view.py`, `app/ui/settings_view.py`, `app/ui/voice_hud.py`, `app/ui/screen_overlay.py`, `app/ui/markdown_render.py`  
**Tests:** `tests/test_ui_transformation.py`, `tests/test_ui_redesign.py`, `tests/test_ui_markdown.py`

---

## 1. Design Philosophy & Visual Tokens

RIVO's PySide6 desktop shell (`app/ui/theme.py`, `RivoTokens`) follows a minimalist, calm desktop design system built on a **60/30/10 neutral color architecture** and a **strict 4/8px spatial grid** (`SPACE_XS=4`, `SPACE_SM=8`, `SPACE_MD=16`, `SPACE_LG=24`, `SPACE_XL=32`) across **Graphite Dark** (`#0D0D10` canvas / `#111115` sidebar / `#16161B` cards / `#1E1E24` elevated) and **Porcelain Light** (`#FAFAFB` canvas / `#F3F3F6` sidebar / `#FFFFFF` cards / `#EFEFF3` elevated):
- **60/30/10 Restraint:** 60% neutral surfaces, 30% crisp typographic hierarchy (`#F4F4F6` / `#A1A1AA` / `#71717A` in dark; `#18181B` / `#52525B` / `#71717A` in light), and 10% single emerald accent (`#10B981` / `#059669`) + semantic status signals reserved strictly for active or actionable states.
- **Sectioned Sidebar & Bottom Utility Bar (`CollapsibleSidebar`):** 236px expanded ↔ 56px collapsed icon rail divided with subtle hairline rules into **WORKSPACE** (`Chat`, `Tasks`, `Computer`, `Files`), **SYSTEM** (`Integrations`, `Memory`), and **RECENT** conversations; compact `+` and collapse icons in the header, and a bottom utility row pairing the **Profile** button with icon-only **Mic** and **Settings gear** controls.
- **Icon-First Workspace & Floating Voice HUD (`FloatingVoiceHUD`, `VoiceActivityBar`):** compact 48px top header (hiding the macOS Permissions pill whenever permissions are already granted), spacious default welcome canvas (Activity Panel collapsed until toggled or a task begins), 36px workspace voice strip, icon-first composer dock, and a balanced dark/light adaptive floating voice pill with concise state labels (`Ready`, `Listening`, `Thinking`, `Working`, `Paused`, `Speaking`, `Approval`) and contextual pause/resume/stop controls.
- **Typography & Accessible Motion:** native macOS system UI sans + monospace (`FONT_MONO`) for digests, tool signatures, metrics, and code blocks; theme-adapted vector brand mark (`render_brand_mark`) and 1.75px monochrome Lucide-style icons (`make_glyph_icon`); full `reduced_motion` support.
- **Semantic Status Badges (`StatusBadge`):** distinct high-contrast badges for `ready`/`verified`/`completed` (emerald), `running` (indigo), `waiting_approval`/`paused`/`partial`/`unverified`/`budget_exceeded` (amber), `failed`/`error`/`blocked` (rose), and `pending`/`cancelled`/`not_configured` (slate).

---

## 2. Product Workspaces (7 Real Destinations)

| Nav Index | View | Real Backend Wiring |
| --- | --- | --- |
| 0 | **Workspace** | Persistent SQLite conversations, editorial messages, minimal `VoiceActivityBar`, toggleable card `ActivityPanel`, icon-first composer dock, and structured `InlineApprovalBanner` |
| 1 | **Tasks** (`TasksView`) | Live Pause/Resume/Stop/Resume-Interrupted controls, compact status filter pills (`All`, `Running`, `Completed`, `Blocked`, `Failed`, `Interrupted`), durable `task_steps` graph evidence, and `ActionReceipt` status tags (`VERIFIED`, `UNVERIFIED`, `BLOCKED`, `ERROR`) |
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
