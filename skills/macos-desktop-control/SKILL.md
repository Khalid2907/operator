---
name: macos-desktop-control
description: Control real macOS apps (Discord, Chrome, Safari, Notes, Calculator) using AX -> OCR -> human handoff.
---

# macOS Desktop Control Playbook

Follow this order whenever controlling a real app on macOS:

1. **Check & focus the real app**:
   - Call `focus_window(app_name="<App>")` first (e.g., `"Discord"`, `"Google Chrome"`, `"Safari"`, `"Notes"`, `"Calculator"`).
   - Never open headless `browser_navigate` for desktop apps or logged-in accounts.
2. **Observe before clicking**:
   - Call `inspect_accessibility_tree(app_name="<App>")` (works on native apps AND Chromium/Electron apps via `AXManualAccessibility`).
   - If an element is not in the AX tree, call `capture_screen` and `click_on_screen(target="<Visible Label>", app_name="<App>")` which automatically falls back to Retina-scaled Apple Vision OCR.
3. **Typing safely**:
   - In chat apps (Discord, WhatsApp, Slack, Messages), pass `multiline_safe=True` to `type_text` so newlines use `Shift+Return` instead of accidentally sending half a message.
   - Pressing `Send`, `Delete`, `Buy`, `Pay`, or `Cmd+Q` always requires explicit user approval.
4. **Password / Login / 2FA**:
   - Never invent or type credentials. Immediately call `request_human_handoff(reason="...")` and wait for the user to hand control back.
5. **Verify**:
   - After an action, check `get_active_window` or `inspect_accessibility_tree` before reporting completion.
