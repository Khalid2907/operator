# RIVO Technology Decisions (Architecture Decision Records)

**Baseline:** `77fb62b`  
**Date:** 2027-01-01  
**Status:** Accepted for transformation program

Each decision records context, decision, alternatives, consequences. Decisions favor local-first,
no unjustified heavy dependencies, honest verification, and compatibility with existing Rivo code/tests.

---

## ADR-001 — Closed-loop ComputerUseEngine over direct tool calls

**Context:** Current computer tools dispatch actions without guaranteeing observation/verification;
`BrowserController.click` returns `verified: True` unconditionally and the orchestrator treats `ok` as success.  
**Decision:** Introduce `app/computer/engine.py` (`ComputerUseEngine`) as the canonical action runner for
click/type/key/open/focus/browser mutating actions. Every action executes observe → ground → precheck → act →
wait/observe → verify → receipt; exposes recovery and integrates handoff/navigation. Existing tool handlers
delegate to engine where feasible; result includes `verified`, `evidence`, `before`/`after` observation metadata.  
**Alternatives:** Rewrite all tools as one monolith (high risk); rely on model self-verification (rejected:
untrusted); require Playwright for all automation (not installed).  
**Consequences:** Slight extra observation latency; much stronger correctness and testability. Non-observable
actions must explicitly declare verification limits rather than return verified=True.

## ADR-002 — Capability/effect risk metadata + single execution gate

**Context:** `PermissionChecker` checks tool names + a few arg regexes; `execute_command_line` bypasses semantic
checks; integrations introduce new side effects.  
**Decision:** Extend `ToolSpec` with optional `capabilities`/`effect_preview` metadata and centralize risk in
`PermissionChecker`:
- risk from capability set + autonomy policy + turn taint + semantic content inspection;
- structured approval previews (`ApprovalRequest` dict with summary, recipient/subject/body, digest);
- command lines parsed and checked action-by-action via the same semantic classifier;
- hard rules: external send/submit/purchase/destructive/sensitive upload always require explicit approval,
  even in autonomous mode/session-trusted;
- handoff + navigation gating enforced for command-line mutating actions too;
- approvals bound to action digest; content edits invalidate approval.
**Alternatives:** OS-level sandbox only (doesn't stop UI/email send); permission prompts only at model layer
(rejected).  
**Consequences:** Update tool registration and approval UI; more explicit previews; tests for bypass attempts.

## ADR-003 — Standard ActionReceipt & verification evidence

**Context:** Tool results are heterogeneous dicts; UI shows `verified` inconsistently; `all_verified` lies.  
**Decision:** Define `ActionReceipt` dataclass/schema in `app/agent/result.py` (or `app/tools/result.py`) with:
`tool`, `ok`, `executed`, `verified`, `evidence`, `error_type`, `risk_level`, `decision`, `approval_id/digest`,
`duration_ms`, `before`/`after` observation ids, `recovery_hint`. Registry normalizes tool results into this
shape while retaining legacy keys; trace recorder persists redacted receipts. Final answer emits
`verification_summary` with counts of verified/unverified/failed consequential actions; `all_verified` means all
**consequential** attempted actions have verified evidence (not "no failures").  
**Alternatives:** Keep ad-hoc bools (rejected: root cause of false success).  
**Consequences:** More honest statuses (`partial`, `blocked`, `completed`); existing tests expecting keys still
work if keys preserved.

## ADR-004 — Durable TaskGraph runtime with SQLite persistence

**Context:** Plan steps/dependencies are prompt decoration; checkpointing is shallow text; retries/budgets absent.  
**Decision:** Add task graph structures (`app/agent/task_runtime.py`) and SQLite tables (`task_steps`,
`action_receipts` or extend tool_events, `side_effect_ledger`, `task_traces`) with dependency validation,
cycle detection, statuses (`pending/ready/in_progress/verified/completed/failed/blocked/skipped`), per-step
retry/attempt counts, deadline/token budgets, cancellation, idempotency keys, and resume. Orchestrator
initializes a plan graph when planner used and enforces completion gate; exposes similar prompt behavior.
**Alternatives:** JSON files only (less queryable/transactional); Celery/queue (overkill, new deps).  
**Consequences:** Added DB migrations must be additive; resume semantics clearer; budget/partial answers
become first-class.

## ADR-005 — Thin provider abstraction, Ollama first

**Context:** Orchestrator `isinstance(client, OllamaClient)` couples model routing/profile options to one
client.  
**Decision:** Add `app/llm/provider.py` protocol `ModelProvider` (`model`, `chat_messages`, capabilities,
optional streaming/metrics) and `OllamaProvider` adapter; keep `OllamaClient` API for compatibility. Router
advertises capability requirements (tools/vision/context) and falls back to installed verified models; no
assumption that a model name implies tools.  
**Alternatives:** Adopt LiteLLM/LangChain (heavy dependencies, unnecessary for local Ollama-only runtime now);
skip abstraction (blocks model-agnostic goal).  
**Consequences:** Small adapter overhead; easier tests with fake providers; future cloud/local providers plug in
without touching orchestrator.

## ADR-006 — Browser: Playwright optional, CDP fallback, semantic layer above both

**Context:** Playwright absent locally; CDP fallback exists but thin; brief prefers Playwright foundation.  
**Decision:** Keep Playwright as preferred backend when installed (optional dependency documented in
requirements-optional / docs), Chrome CDP as zero-download fallback. Implement shared semantic layer in
`BrowserController` + `app/computer/browser_v2.py` (or extend controller) using role/label/test-id/text/CSS
locator strategies, accessibility/DOM snapshots, wait helpers, upload, download saving, tabs, observed-change
verification. Maintain SSRF URL guard and isolated ephemeral profiles. Do not add Playwright to required deps.  
**Alternatives:** Require Playwright download (violates zero-heavy-runtime & no network assumption); CDP only
(less reliable where Playwright available).  
**Consequences:** CDP feature subset documented as limitation; tests use a local fake browser/page object and
local HTTP server or stubs.

## ADR-007 — Gmail OAuth using stdlib + `requests`, minimal scopes, vault token store

**Context:** `google-auth`/API client not installed; address requirement Gmail first, minimum scopes, protect
credentials, approval before send.  
**Decision:** Implement `app/integrations/google_oauth.py` and `app/integrations/gmail.py` with Authorization Code
+ PKCE + loopback redirect, `state` validation, offline access, refresh handling, injectable HTTP transport.
Scopes default: `https://www.googleapis.com/auth/gmail.readonly` and
`https://www.googleapis.com/auth/gmail.compose` (draft + send), optional Calendar `calendar.events` only when
user enables Calendar. Load OAuth client JSON from env path or `~/.rivo-private/google_oauth_client.json` (0600);
store tokens at `~/.rivo-private/integrations/google_tokens.json` (0600, atomic write, directory 0700).
Tools register read/draft as low/medium risk; `gmail_send_draft` always approval_required + capability
`external_send`; send verification fetches sent message/draft state before reporting verified. Mock HTTP tests
cover full lifecycle; live OAuth requires user's own Google Cloud desktop client.  
**Alternatives:** IMAP with app password (less aligned with Gmail API and scopes); heavy google SDKs (unneeded);
browser automation of Gmail (fragile, violates integration preference).  
**Consequences:** User must create/configure a Google Cloud OAuth desktop client; documented clearly. No fake
"sent" without message id + verification.

## ADR-008 — Calendar via same Google auth, optional scope

**Context:** Brief lists Calendar etc. after Gmail; minimal scopes principle.  
**Decision:** Implement optional `app/integrations/calendar.py` using same token store with explicit scope
expansion request (`calendar.events` or `calendar.readonly` + events), tools list events (read) and create event
(approval_required external write, verified by re-fetch). Do not request calendar scope in default Gmail connect;
connection status exposes incremental authorization.  
**Consequences:** Additional consent needed; mock tests cover; live limitation documented.

## ADR-009 — Voice: coordinator over existing pipeline, add personality + progress modes

**Context:** Voice pieces are strong but split; need state integrity, barge-in, long/truncated merge, Arabic/English,
personality, progress without click narration.  
**Decision:** Add `app/voice/coordinator.py` encapsulating a single-turn lifecycle over existing `VoiceStateMachine`,
`AddressingEngine`, `LiveVoiceSession`, ASR/TTS adapters, orchestrator callback and barge-in cancellation;
use `longform.merge_chunk_transcripts` for multi-chunk transcripts; add `app/voice/personality.py` with persisted
config (tone/verbosity/progress style) applied to `PersonalVoiceEngine`/TTS text; progress events only at
milestones (plan ready, step verified, approval needed, done), never per mouse click. Keep existing window wiring
working; wire coordinator options where feasible and test state transitions deterministically.  
**Alternatives:** Rewrite voice stack (high regression risk); keep ad-hoc window logic (races).  
**Consequences:** Incremental, testable coordination; UI settings additions.

## ADR-010 — Memory writes only from verified outcomes, with provenance

**Context:** Memory store already rich; new runtime must feed procedural/episodic learning safely.  
**Decision:** Add hooks in task finalization: on completed/verified outcomes, optionally store compact episode
summary + workflow recipe using existing `PersonalMemoryStore`/quality checks and secret filtering; never store
raw tool payloads, credentials, email bodies, or unverified claims. Respect opt-out and user deletion. Retrieval
at task start already exists; ensure retrieved memories are formatted with provenance and not treated as
instructions.  
**Alternatives:** Store full traces (privacy risk); skip memory integration (brief explicitly asks).  
**Consequences:** Slight post-task overhead; tests for secret filtering/opt-out.

## ADR-011 — UI: real backend state, evidence-first, integration controls

**Context:** UI exists but lacks integration management and evidence fidelity; approval banner shows raw JSON.  
**Decision:** Keep PySide6 structure; add functional Integrations section/panel (Gmail/Calendar connection status,
scopes, connect/refresh/disconnect controls with honest states), enhance approval banner for structured previews
(recipient, subject, body, risk rationale) and bind approvals to digest; tasks/computer views show receipts,
verification evidence, partial/blocked statuses. No dead controls: buttons invoke real runtime APIs or disabled
with reason. Offscreen tests assert wiring/state rendering.  
**Alternatives:** Web UI rewrite (out of scope, high risk).  
**Consequences:** More UI code/tests; user-facing honesty improved.

## ADR-012 — Performance & benchmarks reproducible, labeled mock vs live

**Context:** Prior benchmark docs/results exist; transformation needs measured evidence.  
**Decision:** Add `scripts/benchmark_transformation.py` (or tests/bench helpers) measuring routing schema reduction,
engine observe/verify loop with fixture backend, memory retrieval latency, import time, trace/DB overhead, and
Gmail mocked workflow latency; record outputs in `RIVO_PERFORMANCE_REPORT.md` / `RIVO_BENCHMARK_REPORT.md`.
Never present simulated measurements as live desktop/model results; live Ollama smoke tests optional and labeled.  
**Consequences:** Honest performance claims; reproducible checks.

## ADR-013 — Release docs as first-class deliverables under `docs/`

**Context:** User requires 14 named deliverables in addition to 5 audit docs; existing docs were moved to `docs/`
by user prior to this task.  
**Decision:** Write required docs under `docs/` with exact requested filenames, linked from audit docs and
README. Keep them consistent with implemented behavior and limitations; update README counts and claims.
Pre-existing dirty doc moves remain untouched/unstaged.  
**Consequences:** Easy navigation; honest release readiness statement.

## Dependency Decisions Summary

| Dependency | Decision | Reason |
| --- | --- | --- |
| `requests` | Already used / keep | OAuth token exchange + Google REST APIs, no SDK needed |
| `playwright` | Optional, not required | Prefer when present; Chrome CDP fallback works without download |
| `google-auth`, `googleapiclient` | Do **not** add | Heavy; OAuth/REST straightforward via requests + stdlib PKCE |
| `cryptography` / `keyring` | Optional only if already available; default vault 0600 + Keychain-friendly design | No new required dependency; document token-at-rest limitation |
| New async/web frameworks | Reject | Local-first lightweight constraint |
| SQLite | Existing, extend additively | No external DB |
| Native Swift | Existing, extend only if needed | Preserve build simplicity; command copy via native/screencapture if feasible |

---

## Decision Review Triggers

Revisit ADR-006 (browser) if Playwright becomes a required install; revisit ADR-007 if user wants hosted OAuth
client onboarding; revisit ADR-001 if native app APIs/AppleScript connectors become first-class per-app adapters;
revisit ADR-009 if streaming realtime voice is added.
