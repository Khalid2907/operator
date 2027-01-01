# RIVO System Audit — Baseline at `77fb62b`

**Audit type:** read-only, code-level audit before implementation  
**Repository:** `/Users/khalid/AI & Automation/Agents/rivo`  
**Baseline commit:** `77fb62b` (local `main` == `origin/main`)  
**Date:** 2027-01-01  
**Scope:** `app/`, `tests/`, `scripts/`, `skills/`, `docs/`, and the three local reference repositories under `references/`.

> Line numbers refer to the baseline commit. Pre-existing uncommitted documentation moves
> (`OPERATOR_SYSTEM_AUDIT.md`, `RIVO_*` root docs moved into `docs/`, `requirements.txt` → `docs/requirements.txt`)
> were present before this audit and are treated as user work; they are excluded from all commits.

---

## 1. Method & Baseline Measurements

| Check | Result |
| --- | --- |
| Python runtime | 3.14.10 in `.venv` |
| Offline test suite | **177 tests collected**, all passing before changes (`QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest tests/ -q`) |
| Registered tools | **72** total (verified by instantiating `build_runtime()`) |
| Application source size | ~25,100 lines across `app/**/*.py` |
| Local model server | Ollama live at `localhost:11434`; `qwen3.5:2b/4b/9b`, `rivo-personal:latest`, `deepseek-coder-v2:latest` present |
| Optional Python deps | `playwright` **not installed**; `google-auth`/`googleapiclient` **not installed**; `requests`, `pydantic`, `PySide6` installed |
| Reference repos present | `references/freefall-main` (MIT), `references/openclaw-main` (MIT), `references/OpenUltron-main` (Apache-2.0) |
| Reference repos claimed in brief but **absent** | SkyDive, standalone OpenJarvis, Skyvern, browser-use |

The suite is fast and largely deterministic, but most computer-use and UI tests are mocked or run
under `QT_QPA_PLATFORM=offscreen`; they do not demonstrate end-to-end autonomous reliability on
real desktop applications.

---

## 2. Runtime Map (as built today)

```text
CLI / PySide6 UI / Voice HUD
        │
        ├── zero-LLM fast path (app/voice/fast_path.py)
        │
        ▼
Orchestrator (app/agent/orchestrator.py)
  ├── Planner (app/agent/planner.py) — optional one-shot structured plan
  ├── ToolRouter (app/tools/router.py) — keyword/domain routing, max 14 tools
  ├── ToolRegistry (app/tools/registry.py) — validation, permission check, timeout, optional verifier
  ├── ModelRouter (app/llm/router.py) + OllamaClient
  ├── MemoryManager / PersonalVoiceEngine / SkillRegistry / RAG
  └── HandoffController + ComputerSessionState + PerceptionEngine
        │
        ├── Filesystem tools (scope + transactions + rollback)
        ├── Desktop/native Swift bridge (AX tree, OCR, CGEvents, screenshots)
        ├── BrowserController (Playwright if installed → Chrome CDP fallback)
        ├── Command grammar executor (norm1000 grid, element `#N`, commands)
        └── Memory / RAG / personal-voice / skills tools
```

### Module inventory highlights

- **Agent core:** `orchestrator.py`, `planner.py`, `context.py`, `memory.py`.
- **Models:** `ollama_client.py`, `profiles.py`, `prompts.py`, `router.py`, `schemas.py`.
- **Computer use:** `perception.py`, `controllers.py`, `handoff.py`, `navigation_mode.py`,
  `session_state.py`, `command_grammar.py`, `task_queue.py`, `native.py`, `native/rivo_computer.swift`, `cdp.py`, `fs_index.py`.
- **Tools:** `registry.py`, `router.py`, `computer.py`, `desktop.py`, `browser.py`, `filesystem.py`.
- **Security:** `permissions.py`, `untrusted.py`, `redactor.py`, `vault.py`.
- **State:** `storage/database.py` (tasks, tool events, checkpoints, conversations), `memory/*`, `rag/*`, `personal_voice/*`.
- **Voice:** `audio_pipeline.py`, `asr.py`, `stt.py`, `tts.py`, `speaker.py`, `state_machine.py`, `addressing.py`,
  `live_mode.py`, `longform.py`, `wake.py`, `fast_path.py`, `bilingual.py`, `background.py`.
- **UI:** `window.py`, `sidebar.py`, `activity_panel.py`, `computer_view.py`, `tasks_view.py`, `files_view.py`,
  `settings_view.py`, `voice_hud.py`, `screen_overlay.py`, `theme.py`, `components.py`, `markdown_render.py`.
- **Tests:** 25 test modules + `eval_suite.py`, 177 tests.

---

## 3. What Already Works Well (preserve)

1. **Local-first privacy model.** `PrivateVault` keeps personal memory, DB, voice profile, skills, and policy
   outside the Git repository under `~/.rivo-private` with 0700 directories / 0600 files (`app/security/vault.py`).
2. **Tool validation and timeout guard.** `ToolRegistry` validates with Pydantic, repairs unambiguous argument
   aliases, runs handlers in daemon threads with timeout + cancellation, and applies registered verifiers
   (`app/tools/registry.py`).
3. **Prompt-injection defense baseline.** Untrusted external output gets random-nonce boundaries and special-token
   stripping; web tools taint the turn and downgrade sensitive categories to approval (`app/security/untrusted.py`,
   `app/security/permissions.py`).
4. **Autonomy modes + semantic UI risk gate for common click/type cases.** Assisted/Balanced/Autonomous policies
   exist in the execution layer; Delete/Send/Buy/Pay/Cmd+Q labels are escalated (`app/security/permissions.py`).
5. **Filesystem transaction safety.** Scoped file access, duplicate detection, organizer plan/execute/rollback with
   transaction store (`app/fs/*`, `app/tools/filesystem.py`).
6. **Native macOS bridge.** Swift helper covers AX inspection (including Electron/Chromium flags), Vision OCR,
   private-state CGEvent injection, password field protection, and layout-aware shortcuts
   (`app/computer/native/rivo_computer.swift`).
7. **Voice foundation is unusually deep for a local project.** VAD pipeline, long-form overlapping transcription
   and merge, speaker diarization/verification, TTS echo rejection, 11-state voice state machine, addressing engine,
   live-session control structure, bilingual fast path.
8. **Structured memory & personal voice.** Schema-versioned personal memory with quality/correction logs, retrieval
   scoring, sensitive-content blocking, personal writing style engine, RAG embeddings/retrieval.
9. **Loop and recovery guards.** Repeated-call blocking, ping-pong cycle detection, plain-text tool-call promotion,
   checkpoint/resume, recovery hints (`app/agent/orchestrator.py`).
10. **UI shell exists with real backend hooks.** Conversation persistence, tasks view, computer activity view,
    file organizer view, settings, voice bar, approval banner, floating HUD, screen overlay.

---

## 4. Confirmed Defects (reproducible from code)

| # | Severity | Defect | Evidence |
| --- | --- | --- | --- |
| D1 | High | `execute_command_line` calls `json.loads(element_table)` but `json` is never imported in `app/tools/computer.py` → `NameError` whenever an element table is supplied. | `app/tools/computer.py` imports at top; `json.loads` at line 610 |
| D2 | High | Duplicate `NavigationController`: `build_runtime` creates `navigation` and attaches it to handoff, then `register_computer_tools` creates a **second** controller and re-attaches that one. Runtime dict `"navigation"` and its event subscription point at the stale instance; `set_navigation_mode`/overlay use the other. | `app/main.py:111,141`; `app/tools/computer.py:262-279` |
| D3 | High | Semantic risk gate does not inspect `execute_command_line` input. A line containing `click "Send"` / `press cmd+q` / `type` into a destructive flow bypasses label/shortcut escalation. | `app/security/permissions.py:134-163`; `app/tools/computer.py` execute_command_line |
| D4 | Medium | Command grammar `copy` returns `ok: true` with note "clipboard copy not wired to a backend" — a fake-success shape. `ask` is only a grammar mention; `point`/`hold` paths need verification against real native support. | `app/computer/command_grammar.py:762-763` |
| D5 | High | Orchestrator "verification gate" is not a gate. `all_verified` is emitted as `failed_actions == 0`; tools without verifiers are counted as successful actions (`ok`) even when unverified. A run can finish `completed` with zero verified consequential actions. | `app/agent/orchestrator.py:625-668, 770-880` |
| D6 | High | Plan steps are prompt guidance only. Dependencies are auto-filled linearly in `PlannerDraft` and never enforced; plan status advances to the "next pending" step regardless of which step the tool call actually belongs to. | `app/llm/schemas.py` `PlannerDraft.to_execution_plan`; `app/agent/orchestrator.py:_advance_plan_progress` |
| D7 | Medium | `_run_task_list` catches task exceptions and reports a text list, but `run()` return type is a plain string with no structured per-task outcome; task failure cannot be inspected programmatically or resumed per item. | `app/agent/orchestrator.py:386-412` |
| D8 | Medium | Browser controller lacks upload, download-handling API, semantic role/label locators, accessibility snapshot, wait-for-selector/state, and DOM/AX visual fallback. `BrowserController.click` marks `verified: True` unconditionally after issuing a click. | `app/computer/controllers.py:295-560` (click returns `verified: True` after best-effort load) |
| D9 | Medium | `PerceptionEngine.ground_target` VLM tier returns only `found: False` + hint text; it does not parse coordinates or perform a third-tier grounding action. | `app/computer/perception.py:328-426` |
| D10 | Medium | No integration layer: no Gmail, Calendar, OAuth, credential lifecycle, or connector abstraction exists anywhere in `app/`. | repo-wide search; no `app/integrations/` |
| D11 | Medium | Verification is optional/per-tool and inconsistent: some tools return `verified` in result dict, some have `ToolSpec.verifier`, many have neither. No shared semantics for "evidence required before consequential action is complete". | `app/tools/registry.py`; `app/tools/computer.py` |
| D12 | Medium | No execution budget model beyond max steps: no wall-clock deadline, no token/cost budget, no per-task retry ceiling, no idempotency key or side-effect ledger for resumable operations. | `app/agent/orchestrator.py`; `app/storage/database.py` |
| D13 | Low/Medium | Voice routing is split across window, `fast_path`, `addressing`, `live_mode`, and state machine; there is no single coordinator that guarantees a voice turn cannot race an agent turn or a spoken TTS response. Long-form transcript merge exists in `longform.py` but is not clearly wired end-to-end into the UI worker path. | `app/ui/window.py`, `app/voice/*` |
| D14 | Low | README claims are stale (`58 tools`, `84 tests`, "100% local" alongside optional web tools). | `README.md` |
| D15 | Low | Existing command grammar `ask`/`point`/`hold` surface mentions are unevenly implemented/documented; must either be completed or honestly refused in documentation/tests. | `app/computer/command_grammar.py` header vs executor |

---

## 5. Architectural Weaknesses (root causes)

1. **No closed-loop computer-use engine.** Perception, grounding, controllers, command grammar, navigation, and
   handoff are separate pieces. Nothing enforces `observe → choose target → pre-check freshness → act → wait for
   stable state → verify evidence → recover`, and success can be reported from dispatch rather than effect.
2. **Policy is tool-name based, not capability/effect based.** Risk is inferred from a handful of tool arguments.
   String commands, shell-like paths, browser form submits, integration sends, and multi-step consequences can
   bypass the semantic checks. There is no central risk classification/effect ledger or signed receipt.
3. **Orchestrator is a monolith without a real task runtime.** Planning is advisory, dependencies are decorative,
   verification is per-tool boilerplate, and persistence stores free-text checkpoints rather than a resumable
   graph with step evidence and idempotency.
4. **Integration and browser capability gap.** No Gmail/Calendar/OAuth connector, and browser automation is a thin
   selector wrapper lacking semantic locators, uploads/downloads, waits, accessibility snapshots, auth handoff,
   and multi-tab workflow reliability.
5. **No stable model/provider/trace contract.** Ollama is hard-coded through `isinstance` checks, model routing
   has no capability registry/fallback contract, and there is no unified structured trace of observation, plan,
   action, permission, verification, recovery, and budget usage that spans agent, voice, and UI.

---

## 6. Security & Privacy Audit Notes

**Working controls**
- Vault outside repo with hardened permissions.
- Pydantic argument validation; tool-name allowlist (registry).
- Timeout + cancellation around tool handlers; loop guards.
- Nonce framing and token stripping for external content; turn taint for web reads.
- Secret redaction of tool args/outcomes before SQLite/UI.
- Native password-field protection.
- Approval modes enforced in `PermissionChecker.check()` before handler invocation.

**Gaps requiring action**
- `PermissionChecker` has no concept of integration effects (`gmail.send`, calendar create, upload) beyond tool
  default risk + regex labels; new integration tools must be classified primarily by capability and always require
  approval for send/external submit/delete/purchase/sensitive upload.
- `execute_command_line` is a policy bypass (D3): string actions must be parsed and checked with the same semantic
  risk classifier before dispatch, and must pass handoff/navigation gating.
- Cancellation is polled between roles in the orchestrator and inside registry timeouts; some native/browser calls
  do not check cancellation mid-call. Downloads/uploads need explicit bounded handling.
- Browser untrusted pages are fenced only when returned through specific tools; browser DOM actions driven by
  page text need taint tracking on browser read/click/fill results as well.
- OAuth tokens must live in vault/keychain with 0600, never logged, never in tool outputs; no connector exists yet.
- Approval UI must display actual recipient/subject/body preview for Gmail, not only tool name and JSON blob.

---

## 7. UI / Product Audit Notes

- Shell is custom and coherent (sidebar, workspace, activity panel, tasks, computer view, files, settings, HUD,
  overlay). Offscreen tests verify construction and several real wiring paths.
- Current workspace welcome chips are static example prompts; acceptable because they execute real goals.
- Activity panel renders real agent events, but verification semantics in UI inherit D5 (e.g., `verified=True` can
  be shown for unverified actions).
- Tasks view reads real SQLite tasks/events. Settings covers models, autonomy, voice, permissions, launch at login.
- No integrations UI section exists (Gmail connection state, scopes, last sync, draft/send approval preview).
- Risk: approval banner shows tool name + raw JSON; for email send it must clearly show recipient(s), subject, body,
  and explicitly wait for approval with live voice interrupt/revise support.

---

## 8. Baseline Performance Observations

- Tool routing shrinks tool schemas dramatically (prior measured `-79.9%` prompt tokens; recorded in README/benchmarks).
- Fast path handles single unambiguous commands without LLM calls (`~50–200 ms` claimed and covered by tests).
- `build_runtime()` performs local DB/vault setup and application discovery caching; should measure after changes.
- Voice ASR/TTS use macOS native paths; long-form path exists but needs end-to-end coordinator verification.
- No benchmark currently measures computer-use loop latency, verification rate, recovery success, or Gmail flow
  with mocks; Phase 8 will add reproducible local benchmarks.

---

## 9. Audit Verdict

Rivo has strong **components** and an unusually thoughtful privacy/voice/filesystem foundation, but it is **not yet
a reliable autonomous computer-use agent**:

- It can describe multi-step plans but cannot enforce them (D6).
- It can report success without proof (D5, D4).
- Its safety gate can be bypassed through command lines (D3) and does not cover integrations.
- Its browser layer is thin and its integration layer is absent (D8–D10).
- Its computer-use loop lacks a closed-loop observe/act/verify engine with recovery and accurate grounding (D9, D11).

The transformation must preserve the working foundation while adding a real execution core, closed-loop computer
use, verified integrations, durable task runtime, voice coordination, and honest UI/benchmark proof.
