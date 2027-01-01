# RIVO Security, Autonomy & Permissions

**Modules:** `app/security/permissions.py`, `app/security/capabilities.py`, `app/security/untrusted.py`, `app/security/redactor.py`, `app/security/vault.py`, `app/fs/scope.py`, `scripts/privacy_guard.py`  
**Tests:** `tests/test_agent_core.py`, `tests/test_integrations.py`, `tests/test_privacy_vault.py`, `tests/test_computer_engine.py`

---

## 1. Execution-Layer Policy Enforcement

Security policy is enforced strictly inside Python (`PermissionChecker.check()` called by `ToolRegistry._execute_inner()` before every handler invocation), never delegated to model prompt compliance.

### Three Autonomy Modes

| Mode | Routine Reversible Local Ops | UI Input Control | Destructive / External Send / Submit / Purchase |
| --- | --- | --- | --- |
| **Assisted** (`strict`) | Ask | Ask | Always Ask (fresh explicit approval) |
| **Balanced** (`standard`) | Allow (scoped) | Ask | Always Ask (fresh explicit approval) |
| **Autonomous** (`auto`) | Allow (scoped) | Allow (unless tainted or risky) | **Always Ask** (hard capability boundary) |

`shell_execution` and `system_config` remain hard-denied by default in all modes.

---

## 2. Hard Capabilities & Digest-Bound Previews

`ALWAYS_APPROVAL_CAPABILITIES` (`external_send`, `external_submit`, `purchase`, `destructive`, `sensitive_upload`, `financial`, `credential_access`, `system_config`) **cannot** be bypassed by `autonomous` mode or `trust_tool()`:
- Every tool call computes a deterministic 16-char SHA-256 `action_digest(tool_name, arguments, preview)`.
- For `gmail_send_draft`, `ToolSpec.approval_preview` loads the live draft from Gmail (`to`, `cc`, `bcc`, `subject`, `body`, `attachments`, `account_email`) before asking the user.
- Editing a draft changes the preview and invalidates the previous approval digest.

---

## 3. Closing Command-Line & Semantic UI Bypasses

`detect_semantic_ui_risk()` inspects:
- Direct clicks (`click_on_screen`, `click_element`, `browser_click`) for high-impact English and Arabic labels (`delete`, `send`, `buy`, `pay`, `checkout`, `logout`, `امسح`, `ابعت`, `ادفع`, etc.).
- Keyboard shortcuts (`press_key`, `press_shortcut`) for `Cmd+Q` and `Cmd+Shift+Delete/Backspace`.
- Browser form submits (`browser_fill(submit=True)`).
- Free-form `execute_command_line` lines: parses each non-comment line for risky shortcuts and mutating high-impact labels (fixing baseline defect D3).

---

## 4. Prompt-Injection Isolation & Turn Taint

`app/security/untrusted.py` protects against malicious webpages, OCR text, emails, and calendar invites:
- Strips model template tokens (`<|im_start|>`, `<|tool_call|>`, `[INST]`, `<<SYS>>`), zero-width/BiDi override characters, and homoglyph-spoofed fences.
- Wraps external tool outputs (`fetch_webpage`, `browser_*`, `ocr_screenshot`, `inspect_accessibility_tree`, `gmail_search_threads`, `gmail_read_thread`, `calendar_list_events`) in per-call random-nonce `<<<EXTERNAL_UNTRUSTED_CONTENT id="...">>>` fences.
- Reading untrusted web/email/calendar content sets `turn_tainted=True`, downgrading sensitive local categories (`input_control`, `filesystem_write`, `filesystem_delete`, `app_launch`, `downloads`) from `allow` → `ask`.

---

## 5. Secrets, Vault & Audit Hygiene

- `PrivateVault` isolates personal DB, memory, OAuth tokens (`0600`), voiceprints, and policy under `~/.rivo-private` (`0700`).
- `SecretRedactor` masks registered OAuth tokens, env secrets, PEM keys, Bearer headers, and API keys before writing SQLite `tool_events`, `task_traces`, UI feeds, or memory records.
- `FileScope` enforces scoped directory permissions and blocks credentials/private keys/sensitive app data by default.
- Pre-commit Git hook (`scripts/privacy_guard.py`) blocks accidental commits containing secret patterns or personal data.
