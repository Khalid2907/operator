# RIVO Reference Research — Evidence-Bounded Review

**Audit date:** 2027-01-01  
**Baseline:** `77fb62b`  
**Rule:** only claim what exists in the local `references/` directories or in explicitly cited public documentation.
No reference repository was modified.

---

## 1. Local Reference Inventory (verified on disk)

| Directory | Project | License | Stack | Notes |
| --- | --- | --- | --- | --- |
| `references/freefall-main` | Freefall | MIT | Swift/AppKit + Python backend | macOS voice + screen computer-use companion, SkyDive-style |
| `references/openclaw-main` | OpenClaw | MIT | TypeScript/Node gateway monorepo | Local-first assistant platform, agent loop hardening |
| `references/OpenUltron-main` | OpenUltron | Apache-2.0 | Python (FastAPI, Ollama/MLX) + Tauri/React + Rust | OpenJarvis fork, connectors, traces, agents |

### Discrepancy with the project brief

The brief named **SkyDive, OpenJarvis, Skyvern, and browser-use** as references. At audit time, **none of those
four exists as a standalone local directory** under `references/`. Only the three repositories above are present.
`OpenUltron-main` is a fork of OpenJarvis and contains some patterns attributable to that lineage; we do not
fabricate separate analysis for absent repositories. External research below is cited from official public docs
and is explicitly separate from local source findings.

Existing Rivo docs already summarize prior reference adoption in
`docs/research/REFERENCES_ANALYSIS.md`; this document is the fresh baseline audit for the transformation program.

---

## 2. Freefall (`references/freefall-main`, MIT)

### Source patterns confirmed

- **Live session brain & tool surface** — `src/freefall/live/agent.py` wires mic PCM + screen frames to a realtime
  backend whose function calls become Freefall line commands (`act/find/check/say/task`), with safety gating and
  planner delegation. Relevant to Rivo's LiveVoiceSession and goal loop.
- **Server session and task orchestration** — `src/freefall/server/session.py` (~1300+ lines) contains task list
  state, request/permission resolution, mode validation (`validate_mode`, `scripted_ok`), transcription and
  planning concurrency guards (`turn_busy`, `planning_busy`), and guarded tool execution.
- **Command grammar & decision/grounding layers** — `src/freefall/commands.py`, `src/freefall/decide/*`,
  `src/freefall/point`, `src/freefall/act`, `src/freefall/capture`, `src/freefall/elements.py`.
- **Safety** — `src/freefall/safety/`.
- **Benchmark discipline** — `BENCHMARKS.md` explicitly separates real-model runs from simulator/stub runs and
  documents harness interference exclusions. Rivo's benchmark reports must meet the same honesty bar.

### Patterns adopted / to adopt

- Explicit concurrency ownership (one audio turn / one plan at a time) and session-level permission request
  resolution rather than ad-hoc flags.
- Keep command grammar deterministic, but **never** return `ok: true` for an action that did not execute
  (Rivo's current `copy` stub violates this; Freefall's result helpers distinguish failures).
- Mode semantics (dry-run/guide/background/drive) must gate at the single executor choke point, including
  command-line strings.
- Benchmarks must label real vs simulated runs and retain raw logs.

### Not copied

- Swift realtime streaming client internals / 4 fps video transport (platform-specific, outside this phase).
- Any code copied verbatim; patterns are re-implemented in Rivo's Python architecture.

---

## 3. OpenClaw (`references/openclaw-main`, MIT)

### Source patterns confirmed

- **Agent loop decomposition** under `packages/agent-core/src/`: `agent-loop.ts`, `dispatch-call.ts`,
  `tool-batch-completion.ts`, `tool-call-outcome.ts`, `tool-interruption.ts`, `turn-interruption.ts`,
  `turn-taint.ts`, `repetition-guard.ts`, `stream-steering.ts`, `pending-message-queue.ts`, `reasoning.ts`.
- **Outcome normalization** — `tool-call-outcome.ts` distinguishes immediate error/preparation/argument failures
  from executed outcomes and completed/unstarted tool calls.
- **Turn taint** — `turn-taint.ts` derives taint from message provenance rather than a single boolean flag on
  one tool; unresolved recall is treated carefully.
- **Batched tool execution & completion** — `tool-batch-completion.ts`, `tool-execution-context.ts`.
- **Interruption / steering plumbing** — `tool-interruption.ts`, `turn-interruption.ts`, `stream-steering.ts`.
- Browser-related tooling appears under `extensions/browser`, `docs/tools/browser`, and `ui/src/components/browser`,
  plus security/external-content handling in `src/security/`.

### Patterns adopted / to adopt

- Typed action outcomes with explicit `executed`, `ok`, `verified`, `error_type`, and `evidence` — Rivo's
  registry returns dicts today and needs a consistent result contract.
- Turn taint should include all untrusted content sources (web, browser DOM, OCR/AX screen content when
  externally controlled), not just web-fetch tools. Careful: tainting every screen observation would force
  approvals constantly; design per-source provenance so local app UI observations can be fenced while web pages
  are tainted.
- Interruptibility is first-class: pending tool call completion, cancellation races, and interleaved user
  steering must be modeled, not handled only between loop steps.

### Not copied

- Multi-channel gateway, plugin platform, TypeScript runtime, channel delivery. Out of scope.

---

## 4. OpenUltron (`references/OpenUltron-main`, Apache-2.0)

### Source patterns confirmed

- **Connectors & OAuth** — `src/ultron/connectors/oauth.py` defines `OAuthProvider`, client credential storage,
  auth URL building, token load/save/refresh/delete, loopback callback HTTP server (`run_oauth_flow`).
  `google_auth.py` provides `call_with_refresh`. `gmail.py` implements Gmail REST sync (list/get messages/threads,
  HTML-to-text parsing, retry/backoff, batching) against stored OAuth tokens.
- **Trace collector & store** — `src/ultron/traces/collector.py` wraps agent runs and records trace steps
  (inference/tool/memory events) persisted via `TraceStore`; full message history and tool args/results captured.
- **Agent implementations** — `src/ultron/agents/` includes `orchestrator.py`, `loop_guard.py`, `executor.py`,
  `native_react.py`, `tool_resolver.py`, `operative.py`, etc.
- **Engine abstraction** — `src/ultron/engine/` has `ollama.py`, `cloud.py`, `openai_compat_engines.py`, `multi.py`,
  etc., showing a provider abstraction over multiple backends.
- **Coding/sandbox/learning/recipes** — broader product surface; only selectively relevant.

### Patterns adopted / to adopt

- OAuth flow structure with local loopback callback + CSRF `state` + PKCE, refresh-token handling, and
  **minimal scopes per capability** (do not copy `GOOGLE_ALL_SCOPES`; Rivo must request Gmail read + compose only
  by default and calendar optional).
- Connector methods isolated at module/HTTP boundary so they can be mocked deterministically without network.
- Trace model spanning run → steps → tool calls with redacted inputs/outputs and verification evidence.
- Provider interface that can wrap Ollama and future providers; Rivo will keep Ollama default and add a thin
  contract rather than importing a heavy engine stack.

### Not copied

- Apache-2.0 source files are not copied; Rivo implements its own Python modules with attribution in docs.
- Broad connector suite, Tauri UI, Rust bridge, recipes marketplace.

---

## 5. External Official Documentation (checked for current constraints)

These are public documentation findings, not local reference repositories:

1. **OpenAI computer-use tool docs** (`developers.openai.com/api/docs/guides/tools-computer-use`) — current
   computer tool exposes mouse/keyboard actions via structured model calls; the harness remains responsible for
   screenshots/state, action loop, and environment safety. Supports Rivo's plan: model proposes action, local
   runtime observes/acts/verifies.
2. **Playwright Python locators** (`playwright.dev/python/docs/locators`) — recommends resilient user-facing
   locators (`get_by_role`, `get_by_label`, etc.) over brittle CSS/XPath, and locators re-resolve before each
   action to survive re-renders. Rivo should layer role/label/test-id/text locators above CSS and use DOM/AX
   snapshots before visual fallback.
3. **Gmail API scopes** (`developers.google.com/workspace/gmail/api/auth/scopes`) — choose narrowest scopes;
   `gmail.readonly` for reading, `gmail.compose` for drafts/sending (manage drafts and send), avoid full `mail`
   scope. Rivo's default Gmail integration will request `gmail.readonly` + `gmail.compose` only, with explicit
   consent screen metadata and local token storage.
4. **Ollama API** (`docs.ollama.com/api/tags`, `/api/chat`) — model inventory and chat/tool calls are available
   locally; capabilities vary by installed model. Rivo's routing must verify installed models and avoid
   assuming tool support or relying on model names alone; keep benchmarked fallback behavior.

No claims are made here about Skyvern/browser-use source patterns because those repositories were not present
locally and were not reviewed. If they are added later, a dedicated review can be appended.

---

## 6. Synthesis: What to Borrow, What to Build

| Need | Evidence source | Decision for Rivo |
| --- | --- | --- |
| Closed-loop computer use with verification | Freefall session/task discipline; OpenAI computer-use docs | Build `ComputerUseEngine`: observe→ground→precheck→act→wait→verify→recover, with evidence receipts |
| Mode/handoff gating at single choke point | Freefall modes | Route **all** desktop/command execution through handoff + navigation gate, including command lines |
| Structured action outcomes and interruption | OpenClaw outcome/interruption modules | Normalize tool result contract; add cancellation checks and explicit `executed`/`verified` |
| Provenance-aware untrusted content | OpenClaw turn-taint | Extend fencing/taint to browser DOM results and screen/AX content where appropriate |
| Gmail OAuth without heavy SDK | OpenUltron connectors + Gmail scope docs | Standard-library + `requests` OAuth PKCE loopback flow, minimal scopes, vault token storage, mockable HTTP |
| Provider-neutral model layer | OpenUltron engine abstraction + Ollama docs | `ModelProvider` protocol, capability-aware routing, Ollama adapter; no hard-coded `isinstance` in orchestrator |
| Trace & benchmark honesty | OpenUltron TraceCollector; Freefall BENCHMARKS.md | Persistent execution trace + benchmark reports distinguishing live vs mock runs |

**Reference research status:** complete for locally available references; missing references explicitly recorded.
