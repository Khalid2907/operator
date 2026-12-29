# Rivo (OPERATOR) — Permission & Security Audit

**Audit Date:** 2026-12-29  
**Core Security Principle:** The LLM proposes actions; Python enforces authorization outside the model; macOS TCC enforces operating-system privacy independently. Autonomy modes **never** bypass macOS privacy controls.

---

## 1. Live macOS Privacy (TCC) Permission Status

Measured via `data/bin/rivo-computer status` and live `osascript` / `screencapture` probes:

| macOS TCC Permission | Current CLI/IDE Host Status | Required For | How to Grant Safely for `Rivo.app` |
| --- | --- | --- | --- |
| **Accessibility** | **NOT GRANTED (`false`)** | `inspect_accessibility_tree`, `find_ui_element`, `click_element`, `click_coordinates`, `type_text`, `press_key`, `scroll` | `System Settings → Privacy & Security → Accessibility` → enable **`Rivo.app`** (and/or Terminal/IDE if running CLI) |
| **Screen & System Audio Recording** | **NOT GRANTED (`false`)** | `capture_screen`, `take_screenshot`, reading other apps' window titles in `list_windows` | `System Settings → Privacy & Security → Screen & System Audio Recording` → enable **`Rivo.app`** |
| **Automation (System Events)** | **GRANTED (`true`)** | `get_active_app`, AppleScript tab opening (`open_browser_tab`), notifications | `System Settings → Privacy & Security → Automation` |
| **Microphone & Speech Recognition** | Bundle plist configured | On-device voice control (`rivo-speech`) | `System Settings → Privacy & Security → Microphone` & `Speech Recognition` |
| **Location Services** *(optional)* | Not granted (SSIDs show `<redacted>`) | Unmasking nearby Wi-Fi SSIDs in `scan_wifi_networks` | `System Settings → Privacy & Security → Location Services` |

> **App Bundle Attachment:** [install_macos_app.sh](file:///Users/khalid/khalid-ai/operator/scripts/install_macos_app.sh) compiles both `rivo-speech` and `rivo-computer` directly into `/Applications/Rivo.app/Contents/MacOS/` and exports `RIVO_COMPUTER_BIN`, so permissions granted to `Rivo.app` apply cleanly to all native perception and interaction calls.

---

## 2. Configurable Autonomy Levels & Category Policy Matrix

Implemented in [permissions.py](file:///Users/khalid/khalid-ai/operator/app/security/permissions.py) (configurable via UI header dropdown or `data/autonomy_policy.json` without editing source code):

| Permission Category | `assisted` (`strict`) | `balanced` (`standard` default) | `autonomous` (`auto`) | Notes |
| --- | --- | --- | --- | --- |
| `screen_observation` | `allow` | `allow` | `allow` | Read-only observation; still gated by macOS Screen Recording TCC |
| `accessibility` | `allow` | `allow` | `allow` | Read-only AX tree inspection; still gated by macOS Accessibility TCC |
| `filesystem_read` | `allow` | `allow` | `allow` | Locked to `workspace/` or explicitly authorized roots |
| `filesystem_write` | `ask` | `allow` | `allow` | Non-destructive create/copy inside `workspace/` (no overwrites) |
| `app_launch` | `ask` | `allow` | `allow` | Validated app name regex; fixed argv `open -a` |
| `browser_interaction` | `ask` | `allow` | `allow` | Isolated ephemeral Chrome profile; SSRF-guarded (`http`/`https` public hosts only) |
| `input_control` | `ask` | `ask` | `allow` | Mouse clicks, typing, shortcuts, browser form fills |
| `downloads` | `ask` | `ask` | `allow` | Bounded to workspace download directory |
| `filesystem_delete` | `ask` | `ask` | **`ask`** | **Always prompts unless explicitly overridden by user in `data/autonomy_policy.json`** |
| `shell_execution` | **`deny`** | **`deny`** | **`deny`** | **Fundamental security boundary: arbitrary shell execution is never exposed to the LLM** |
| `system_config` | **`deny`** | **`deny`** | **`deny`** | **Fundamental security boundary: OS/TCC modifications stay blocked** |

---

## 3. Built-In Security & Privacy Hardening Controls

1. **No Arbitrary Shell Tool:** Every system command uses fixed `argv` lists (`subprocess.run([...])`, `shell=False`) with strict regex argument validation (app names, hostnames, single keys).
2. **Secure Password Field Protection (`rivo_computer.swift`):** `AXSecureTextField` values are **never read** (masked as `<secure field — value never read>`) and `press` / `set_value` actively refuse interaction (`error_code: "secure_field"`).
3. **Browser Session & SSRF Isolation (`cdp.py`, `controllers.py`, `browser.py`):**
   - Isolated ephemeral `--user-data-dir` temp profile created per session and deleted on `close()`. Never reads personal Chrome cookies, Keychain logins, history, or extensions.
   - `_validate_url()` blocks `file://`, `javascript:`, `localhost`, `127.0.0.1`, RFC1918 private IPs, and link-local addresses.
   - Fetched page text carries an explicit untrusted-data prompt injection warning.
4. **Filesystem Sandboxing & Credential Denylist (`filesystem.py`, `fs_index.py`):**
   - All file writes/copies/moves/deletes resolve symlinks and verify `target.is_relative_to(workspace_root)`.
   - `FilesystemIndex` unconditionally skips `.ssh`, `.gnupg`, `.aws`, `.kube`, `Keychains`, `Cookies`, `.env*`, `*.pem`, `*.key`, `credentials`, `token`, `password`, and financial filename patterns.
5. **Memory Privacy Separation (`memory/store.py`, `computer/session_state.py`):**
   - Raw screenshots and AX trees stay in temporary `ComputerSessionState` and are never permanently archived into `PersonalMemoryStore`.
   - `PersonalMemoryStore` rejects secrets/API keys (`sk-`, `ghp_`, `AKIA`, `password=...`, private key blocks) and honors user opt-out topics.
   - All personal data remains in gitignored `data/`; public repo stays 100% generic.

---

## 4. Residual Limitations & Recommended Next Hardening

- **Full-Desktop Observation Needs User TCC Opt-In:** Until `Rivo.app` is enabled in macOS Accessibility and Screen Recording, full desktop UI trees and non-browser screenshots will return `permission_required`.
- **Prompt Injection via Screen Text / Web Pages:** Local 4B/9B models remain susceptible to indirect prompt injection embedded in untrusted web pages or on-screen text. Keeping `filesystem_delete`, `shell_execution`, and external messaging gated outside the LLM mitigates blast radius.
- **No Financial / Messaging Auto-Execution:** Tools for sending emails, chats, form payments, or publishing content are intentionally not registered.
