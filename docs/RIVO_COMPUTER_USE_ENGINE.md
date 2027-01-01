# RIVO Computer Use Engine

**Modules:** `app/computer/engine.py`, `app/computer/perception.py`, `app/computer/controllers.py`, `app/computer/compatibility.py`, `app/computer/command_grammar.py`, `app/computer/handoff.py`, `app/computer/navigation_mode.py`, `app/computer/native.py`, `app/tools/computer.py`  
**Tests:** `tests/test_computer_engine.py`, `tests/test_computer_use.py`, `tests/test_command_grammar.py`, `tests/test_navigation_mode.py`, `tests/test_skydive_handoff.py`

---

## 1. Closed-Loop Execution Architecture

`ComputerUseEngine` replaces fire-and-forget UI clicks with a deterministic state-verified transaction loop:

```text
OBSERVE (active window + AX tree + optional screenshot hash)
   │
   ▼
GROUND (prefer AX semantic match -> Vision OCR -> VLM JSON coordinates -> explicit coords)
   │
   ▼
PRECHECK (handoff pause/cancel/takeover + single NavigationController gate + stale #N check)
   │
   ▼
ACT (dispatch one primitive via DesktopController / NativeBridge / BrowserController)
   │
   ▼
WAIT & RE-OBSERVE (bounded settle_ms + poll_interval_ms up to verify_timeout_ms)
   │
   ▼
VERIFY (AX tree delta, frontmost app/window match, focused value read-back, or visual diff)
   │
   ▼
RECEIPT & RECOVER (emit verified + evidence; bounded retry/re-ground on transient failure)
```

### Perception Hierarchy

1. **Application APIs / structured tools** (Gmail REST, Calendar REST, FileScope) when available.
2. **macOS Accessibility API (`rivo-computer` Swift bridge)** for semantic UI roles, labels, frames, and focused values.
3. **Browser DOM & Accessibility Snapshot** via Playwright (when installed) or Chrome CDP fallback.
4. **macOS Vision OCR** (`ocr_screenshot`) for text on non-AX surfaces.
5. **Local VLM Grounding** (`PerceptionEngine.ground_target` tier 3): parses structured JSON bounding/center coordinates when returned and refuses to fabricate hits when coordinates are missing.

---

## 2. Navigation Modes, Handoff & Human Takeover

- A **single shared `NavigationController`** (`dry_run`, `background`, `drive`, `guide`) is created in `build_runtime()` and passed to `HandoffController`, `ComputerUseEngine`, and `register_computer_tools()` (fixing baseline defect D2).
- `dry_run` plans actions without mutating desktop state and explicitly returns `dry_run: True, executed: False, verified: False`.
- `HandoffController` enforces pause/resume/cancel/human-takeover between steps and during post-action waits; moving the physical mouse during automated execution pauses agent control cleanly.
- `execute_command_line` parses Freefall command-grammar lines, passes every mutating verb through `PermissionChecker` semantic risk detection (fixing D3), and honors handoff/navigation gating. The `copy` verb is wired honestly instead of returning fake `ok: true` (fixing D4).

---

## 3. Application Compatibility Registry

`app/computer/compatibility.py` (`CompatibilityRegistry`) maintains honest profiles per macOS application category (Finder, Safari, Google Chrome, VS Code, Terminal, Mail, Calendar, Notes, Preview, Spreadsheets/Numbers, System Settings, File Dialogs), declaring:
- `grounding_order` (e.g. `accessibility` → `vision_ocr` → `vlm` → `coordinates`),
- `verification` signals (`ax_state`, `window_title`, `visual_diff`),
- known app `shortcuts`, `quirks`, `verified_workflows`, and explicit `limitations`.

`ComputerUseEngine` and `ComputerActivityView` consult this registry directly without claiming universal compatibility across untested applications.

---

## 4. macOS Permissions & Diagnostics

`PerceptionEngine.check_permissions()` and `check_computer_permissions` inspect live macOS TCC status:
- **Accessibility** (required for AX tree inspection and CGEvent input)
- **Screen Recording** (required for screenshots and OCR)
- **Automation (System Events)** (required for AppleScript window/app control)

Missing permissions classify as `error_type="os_permission_required"`, preventing blind retries and surfacing exact macOS System Settings remediation steps.
