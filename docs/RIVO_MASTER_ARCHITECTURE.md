# RIVO Master Architecture

**Version:** RIVO Transformation (Phases 0–9 Complete)  
**Target Host:** macOS on Apple Silicon (16 GB unified memory, local-first Ollama runtime)  
**Registered Tools:** 92 (dynamically routed to ≤14 per turn, −83.3% schema payload)  
**Verified Offline Suite:** 223 automated tests passing (`QT_QPA_PLATFORM=offscreen .venv/bin/pytest tests/ -q`)

---

## 1. Architectural Principles

1. **Goal-oriented, verifiable execution.** Every tool call produces a normalized `ActionReceipt` (`app/agent/receipts.py`) distinguishing `attempted`, `executed`, `verified`, and `completed`. Consequential actions without post-condition evidence are marked `unverified` and never silently reported as verified.
2. **Execution-layer security enforcement.** Autonomy modes (`assisted`, `balanced`, `autonomous`), capability escalation (`ALWAYS_APPROVAL_CAPABILITIES`), semantic UI/command-line risk detection, and turn-level untrusted-content taint are enforced in Python (`app/security/permissions.py`) outside the model prompt.
3. **Closed-loop computer use.** Desktop and browser actions pass through `ComputerUseEngine` (`app/computer/engine.py`) following `OBSERVE → GROUND → PRECHECK → ACT → WAIT → OBSERVE AGAIN → VERIFY → RECEIPT → RECOVER`.
4. **API-first over fragile UI clicking.** Official REST APIs with minimum OAuth 2.0 PKCE scopes (`app/integrations/gmail.py`, `app/integrations/calendar.py`) and scoped transactional filesystem tools (`app/fs/*`) take precedence over screen automation.
5. **Local-first privacy.** Private data, SQLite audit DB, OAuth tokens, voiceprints, and personal memory reside outside the repository under `~/.rivo-private` (0700 dirs / 0600 files) via `PrivateVault` (`app/security/vault.py`) and a pre-commit privacy guard (`scripts/privacy_guard.py`).

---

## 2. Layered System Topology

```text
┌─────────────────────────── User Channels ───────────────────────────┐
│  CLI (app/main.py)   PySide6 Desktop UI (app/ui/*)   Voice (app/voice/*)
└───────────────┬──────────────────────┬───────────────────────┬──────┘
                │                      │                       │
                ▼                      ▼                       ▼
     ┌────────────────────────────────────────────────────────────────┐
     │  VoiceSessionCoordinator (app/voice/coordinator.py)            │
     │  11-state FSM · Long-form merge · Addressing · Barge-in ·      │
     │  VoicePersonality · Digest-bound Approval Revision             │
     └──────────────────────────────┬─────────────────────────────────┘
                                    ▼
     ┌────────────────────────────────────────────────────────────────┐
     │  Agent Runtime & Orchestrator (app/agent/*)                    │
     │  Orchestrator · Planner · TaskGraph · SideEffectLedger ·       │
     │  TraceRecorder · Budgets (steps/deadline/tokens/retries) ·     │
     │  ActionReceipt · VerifiedOutcomeMemoryHook                     │
     └───────────────┬───────────────────────────────┬────────────────┘
                     │                               │
                     ▼                               ▼
     ┌──────────────────────────────┐  ┌──────────────────────────────┐
     │ Model Abstraction & Routing  │  │ Centralized Policy Gate      │
     │ ModelProvider/OllamaProvider │  │ PermissionChecker            │
     │ ModelRouter (16 GB aware)    │  │ Capabilities + Previews      │
     │ ToolRouter (92 -> <=14)      │  │ Untrusted Nonce Fencing      │
     └──────────────────────────────┘  │ SecretRedactor               │
                                       └──────────────┬───────────────┘
                                                      │
         ┌────────────────────────┬───────────────────┼──────────────────────┐
         ▼                        ▼                   ▼                      ▼
┌─────────────────┐    ┌───────────────────┐  ┌───────────────┐   ┌──────────────────┐
│ ComputerUseEngine│    │ BrowserController │  │ Integrations  │   │ Workspace & RAG  │
│ Perception/AX/   │    │ Playwright (opt.) │  │ Google OAuth  │   │ FileScope        │
│ OCR/VLM · Native │    │ + Chrome CDP      │  │ Gmail REST v1 │   │ Transactions +   │
│ Swift Bridge ·   │    │ Semantic Locators │  │ Calendar v3   │   │ SHA-256 Rollback │
│ Compatibility    │    │ Upload/Download   │  │ Vault 0600    │   │ PersonalMemory   │
└─────────────────┘    └───────────────────┘  └───────────────┘   └──────────────────┘
```

---

## 3. Core Subsystem Contracts

| Subsystem | Primary Modules | Key Contracts |
| --- | --- | --- |
| Agent Core | `app/agent/orchestrator.py`, `task_runtime.py`, `receipts.py`, `trace.py` | `TaskGraph`, `ActionReceipt`, `TraceRecorder`, `StructuredTaskListOutcome`, completion gate, side-effect ledger |
| Model Layer | `app/llm/provider.py`, `router.py`, `ollama_client.py`, `profiles.py` | `ModelProvider` protocol, `OllamaProvider`, RAM-aware `ModelRouter` |
| Policy & Security | `app/security/permissions.py`, `capabilities.py`, `untrusted.py`, `redactor.py`, `vault.py` | `PermissionDecision`, `action_digest`, `ALWAYS_APPROVAL_CAPABILITIES`, nonce fencing |
| Computer Use | `app/computer/engine.py`, `perception.py`, `controllers.py`, `compatibility.py`, `handoff.py`, `navigation_mode.py`, `command_grammar.py` | `ComputerUseEngine`, `EngineConfig`, `CompatibilityRegistry`, single shared `NavigationController` |
| Integrations | `app/integrations/google_oauth.py`, `credentials.py`, `gmail.py`, `calendar.py`, `http.py`, `app/tools/integrations.py` | PKCE loopback OAuth, 0600 credential store, verified Gmail send & Calendar create |
| Voice | `app/voice/coordinator.py`, `personality.py`, `state_machine.py`, `addressing.py`, `longform.py`, `wake.py` | `VoiceSessionCoordinator`, `VoicePersonality`, generation fencing, approval revision |
| Memory | `app/memory/store.py`, `retriever.py`, `hooks.py`, `app/agent/memory.py` | Schema v2 provenance store, `VerifiedOutcomeMemoryHook`, non-instruction retrieval framing |
| Persistence | `app/storage/database.py` | SQLite tables: `tasks`, `task_steps`, `tool_events` (+ `receipt_json`), `task_checkpoints`, `side_effect_ledger`, `task_traces`, `conversations`, `conversation_messages` |
| Desktop UI | `app/ui/window.py`, `integrations_view.py`, `components.py`, `activity_panel.py`, `tasks_view.py`, `computer_view.py`, `settings_view.py` | Evidence-first cards, structured approval banner with revision box, real Integrations hub |

---

## 4. Document Index

- [RIVO_COMPUTER_USE_ENGINE.md](RIVO_COMPUTER_USE_ENGINE.md)
- [RIVO_AGENT_ORCHESTRATION.md](RIVO_AGENT_ORCHESTRATION.md)
- [RIVO_MODEL_ROUTING.md](RIVO_MODEL_ROUTING.md)
- [RIVO_BROWSER_AUTOMATION.md](RIVO_BROWSER_AUTOMATION.md)
- [RIVO_EMAIL_INTEGRATION.md](RIVO_EMAIL_INTEGRATION.md)
- [RIVO_VOICE_ARCHITECTURE.md](RIVO_VOICE_ARCHITECTURE.md)
- [RIVO_MEMORY_INTEGRATION.md](RIVO_MEMORY_INTEGRATION.md)
- [RIVO_PRODUCT_DESIGN_SYSTEM.md](RIVO_PRODUCT_DESIGN_SYSTEM.md)
- [RIVO_SECURITY_AND_PERMISSIONS.md](RIVO_SECURITY_AND_PERMISSIONS.md)
- [RIVO_PERFORMANCE_REPORT.md](RIVO_PERFORMANCE_REPORT.md)
- [RIVO_BENCHMARK_REPORT.md](RIVO_BENCHMARK_REPORT.md)
- [RIVO_IMPLEMENTATION_LOG.md](RIVO_IMPLEMENTATION_LOG.md)
- [RIVO_KNOWN_LIMITATIONS.md](RIVO_KNOWN_LIMITATIONS.md)
