# RIVO Transformation Roadmap — Phased Engineering Plan

**Baseline:** `77fb62b`  
**Date:** 2027-01-01  
**Method:** audit-first, checkpoint per phase, preserve existing tests/features, honest limitations.  
**Complexity scale:** S = ≤1 focused day, M = 2–4 days, L = 1–2 weeks, XL = >2 weeks (solo senior engineer equivalent;
actual agent implementation compressed but estimates communicate architectural effort).

---

## Critical Path Summary

1. Make execution **honest and safe** (verification receipts + single policy gate + bug fixes).
2. Make computer use **closed-loop** (observe → act → verify → recover, handoff/navigation integrated).
3. Add **verified Gmail** integration with OAuth PKCE, draft/revise/send approval flow.
4. Make complex tasks **durable** (task graph, dependencies, budgets, idempotency, resume).
5. Upgrade **browser/foundation** supporting the workflows; then voice coordination, memory integration, UI,
   performance, release acceptance.

---

## Phase 0 — Audit & Baseline (completed before implementation)

**Deliverables:** `RIVO_SYSTEM_AUDIT.md`, `RIVO_REFERENCE_RESEARCH.md`, `RIVO_ARCHITECTURE_ASSESSMENT.md`,
`RIVO_TECHNOLOGY_DECISIONS.md`, `RIVO_TRANSFORMATION_ROADMAP.md`; git checkpoint commit containing only these
audit documents (pre-existing doc moves untouched).  
**Complexity:** M.  
**Exit criteria:** five critical weaknesses documented with code evidence; baseline tests/green count recorded;
reference discrepancy documented; no product code changed yet.

---

## Phase 1 — Agent Core: safe, honest, verifiable execution foundation

**Goal:** eliminate false-success and policy bypass before expanding capability.  
**Work items:**
- Fix D1 (`import json`), D2 (single shared `NavigationController`), D4 (`copy` honest behavior or real backend),
  D14 docs later.
- Add normalized action result/receipt contract with `executed`, `verified`, `evidence`, `risk_level`, `decision`,
  `error_type`, `approval_digest`; preserve legacy keys.
- Replace `all_verified = failed_actions == 0` with consequential-action verification summary; introduce explicit
  final statuses (`completed`, `partial`, `blocked`, `cancelled`, `max_steps`, `budget_exhausted`). Do not mark
  consequential action verified unless verifier/evidence says so.
- Extend `PermissionChecker`: capabilities, semantic risk inspection for `execute_command_line` parsed actions,
  command-line handoff/navigation gate, structured approval/preview + digest, mandatory approval for
  send/submit/purchase/destructive/sensitive upload; tests for bypass attempts.
- Add `ModelProvider` protocol + `OllamaProvider` adapter; refactor orchestrator `isinstance` coupling to
  provider capability interface with backward compatibility.
- Add `TraceRecorder` + trace/event schema (redacted) persisted/inspectable; run budget (deadline/token/steps).
- Tests for all above; full suite green.

**Complexity:** L (core correctness refactor).  
**Exit criteria:** no fake verified; bypass tests fail safe; command-line risk/handoff enforced; provider-neutral
orchestrator works with fake provider test; all existing + new tests pass; checkpoint commit.

---

## Phase 2 — Computer Use Engine (highest capability priority)

**Goal:** reliable closed-loop desktop/browser-adjacent control with recovery and sessions.  
**Work items:**
- `ComputerUseEngine`: observation hierarchy (structured API → AX tree → browser DOM if applicable → screenshot
  OCR/VLM), element table/re-verification, action precheck, dispatch through gate, bounded wait, post-observation,
  postcondition verification, receipt, bounded recovery strategies.
- Improve `PerceptionEngine.ground_target`: OCR/AX fallback with real coordinates; VLM JSON coordinate parsing
  when it returns usable coordinates, never fake found; clear fallback failure evidence.
- Fix command grammar `copy` (implement screenshot region → clipboard via native/macOS tool with honest failure) and
  verify/document `point/hold` behavior; add grammar tests; add handoff/navigation gating for all mutating verbs.
- Compatibility registry (`app/computer/compatibility.py`) for tested apps/workflows (Finder, Safari/Chrome,
  VS Code, Terminal, Mail, Calendar, docs, sheets, dialogs, Settings) with capability notes/fallbacks; engine
  consults for hints/known caveats. Include real read-only probes where environment permits; never claim untested.
- Integrate engine with existing computer tools (`click_on_screen`, `click_element`, `type_text`, `press_key`,
  `focus_window`, browser actions, `execute_command_line`); preserve tool names/schemas.
- Session controls pause/resume/cancel/takeover between steps and during waits; tests with fake desktop/native
  backend and fixture screenshots/AX trees; add real read-only smoke test script guarded for macOS permissions.

**Complexity:** XL (core capability).  
**Exit criteria:** engine tests prove no verified=True without observed change/readback; recovery works on
transient failure; stale `#N` rejected/re-read; handoff/navigation honored; compatibility registry honest; existing
computer tests updated/passing; checkpoint commit.

---

## Phase 3 — Integrations: Gmail first, Calendar optional

**Goal:** real email workflow with OAuth, approval, revision, verified send; optional calendar.  
**Work items:**
- `app/integrations/credentials.py` / `google_oauth.py`: PKCE + loopback flow, state validation, token store in
  vault 0600, refresh, revoke/disconnect, status; injectable HTTP; no secrets in logs.
- `gmail.py`: search threads, read thread/parse MIME/body+headers, create reply draft, update draft, send draft,
  verify send via message fetch; scope set `gmail.readonly` + `gmail.compose`; errors classified.
- Tools: `gmail_status`, `gmail_connect` (returns auth URL/instructions; callback handled by CLI/UI helper),
  `gmail_search_threads`, `gmail_read_thread`, `gmail_create_reply_draft`, `gmail_update_draft`,
  `gmail_send_draft` (always requires approval with structured preview; digest binding; verifies before verified),
  disconnect; register in runtime and router domains; mock HTTP tests for full lifecycle and failure paths.
- Voice/UI-facing approval preview object: recipients, subject, body, thread context, risk reason, draft id.
- Optional `calendar.py`: list events; create event requires approval and verification; scope expansion explicit.
- Acceptance scenario fixture/test: find client email, read thread, inspect project folder, draft reply, show
  preview, revise via redirect/voice, re-preview, approve, send, verify, report done/remaining (using fake Gmail
  service locally; document live OAuth prerequisites).

**Complexity:** L (Gmail) + M (Calendar).  
**Exit criteria:** full mocked lifecycle tests pass; send never reports verified without confirmation fetch;
tokens 0600, tests assert redaction/no token leakage; UI preview uses real draft data; checkpoint commit.

---

## Phase 4 — Complex Tasks & Durable Runtime

**Goal:** long multi-step work that survives failure/resume and enforces dependencies/budgets.  
**Work items:**
- Task graph model + SQLite tables (`task_steps`, receipts/traces, side_effect_ledger) with additive migration.
- Plan graph from planner (dependencies validated/cycle rejected); orchestrator tracks active step, evidence,
  dependency readiness; completion gate requires required steps verified/completed; partial/blocked honest reports.
- Budgets: wall-clock deadline, token budget, per-tool call/retry cap; cancellation checks; resumable checkpoints
  include graph state, receipts, session snapshot, idempotency keys.
- Idempotency/side-effect ledger prevents duplicate Gmail sends/file moves on resume; unknown outcomes verify
  before retry.
- Structured task-list results API while preserving string report compatibility.
- Tests: dependency ordering/cycle, verification gate prevents completion, budget exhausted partial status,
  resume doesn't duplicate side effect, multi-task outcomes.

**Complexity:** L.  
**Exit criteria:** durable graph/resume tests pass; no duplicate external action on resume; full suite green.

---

## Phase 5 — Voice Architecture Upgrade

**Goal:** natural, interruptible, bilingual voice session over the new runtime.  
**Work items:**
- `VoiceSessionCoordinator` around state machine/addressing/live session/ASR/TTS/orchestrator: single active
  generation, wake/addressing, long/truncated multi-chunk transcript merge (`longform`), silence handling,
  barge-in cancellation of TTS + agent, state transitions; Arabic/English/code-switch tests.
- Progress narration policy: milestones only (plan ready, verification progress groups, approval request,
  completion), never narrate each mouse click; interruptible; configurable verbosity/tone/personality
  (`app/voice/personality.py`, persisted in vault/voice prefs, applied in TTS text).
- Voice revision of pending approval: match "make it shorter / change tone / add X" against active draft preview,
  update draft, invalidate old approval digest, re-preview, wait for explicit yes/send; explicit no/cancel aborts.
- Wire settings and UI toggles to real coordinator/personality; keep existing window behavior compatible.

**Complexity:** L.  
**Exit criteria:** coordinator tests cover barge-in, stale generation rejection, long command merge, approval
revision invalidating digest, milestone-only narration, personality config persistence; existing voice tests pass.

---

## Phase 6 — Memory Integration

**Goal:** memory that improves personalization and workflows without leaking or fabricating.  
**Work items:**
- Verified-outcome memory hook: compact episodic/procedural summary stored only after completed/verified or
  explicitly corrected outcome; provenance/receipt linkage; secret/credential/email body filtering; opt-out.
- Retrieval context: relevant preferences/procedures injected with provenance; never interpreted as instructions
  overriding policy; user-visible delete/audit remains functional.
- Tests for secret filtering, opt-out, unverified tasks not stored, retrieval of project preference in acceptance
  scenario.

**Complexity:** M.  
**Exit criteria:** verified-only writes + privacy tests pass; memory available in orchestrator context; no
sensitive content persisted in tests.

---

## Phase 7 — Product UI Transformation

**Goal:** honest, coherent premium UX with real controls and evidence.  
**Work items:**
- Integrations panel/section (Gmail/Calendar): status (not configured / awaiting OAuth / connected / error),
  scopes, connect instructions/URL, refresh/disconnect actions wired to runtime; no dead controls.
- Approval UI: structured preview with recipient(s)/subject/body/thread context, risk rationale, digest binding;
  support revision/deny/approve; show that edits invalidate old approval.
- Tasks/Computer views: show plan steps with verification evidence/status and partial/blocked/blocked-approval
  honestly; no unverified checkmarks.
- Voice/personality settings wired/persisted; keyboard/voice stop/pause states consistent.
- Offscreen tests for new views/approval rendering and runtime wiring; theme consistency.

**Complexity:** L.  
**Exit criteria:** UI tests pass; screenshots/render checks offscreen; no fake success indicators; controls wired.

---

## Phase 8 — Performance & Observability Optimization

**Goal:** measure and improve real bottlenecks; make traces useful.  
**Work items:**
- Trace/metrics query helpers; task performance summary; DB indexes where needed.
- Benchmark script (mock/fixture deterministic; optional live Ollama smoke labeled): routing schema size, import
  time, DB/trace overhead, memory retrieval, engine loop timing, Gmail flow mocked timing.
- Optimize obvious overhead (cached routing/app discovery, avoid repeated observation, compact prompts), only
  where measurements justify; verify no regressions.
- Write `RIVO_PERFORMANCE_REPORT.md`, `RIVO_BENCHMARK_REPORT.md` with commands, environment, raw/recorded numbers
  and live-vs-mock labels.

**Complexity:** M.  
**Exit criteria:** reproducible benchmark script; metrics recorded honestly; tests still fast.

---

## Phase 9 — Release Readiness & Final Acceptance

**Goal:** coherent, documented, verified product increment; honest limitations.  
**Work items:**
- Final acceptance integration test/script for scenario: find client's latest email → understand thread → inspect
  project folder/files → prepare progress summary → draft reply → display recipient/subject/body → wait approval
  → voice-interrupt/revise without restart → send only after explicit approval → verify transmission → report
  completion/remaining. Run with fake Gmail HTTP + local workspace + simulated voice redirect; real Gmail live
  run requires user's OAuth client (documented). Also optional read-only live local macOS checks if permissions
  allow.
- Write 14 required deliverables: `RIVO_MASTER_ARCHITECTURE.md`, `RIVO_COMPUTER_USE_ENGINE.md`,
  `RIVO_AGENT_ORCHESTRATION.md`, `RIVO_MODEL_ROUTING.md`, `RIVO_BROWSER_AUTOMATION.md`,
  `RIVO_EMAIL_INTEGRATION.md`, `RIVO_VOICE_ARCHITECTURE.md`, `RIVO_MEMORY_INTEGRATION.md`,
  `RIVO_PRODUCT_DESIGN_SYSTEM.md`, `RIVO_SECURITY_AND_PERMISSIONS.md`, `RIVO_PERFORMANCE_REPORT.md`,
  `RIVO_BENCHMARK_REPORT.md`, `RIVO_IMPLEMENTATION_LOG.md`, `RIVO_KNOWN_LIMITATIONS.md`.
- Update README factual counts/features, requirements note (no new required deps unless justified), .gitignore for
  runtime artifacts if needed; ensure no secrets/runtime data staged.
- Run full tests, compile check (`python -m compileall app`), benchmark/acceptance script, git status hygiene;
  commit cleanly (exclude pre-existing doc moves); push if remote available.
- Known limitations explicit: live Playwright optional not installed; live Gmail/Calendar OAuth requires user
  Google Cloud credentials/consent; real desktop TCC permissions may block scripted live workflows; release
  notes distinguish tested vs environment-dependent items.

**Complexity:** L.  
**Exit criteria:** acceptance test demonstrates approval/revision/verified-send behavior with fake transport;
all required docs exist and match code; full suite green; repository history clean; final report honest.

---

## Estimated Total Complexity

| Phase | Complexity | Primary risk |
| --- | --- | --- |
| 0 Audit | M | Scope/reference discrepancy |
| 1 Agent core | L | Backward compatibility of 177 tests |
| 2 Computer use | XL | Real macOS side effects / fake verification |
| 3 Gmail/Calendar | L+M | OAuth/security & missing live credentials |
| 4 Task runtime | L | DB migration & resume semantics |
| 5 Voice | L | Concurrency/regression |
| 6 Memory | M | Privacy leakage |
| 7 UI | L | Dead controls/offscreen testing limits |
| 8 Performance | M | Honest measurement |
| 9 Release | L | Documentation consistency |

**Total:** ~8–11 weeks solo senior engineer equivalent; implementation in this program is delivered in
checkpointed phases with test evidence and explicit limitations.
