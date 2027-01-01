# RIVO Browser Automation Architecture

**Modules:** `app/computer/controllers.py` (`BrowserController`), `app/computer/cdp.py`, `app/tools/browser.py`, `app/tools/computer.py`, `app/security/untrusted.py`  
**Tests:** `tests/test_browser.py`, `tests/test_computer_engine.py`

---

## 1. Dual-Backend Strategy (Playwright Preferred, Chrome CDP Zero-Dep Fallback)

- **Preferred backend:** Playwright (optional dependency; automatically used when installed).
- **Zero-dependency fallback:** Chrome DevTools Protocol (`app/computer/cdp.py`) connecting to an isolated browser profile when Playwright is not installed in `.venv`.
- Both backends share the same `BrowserController` contract and isolated browser profile model so user cookies/sessions are never silently scraped.

---

## 2. Semantic Locator & Verification Upgrade (Phase 2)

`BrowserController` supports:
- **Semantic locator resolution (`semantic_locate` / `semantic_snapshot`):** resolves interactive elements by ARIA role + accessible name, label, placeholder, text, test-id, or CSS selector fallback.
- **State-verified actions:**
  - `click`: captures pre/post DOM/URL/accessibility state rather than blindly marking `verified=True` after dispatch (fixing baseline defect D8).
  - `fill`: verifies typed value read-back where supported; `submit=True` always escalates to explicit approval (`external_submit`).
  - `wait_for`: bounded waiting for URL, selector, text, or load state (`browser_wait_for`).
  - `upload_file` (`browser_upload_file`): scoped path validation + mandatory approval for sensitive uploads (`sensitive_upload`).
  - `download_file` (`browser_download_file`): saves downloads into a scoped workspace directory and returns path + SHA-256 digest.
  - Multi-tab management (`browser_tabs`: list, switch, new, close) and screenshot capture (`browser_screenshot`).

---

## 3. Authentication Handoff & Prompt-Injection Defense

- **Auth / CAPTCHA detection (`browser_auth_check`):** detects login forms, 2FA prompts, and CAPTCHA/anti-bot gates, pausing automation via `HandoffController` so the user completes authentication directly without RIVO harvesting credentials or attempting to bypass anti-bot challenges.
- **Untrusted webpage isolation (`app/security/untrusted.py`):**
  - All outputs from `fetch_webpage`, `extract_links`, `browser_navigate`, `browser_search`, and `browser_read_page` strip model control tokens (`<|im_start|>`, `[INST]`, zero-width BiDi overrides, spoofed boundary homoglyphs) and wrap content in per-call random-nonce `<<<EXTERNAL_UNTRUSTED_CONTENT id="...">>>` fences.
  - Reading any webpage sets `turn_tainted=True` in `Orchestrator`, automatically downgrading sensitive local categories (`input_control`, `filesystem_write`, `filesystem_delete`, `app_launch`, `downloads`) from `allow` to `ask` for the rest of the turn.
  - Local SSRF URL guards block navigation to private/link-local/metadata endpoints unless explicitly permitted.
