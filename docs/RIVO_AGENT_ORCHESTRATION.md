# RIVO Agent Orchestration & Durable Task Runtime

**Modules:** `app/agent/orchestrator.py`, `app/agent/task_runtime.py`, `app/agent/planner.py`, `app/agent/receipts.py`, `app/agent/trace.py`, `app/agent/context.py`, `app/storage/database.py`  
**Tests:** `tests/test_agent_core.py`, `tests/test_task_runtime.py`, `tests/test_agent_intelligence.py`, `tests/test_operator_overhaul.py`, `tests/test_task_queue.py`

---

## 1. Execution Pipeline

```text
USER INPUT
  → INTENT & TOOL ROUTING (ToolRouter: 92 tools -> <=14 domain-matched schemas)
  → CONTEXT RETRIEVAL (MemoryRetriever + PersonalVoice + Skills + SessionState)
  → STRUCTURED PLANNING (Planner -> ExecutionPlan -> validated TaskGraph DAG)
  → MODEL SELECTION (ModelRouter + ModelProvider)
  → POLICY VALIDATION (PermissionChecker: autonomy + capabilities + taint + digest preview)
  → IDEMPOTENCY CHECK (SideEffectLedger before guarded external/destructive actions)
  → EXECUTION (ToolRegistry: Pydantic validation + timeout + cancel + safe parallel batching)
  → OBSERVATION & VERIFICATION (ActionReceipt + TaskGraph step outcome + evidence)
  → COMPLETION GATE (blocks false "completed" when required steps or verifications fail)
  → PERSISTENCE & MEMORY HOOK (SQLite task_steps/traces + VerifiedOutcomeMemoryHook)
```

---

## 2. Structured `TaskGraph` & Completion Gate

`app/agent/task_runtime.py` converts `ExecutionPlan` into a validated DAG (`TaskGraph`):
- **Validation:** rejects duplicate step IDs, missing dependencies, self-dependencies, and dependency cycles via 3-color DFS (`TaskGraphError`).
- **Readiness & Matching:** `ready_steps()` promotes steps whose dependencies are all `verified`/`completed`/`skipped`. `match_step_for_tool()` matches executed tools by exact `required_tool`, domain prefix, or first ready step.
- **Completion Gate:** `completion_report()` grants `can_complete=True` **only** when zero required steps are `blocked`, `failed`, or remaining (`pending`/`ready`/`in_progress`). Otherwise `_finalize_answer` downgrades the task status honestly to `blocked`, `partial`, or `failed` and reports the exact unfinished step IDs.

---

## 3. Normalized `ActionReceipt` & Honest Verification

Every `ToolRegistry.execute()` attaches an `ActionReceipt` (`app/agent/receipts.py`) containing:
- `tool`, `args_digest` (16-char SHA-256 prefix, no raw secrets), `ok`, `executed`, `verified`, `verification_required`,
- `decision`, `risk_level`, `error_type`, `evidence`, `capabilities`, `approval_digest`, `preview`, `duration_ms`, `ts`.

`ToolSpec.requires_verification()` returns `True` for all consequential tools (`ui_control`, `app_launch`, `browser_control`, `filesystem_write`, `filesystem_delete`, `external_send`, `external_submit`, `destructive`, etc.). If a consequential handler provides no verifier and no `verified` field, the registry sets `verified=False` and emits a verification warning.

---

## 4. Budgets, Loop Guards & Idempotent Resume

| Guard | Mechanism | Failure Status |
| --- | --- | --- |
| Step ceiling | `Orchestrator.max_steps` (default 14) | `max_steps` + resumable checkpoint |
| Wall-clock deadline | `Orchestrator.deadline_seconds` (`RIVO_TASK_DEADLINE_S`) | `budget_exceeded` + checkpoint |
| Token budget | `Orchestrator.token_budget` (`RIVO_TOKEN_BUDGET`) | `budget_exceeded` + checkpoint |
| Per-tool retry limit | `Orchestrator.max_tool_retries` (default 3) | loop guard block + synthesis |
| Oscillation & repeats | Identical call streak (`>=3`), ping-pong period 2/3, read caps | loop breaker final synthesis |
| Side-effect deduplication | `side_effect_ledger` SQLite table keyed by `(scope_id, step_id, tool, args)` | `idempotent_replay` (confirmed) or `idempotent_unknown_blocked` (unknown) |

Resuming via `resume_last_task()` restores `session_snapshot`, `_task_graph`, and `_idempotency_scope`, preventing duplicate email sends or destructive mutations across restarts.

---

## 5. Structured Programmatic API

- `Orchestrator.run(goal) -> str` remains 100% backwards compatible.
- `Orchestrator.run_structured(goal) -> dict` returns `{goal, answer, status, metrics, task_graph, task_list, trace_summary}`.
- Multi-task Freefall lists record `StructuredTaskListOutcome` on `Orchestrator.last_task_list_result` alongside the plain-text summary report.
