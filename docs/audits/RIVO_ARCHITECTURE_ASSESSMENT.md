# RIVO Architecture Assessment — Critical Weaknesses & Target Architecture

**Baseline:** `77fb62b`  
**Assessment date:** 2027-01-01  
**Related:** `RIVO_SYSTEM_AUDIT.md`, `RIVO_REFERENCE_RESEARCH.md`, `RIVO_TECHNOLOGY_DECISIONS.md`, `RIVO_TRANSFORMATION_ROADMAP.md`

---

## 1. The Five Most Critical Weaknesses Preventing Reliable Autonomous Computer Use

Ranked by impact on trustworthy autonomy. Every item has code evidence in `RIVO_SYSTEM_AUDIT.md`.

### W1 — No closed-loop perception/action/verification engine (false-success risk)

Computer-use primitives exist (screenshot, AX tree, OCR, VLM hook, click/type/key, browser controller,
command grammar), but no component owns the **loop**. Tools return immediately after dispatch; several mark
`verified: True` without observing an effect (`BrowserController.click`); VLM grounding returns only a hint
(`PerceptionEngine.ground_target`); and `Orchestrator._finalize_answer` emits `all_verified = failed_actions == 0`
even if zero consequential actions were verified. Result: Rivo can tell the user an action succeeded because the
call did not throw, not because the desktop state proves it.

**Consequence:** untrustworthy autonomy, broken multi-step workflows, no meaningful recovery.

### W2 — Policy enforcement is argument-regex based and bypassable

`PermissionChecker` is the right choke point and has good basics (autonomy modes, turn taint, semantic label
gate). But risk classification reads only a handful of tool args. `execute_command_line` carries free-form
commands (`click "Send"`, `press cmd+q`, `type ...`) that are never inspected by `detect_semantic_ui_risk`, and it
is not mediated by handoff/navigation mode in the same way as direct tools. There is no effect/capability model
for integrations (email send, calendar write, upload, download), no approval previews specific to consequential
actions, and no idempotency/side-effect ledger. Result: safety depends on which tool wrapper the model chooses.

**Consequence:** approval and autonomy guarantees can be bypassed; audit logs cannot prove why a side effect
was allowed.

### W3 — Orchestration is a monolith, not a task runtime

The planner produces a structured `ExecutionPlan`, but the orchestrator injects it into the prompt and continues
free-form tool calling. Dependencies are auto-linear and unenforced; plan step status advances by "next pending"
rather than matching the actual action; no verification gate blocks completion; budgets cover only step count;
checkpoints store free-text summaries and a shallow session snapshot; there is no step-level durable graph,
retry policy, critical-path cancellation, or per-step evidence. Task lists catch failures into text.

**Consequence:** complex tasks cannot be resumed reliably, failures become hallucinated completion, and
dependencies/parallel work cannot be reasoned about.

### W4 — Missing integration layer and thin browser automation

No Gmail, Calendar, OAuth, connector abstraction, or credential lifecycle exists. The browser controller
supports navigate/search/click/fill/read/screenshot/scroll/tabs only via CSS selector or text; it lacks semantic
role/label locators, accessible snapshots, uploads, download event handling, wait-for-state, auth handoff, and
DOM/AX/visual fallback. `playwright` is not installed in the environment, so Chrome CDP fallback is the live path
and it is much weaker. Gmail is the required first integration and the acceptance scenario depends on reading a
thread, drafting a reply, revising after voice interruption, sending only after approval, and verifying send.

**Consequence:** cannot complete the flagship real-world workflow or reliably automate modern web apps.

### W5 — Model/provider coupling and no unified execution trace

Ollama is hard-coded throughout (`isinstance(self.client, OllamaClient)`), model routing uses name heuristics and
lacks a capability contract/fallback policy, and there is no shared trace schema for observation, plan, policy
decision, action, verification evidence, recovery, budgets, and final outcome across agent/voice/UI. The UI and
voice layers have partial event handling but cannot prove what happened in a run or compare model/workflow
performance systematically.

**Consequence:** model-agnostic evolution is blocked, debugging/reliability engineering is blind, and UI cannot
display trustworthy evidence.

### Secondary defects worth fixing during the same phases

- D1 missing `import json` in `app/tools/computer.py` (crashes `execute_command_line` with element table).
- D2 duplicate `NavigationController` instances; runtime dict points to the stale one.
- D4 `copy` command returns `ok: true` without performing a copy.
- D8/D9 browser and grounding gaps.
- D13 voice coordination split across window/state machine/live session.

---

## 2. Target Architecture

Design principle: keep Rivo local-first and lean; add explicit contracts and a closed-loop runtime rather than a
framework rewrite.

```text
┌────────────────────────── Channels ───────────────────────────┐
│  CLI      PySide6 Workspace / HUD / Overlay      Voice Pipeline │
└───────────────┬───────────────────┬───────────────────┬────────┘
                │ goal / approvals  │ status / evidence │ wake/ASR/TTS
                ▼                   │                   ▼
        ┌──────────────────────────────────────────────────────┐
        │            Agent Runtime (task graph + loop)          │
        │  TaskRuntime: durable steps, deps, budgets, retries,  │
        │  cancellation, idempotency ledger, resume              │
        │  Orchestrator: model calls, loop guards, replanning   │
        │  TraceRecorder: structured redacted evidence trail    │
        └───────┬───────────────────────┬──────────────────────┘
                │ model request         │ tool request
                ▼                       ▼
     ┌─────────────────────┐   ┌─────────────────────────────────┐
     │ ModelProvider layer │   │ Policy & Execution Gate        │
     │ Ollama • future API │   │ Autonomy modes • capability/    │
     │ capabilities/router │   │ effect risk • taint • approval  │
     └─────────────────────┘   │ preview • navigation/handoff    │
                               │ gate • idempotency/audit        │
                               └───────┬─────────────────────────┘
                                       │
     ┌─────────────────────────────────┼──────────────────────────────────┐
     ▼                                 ▼                                  ▼
┌──────────────────┐        ┌──────────────────────┐          ┌─────────────────────┐
│ ComputerUseEngine│        │ BrowserController v2 │          │ Integration Layer    │
│ observe→act→     │        │ semantic locators,   │          │ Gmail (OAuth PKCE,   │
│ wait→verify→     │        │ snapshots, waits,    │          │ readonly+compose),   │
│ recover/receipt  │        │ uploads/downloads,   │          │ Calendar (optional), │
│ (desktop+grammar)│        │ tabs, auth handoff   │          │ credential vault,    │
└────────┬─────────┘        └──────────┬───────────┘          │ mockable HTTP client │
         ▼                             ▼                      └──────────┬──────────┘
┌──────────────────┐        ┌──────────────────────┐                      ▼
│ Perception/Native│        │ Playwright (optional)│          ┌─────────────────────┐
│ AX • OCR • VLM   │        │ + Chrome CDP fallback│          │ Execution evidence  │
│ screen diff      │        └──────────────────────┘          │ (receipts, verify)  │
└──────────────────┘                                          └─────────────────────┘
         │                                                               │
         └───────────────► Memory / Skills / RAG / Personal Voice ◄─────┘
```

### 2.1 Closed-loop ComputerUseEngine

Every computer action is a **step transaction**:

1. **Observe:** capture mode-appropriate observation in hierarchy order: app API/structured tool (when available)
   → accessibility tree → browser DOM/AX → screenshot + OCR/VLM. Return observation id, timestamp, active app/window,
   element table, screenshot hash.
2. **Ground:** resolve target using `#N` element id, semantic role/label/text, coordinates, or visual grounding.
   Never act on a stale element id without re-inspecting table membership.
3. **Precheck:** validate action schema, resolve permission/risk/approval, enforce autonomy + handoff/navigation
   mode + turn taint, check idempotency key.
4. **Act:** dispatch exactly one primitive (desktop tool, browser action, or command line). Record dispatch time.
5. **Observe again / wait:** bounded wait for UI/browser state/load/settle; compute delta (AX diff, DOM change,
   screenshot hash change, focused app change, URL change).
6. **Verify:** explicit postcondition per action type, e.g.:
   - click: screen/AX delta or expected navigation/DOM change, not just dispatch;
   - type: read-back of focused field/value where accessible, or screenshot/AX confirmation;
   - open/focus app: frontmost app matches target;
   - browser navigate: URL/title/status; browser fill: locator.value() matches; click: expected DOM/navigation change;
   - key/shortcut: target state change or documented reason it is non-observable;
   - Gmail send: API message id + retrieval/thread check confirms sent.
7. **Receipt:** emit normalized `ActionReceipt` (action id, tool, args digest, risk/decision, before/after
   observation ids, verified bool, evidence summary, error_type, recovery hint, duration). Persist to trace/store.
8. **Recover:** classified errors drive bounded recovery strategies (refresh observation, alternate grounding tier,
   wait longer, alternate element locator, replan once, handoff to human). No infinite retries.

Sessions integrate `HandoffController`: pause/resume/cancel/takeover between any step; cancellation checked before
precheck and act; navigation mode gates mutating actions at one gate for both direct tools and command lines.

### 2.2 Policy & Execution Gate v2

- All tool invocations (including `execute_command_line`) pass a **single gate**. Command lines are parsed to
  actions and each mutating/risky action is classified before dispatch; dry-run/guide semantics apply identically.
- Risk is classified from **capability/effect metadata** declared on each tool (`reads`, `writes_files`,
  `controls_ui`, `sends_external`, `deletes`, `uploads`, `financial`, `system`) plus semantic content inspection
  (labels, commands, recipient/subject/body preview, browser submit intent).
- Hard escalation: send external message / submit / purchase / destructive / sensitive upload **always require
  explicit approval** (with a structured preview payload returned to UI/voice) regardless of autonomy mode or
  session trust. Autonomous mode can auto-approve low-risk routine actions only.
- Approval is bound to an exact action digest/preview. Voice revision or user edit invalidates stale approval; the
  executor recomputes digest and never sends unapproved content.
- Secrets/tokens: never included in model context; redacted in traces; OAuth tokens stored in owner-only vault
  (0600) with atomic writes and refresh support.
- Untrusted content: fence and track provenance across web/browser/screen outputs; escalate side-effecting
  actions when tainted.
- Idempotency: side-effect ledger keyed by `(task_id, step_id, action_digest)`; resuming never repeats a
  confirmed external send or file mutation; unknown-outcome retries verify first, then decide.

### 2.3 Durable Task Runtime

- `TaskGraph`: steps with id, objective, tool/capability, arguments, dependencies, status, risk, expected
  postcondition, attempts, evidence/receipts, timestamps. Cycle detection and dependency scheduling.
- **Plan mode:** planner output becomes a graph; orchestrator can execute/advance/update; completion is allowed
  only when all required steps are `verified`/`completed` with accepted evidence, or the final answer explicitly
  reports partial completion/blockers.
- **Budgets:** max steps, wall-clock deadline, token budget, per-tool retry cap; cancellation propagates to tool
  runner. Exceeding budget produces `partial`/`budget_exhausted` status with honest summary and checkpoint.
- **Persistence:** SQLite tables for tasks, task_steps, receipts/tool_events, checkpoints, side-effect ledger.
  Resume restores graph + evidence + session snapshot.
- Task lists return structured outcomes (kept backward-compatible string report for existing callers; expose
  structured result via runtime API).

### 2.4 Browser Automation v2

- Prefer Playwright when available; wrap Chrome CDP fallback with the same capability contract.
- Locator hierarchy: role+accessible name → label/placeholder/text/test-id → CSS/XPath fallback.
- Accessibility/DOM snapshot with element ids for grounding and prompt money-saving; snapshot also returns
  actionable element list.
- Actions: navigate, wait for load/selector/URL/text, click (returns observed change), fill (read-back), select,
  press key, upload file(s), download handling (write into scoped workspace downloads dir, return path + sha256),
  tabs (list/switch/new/close), back/forward, screenshot.
- Untrusted page content is fenced and marked web-tainted; browser actions that submit/send/purchase require
  approval.
- Auth handoff: when login/2FA/CAPTCHA detected, pause via handoff, surface takeover, resume only after explicit
  user handback; never harvest credentials or read browser profiles.

### 2.5 Integrations (Gmail first, Calendar optional)

- OAuth 2.0 Authorization Code + PKCE with loopback redirect on `127.0.0.1` ephemeral port, random `state`,
  offline access, local consent instructions. Credentials loaded from env or owner-only vault file; tokens
  stored in vault (0600), refresh handled; status endpoint reports configured/authorized/missing scopes without
  leaking secrets.
- Default Gmail scopes: `gmail.readonly` + `gmail.compose` (create/read drafts and send). No full mailbox scope.
- Tools: status, search threads, read thread (parsed messages, headers, snippet, body; attachment metadata; HTML
  sanitized to text), create reply draft (threadId/in-reply-to/references), update draft, send draft
  (approval always; verify via message fetch/sent evidence), list labels maybe.
- Calendar (optional scope enabled by user): list upcoming events, create event with explicit approval, verify by
  re-fetch.
- All HTTP isolated in a client class injectable for tests; errors classified; no fake success; token redaction.
- Acceptance flow is supported with draft preview object (to/subject/body/thread) and digest binding.

### 2.6 Voice Upgrade

- Unified `VoiceSessionCoordinator` around existing VAD→ASR→addressing→orchestrator→TTS pipeline:
  generation fencing, explicit states, barge-in cancellation, no TTS while user speaks, long/truncated command
  merge (reuse `longform.py`), wake/addressing (English/Arabic/code-switch).
- Progress narration: milestone updates (e.g., "found the thread", "draft ready — want me to send?") without
  narrating individual mouse clicks; interruptible and configurable personality/style.
- Voice revision of pending approval: invalidate/update draft, re-preview, never send until explicit approval.

### 2.7 Memory Integration

- Retrieve relevant memories/project profile at task start (already present) plus procedural/episodic records of
  verified task outcomes and user corrections.
- Write only after explicit completion/verified outcomes, with secret filtering, opt-out, user-visible deletion;
  avoid storing transient tool output or sensitive integration bodies. Link receipts to memory provenance.

### 2.8 UI Product Design

- Real backend state only: task timeline shows plan steps and verification evidence receipts; computer view shows
  actual observation/screenshot/receipts; tasks view shows statuses including partial/blocked; integrations
  section shows Gmail connection state, scopes, last verification, and approval previews with recipient/subject/
  body. No dead buttons; disabled states explain prerequisites. Voice personality controls persist and affect
  spoken behavior.

### 2.9 Performance & Observability

- Structured traces and metrics per task: step count, tool routing size, model latencies, verification rate,
  recovery attempts, approval latencies, budget usage. Performance benchmark script runnable locally without
  network; model benchmark remains explicit about live vs mock.

---

## 3. Compatibility & Migration Strategy

- Keep existing `Orchestrator.run(goal) -> str` API and 177 existing tests passing.
- Upgrade incrementally:
  1. Fix blocking defects (json import, duplicate navigation, copy honesty, command risk gate).
  2. Add result contract/verification evidence and trace; enforce honest final `all_verified`/status.
  3. Add ComputerUseEngine and wire computer tools/command executor to gating and receipts without removing
     existing tool names.
  4. Add Browser v2 capabilities behind existing tool names + new tools; keep CDP fallback.
  5. Add Gmail integration tools + UI approval preview; mock tests cover OAuth/draft/revise/send/verify.
  6. Add durable task graph/steps/idempotency; wire orchestrator plan tracking and budgets.
  7. Voice coordinator/personality; memory hooks; UI integration view; benchmarks; release docs.
- Each phase has a checkpoint commit and stays isolated from pre-existing user doc moves.

---

## 4. Risk Register

| Risk | Mitigation |
| --- | --- |
| Breaking 177 tests / CLI/UI behavior | Backwards-compatible result shapes, run full suite each phase |
| Over-escalating approvals slows routine use | Capability metadata differentiates read/draft (low risk) vs send/delete (always approval); risk preview tests |
| No Playwright installed | Preserve CDP fallback; browser engine uses capability abstraction; tests use fake browser/server; document browser feature limits honestly |
| Gmail OAuth needs real user consent/credentials | Full PKCE flow + mock integration tests; mark live authorization as user-required in limitations/acceptance |
| Local LLM reliability | Closed-loop verification + loop/budget guards + recovery; no reliance on model self-report |
| UI tests offscreen | Keep UI construction tests offscreen; add event/state tests; avoid real dialogs in tests |
| Secret leakage into new code | Central redactor + vault-only tokens + test that tokens never enter trace/UI args |
