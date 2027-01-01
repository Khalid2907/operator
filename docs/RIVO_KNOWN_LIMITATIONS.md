# RIVO Known Limitations & Honest Readiness Notes

This document records verified gaps, environment dependencies, and operational boundaries so RIVO's capabilities are never overstated.

---

## 1. Environment & Credential Prerequisites

1. **Live Gmail & Google Calendar OAuth:**
   - RIVO ships a complete OAuth 2.0 PKCE loopback client and REST v1/v3 connectors (`app/integrations/`), fully verified against a deterministic fake Google HTTP server + real local loopback socket (`tests/test_integrations.py`, `tests/test_final_acceptance.py`).
   - Live connection to a personal Gmail/Calendar account requires the user to configure their own Google Cloud OAuth "Desktop app" client via `RIVO_GOOGLE_CLIENT_ID` (and optional `RIVO_GOOGLE_CLIENT_SECRET`) and complete browser consent interactively. No OAuth credentials are bundled in this repository.
2. **Playwright Optional Dependency:**
   - `playwright` is **not** installed in the default `.venv`. `BrowserController` prefers Playwright automatically when installed and falls back to Chrome CDP (`app/computer/cdp.py`). Some rich Playwright-specific locator/download conveniences have a narrower surface under CDP fallback.
3. **macOS TCC Privacy Grants:**
   - Live desktop automation requires the user to explicitly grant macOS **Accessibility**, **Screen Recording**, and **Automation (System Events)** permissions to Rivo/Terminal in System Settings. Automated CI/offscreen test runs cannot exercise OS-level CGEvent injection without those grants, so desktop engine tests use deterministic fake backends.

---

## 2. Model & Hardware Constraints (Apple Silicon 16 GB)

- **Small local reasoning ceilings:** `qwen3.5:4b` (default 4.0 GB resident model) executes routed tool calls reliably, but very complex 10+ step open-ended goals may require switching to `qwen3.5:9b` (7.6 GB) or plugging an optional cloud `ModelProvider` into `app/llm/provider.py`.
- **`deepseek-coder-v2:latest`:** empirically scored 2/4 in `docs/benchmarks/model_benchmark.json` (HTTP 400 on native Ollama tool calling) and is intentionally excluded from automatic tool routing.
- **No concurrent multi-large-model residency:** `ModelRouter` avoids loading multiple 7–9 GB models simultaneously to prevent memory pressure on 16 GB unified memory.

---

## 3. Security & Credential Storage Notes

- **Token storage at rest:** OAuth tokens are persisted in `~/.rivo-private/integrations/google.json` with `0700` parent directory and `0600` owner-only file permissions plus `SecretRedactor` registration. Native macOS Keychain encryption is not yet wired as the default backend (no extra `keyring` dependency added per ADR-007); anyone with access to the unlocked macOS user session can read `0600` files.
- **Web anti-bot & authentication gates:** RIVO intentionally pauses for human takeover (`HandoffController`) when encountering login forms, 2FA, or CAPTCHAs; it never harvests credentials or attempts to bypass anti-bot protections.

---

## 4. Feature Scope Boundaries

- **Additional communication connectors:** Google Contacts and Slack are explicitly marked **Unavailable / Planned** in `IntegrationsView` and are not implemented yet.
- **Cloud Realtime Speech-to-Speech:** Voice uses a local-first chained pipeline coordinated by `VoiceSessionCoordinator` (Apple Speech / warm LocalWhisper + macOS TTS) rather than a hosted OpenAI Realtime WebRTC session.
- **Live voice end-to-end audio hardware:** Live microphone capture and speaker output depend on macOS CoreAudio permissions and hardware; deterministic voice tests validate chunk merging, generation fencing, addressing, barge-in, narration policy, and approval revision without requiring a live microphone during pytest.
- **UI verification mode:** Desktop UI tests execute under `QT_QPA_PLATFORM=offscreen`; native macOS window-manager focus/global hotkeys require interactive manual verification on desktop.
- **Pre-existing uncommitted working-tree doc moves:** Root legacy audit markdown files and `requirements.txt` had been moved into `docs/` prior to Phase 0; per the audit baseline policy, those pre-existing user workspace changes were left untouched outside the transformation commits.
