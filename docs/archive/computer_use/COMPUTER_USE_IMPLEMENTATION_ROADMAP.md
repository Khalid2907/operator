# Rivo (OPERATOR) — Computer-Use Implementation Roadmap

**Approach:** Incremental, tested engineering milestones that extend Rivo's existing Python + Ollama + SQLite + PySide6 runtime without rewriting working subsystems or adding heavy dependencies that threaten the host's `21 GiB` disk / `16 GB` unified memory budget.

---

## 1. Codebase Audit: Before vs. After This Milestone

| Capability | State Before This Mission | Implemented in This Mission | Remaining Next Increment |
| --- | --- | --- | --- |
| **System Reconnaissance** | Manual shell checks only | [system_info.py](file:///Users/khalid/khalid-ai/operator/app/computer/system_info.py) + `get_system_info`, `list_applications` | Periodic refresh / UI system dashboard card |
| **Permission Detection** | No TCC probing; `screencapture` failed opaquely | [rivo_computer.swift](file:///Users/khalid/khalid-ai/operator/app/computer/native/rivo_computer.swift) (`status`) + `check_computer_permissions` + exact System Settings remediation | Interactive "Open System Settings" helper button in Desktop UI |
| **Screenshot Capture** | Full-screen only (`take_screenshot`), no diffing | [perception.py](file:///Users/khalid/khalid-ai/operator/app/computer/perception.py): full screen, window ID, region, metadata, SHA-256 visual diffing | Automatic pre/post diff hook around coordinate clicks |
| **Accessibility Inspection** | None | `rivo-computer` (`tree`, `find`, `press`, `set_value`), secure password field refusal, `inspect_accessibility_tree`, `find_ui_element` | Live end-to-end AX benchmark after user grants `Rivo.app` Accessibility TCC |
| **OCR & Vision Analysis** | None | Native Apple `Vision` OCR (`ocr_screenshot`, bilingual `en-US`/`ar-SA`, `< 250 ms`) + Ollama Qwen 3.5 VLM (`analyze_screen`) | Automatic Retina `px / scale` OCR-to-click grounding helper |
| **Desktop Interaction** | `open_application`, `open_browser_tab`, `press_shortcut` only | [controllers.py](file:///Users/khalid/khalid-ai/operator/app/computer/controllers.py): `DesktopController` + `ApplicationController` (`focus_window`, `click_element`, `click_coordinates`, `type_text`, `press_key`, `scroll`) | Menu-bar traversal (`m.*`) helper + window drag/resize |
| **Browser Automation** | Read-only `requests` HTML fetch only | Dual-backend `BrowserController` ([cdp.py](file:///Users/khalid/khalid-ai/operator/app/computer/cdp.py) zero-dep isolated Chrome CDP + optional Playwright): `browser_navigate`, `browser_search`, `browser_click`, `browser_fill`, `browser_read_page`, `browser_screenshot` | Multi-tab switch/close tools + workspace download verification |
| **Filesystem Discovery & Ops** | 6 workspace tools (`list`, `read`, `search`, `mkdir`, `create`, `move`) | [fs_index.py](file:///Users/khalid/khalid-ai/operator/app/computer/fs_index.py) safe SQLite index with sensitive-path denylist + `filesystem_index_scan`, `filesystem_search_index`, `copy_file`, `delete_file` | User-configurable extra `authorized_roots` in UI Settings |
| **Autonomy & Policy Engine** | 3 flat modes (`standard`/`auto`/`strict`) | [permissions.py](file:///Users/khalid/khalid-ai/operator/app/security/permissions.py): `assisted` / `balanced` / `autonomous` + 11 permission categories + `data/autonomy_policy.json` overrides + hard boundaries | Visual per-category policy matrix editor in Desktop UI |
| **Observe-Act-Verify Loop** | Basic loop guard, no verifiers or session state | [registry.py](file:///Users/khalid/khalid-ai/operator/app/tools/registry.py) verifier callbacks + [session_state.py](file:///Users/khalid/khalid-ai/operator/app/computer/session_state.py) + `recovery_hint` injection in `Orchestrator` | Multi-step dynamic replanner on failed plan steps + persistent workflow summary saver |
| **macOS App Bundle** | Bundled `rivo-speech` only | [install_macos_app.sh](file:///Users/khalid/khalid-ai/operator/scripts/install_macos_app.sh) compiles both `rivo-speech` and `rivo-computer` inside `/Applications/Rivo.app` | Code-signing with a stable local dev certificate so TCC grants persist across rebuilds |

---

## 2. Prioritized Next-Stage Roadmap (Post-First-Contact)

### Priority 1 — Immediate (User Action + Verification)
1. **Enable macOS TCC for `/Applications/Rivo.app`:**
   - `System Settings → Privacy & Security → Accessibility` → enable `Rivo.app`
   - `System Settings → Privacy & Security → Screen & System Audio Recording` → enable `Rivo.app`
   - *Acceptance criterion:* `check_computer_permissions` returns `accessibility: true`, `screen_recording: true`, and `inspect_accessibility_tree("Calculator")` returns live button elements (`AXButton`).
2. **Stable Local Code Signing for `Rivo.app`:**
   - Sign `Rivo.app`, `rivo-speech`, and `rivo-computer` with a local self-signed Apple Development / ad-hoc designated identity so macOS does not revoke Accessibility/Screen Recording grants whenever the helper is rebuilt.

### Priority 2 — Reliability & Grounding (1–2 Weeks)
3. **Hybrid Grounding Pipeline (`AX → Vision OCR → VLM`):**
   - Implement a deterministic `ground_target(query)` helper that tries `find_ui_element` first, falls back to `ocr_screenshot` bounding-box matching (converted from Retina pixels via `x_pt = box_x / scale`), and invokes `qwen3.5:4b` VLM only when both semantic layers miss.
   - *Why:* Live M5 measurements show Apple Vision OCR runs in `~200 ms` with crisp accuracy, whereas `qwen3.5` VLM takes `8–30+ s` and can misread small UI chrome.
4. **Dynamic Plan Revision & Recovery Engine:**
   - Extend `Orchestrator` to track `ExecutionPlan` step completion explicitly, trigger a targeted replan call when a step fails verification (`verified: false`) twice, and support configurable `max_steps` / iteration budgets from `data/autonomy_policy.json`.

### Priority 3 — Expanded Scope & Desktop UI (2–3 Weeks)
5. **Desktop UI Computer-Use & Policy Panel (`app/ui/window.py`):**
   - Add a **Permissions & Policy** sub-panel showing live macOS TCC badges (green/amber), per-category `allow / ask / deny` dropdowns persisted to `data/autonomy_policy.json`, and authorized filesystem index folders (`Desktop`, `Documents`, `Downloads` opt-in).
6. **Workflow Memory Summarization:**
   - On multi-step task completion, extract a concise 1-line verified workflow summary (app used, tools succeeded, blockers encountered) into `PersonalMemoryStore` without storing raw screenshots or AX dumps.
7. **Multi-Tab Browser & Download Management:**
   - Add `browser_new_tab`, `browser_switch_tab`, `browser_close_tab`, and workspace-sandboxed download verification to `BrowserController`.
8. **Reproducible End-to-End Computer-Use Benchmark Suite:**
   - Extend `tests/eval_suite.py` with live macOS tasks (app focus, Calculator arithmetic via AX, multi-page Chrome CDP research, workspace file organization, failure recovery) tracking completion rate, latency, LLM calls, and RAM delta on the 16 GB M5 host.
