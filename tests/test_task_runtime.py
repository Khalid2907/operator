"""Phase 4 tests: durable TaskGraph, dependencies/cycles, completion gate, budgets, idempotent resume."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel
import pytest

from app.agent.orchestrator import Orchestrator
from app.agent.task_runtime import TaskGraph, TaskGraphError, TaskStepNode
from app.llm.profiles import InferenceProfile
from app.llm.schemas import ExecutionPlan, PlanStep
from app.security.permissions import PermissionChecker
from app.storage.database import TaskStore
from app.tools.registry import ToolRegistry, ToolSpec


class _PayloadArgs(BaseModel):
    item: str = ""


class _FakeClient:
    model = "fake-model"

    def __init__(self, replies: list[dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.calls = 0

    def chat_messages(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        return self.replies.pop(0) if self.replies else {"role": "assistant", "content": "done"}


class _FakePlanner:
    def __init__(self, plan: ExecutionPlan) -> None:
        self._plan = plan

    def create_plan(self, goal: str, *, model: str | None = None) -> ExecutionPlan:
        return self._plan.model_copy(deep=True)

    def replan(self, goal: str, *, completed_steps: list[str], failure_reason: str, model: str | None = None) -> ExecutionPlan:
        return self._plan.model_copy(deep=True)


def _tool_call(name: str, args: dict[str, Any], cid: str = "c1") -> dict[str, Any]:
    return {"role": "assistant", "content": "", "tool_calls": [{"id": cid, "function": {"name": name, "arguments": args}}]}


def test_task_graph_dependencies_parallel_readiness_and_cycle_rejection() -> None:
    # Parallel fan-out (s1 -> s2, s1 -> s3 -> s4 depends on s2 & s3)
    graph = TaskGraph(
        goal="Research and report",
        steps=[
            TaskStepNode(step_id="s1", step_number=1, objective="Search", tool="browser", required_tool="browser_search"),
            TaskStepNode(step_id="s2", step_number=2, objective="Read email", tool="email", required_tool="gmail_read_thread", dependencies=["s1"]),
            TaskStepNode(step_id="s3", step_number=3, objective="Inspect files", tool="filesystem", required_tool="list_directory", dependencies=["s1"]),
            TaskStepNode(step_id="s4", step_number=4, objective="Draft reply", tool="email", required_tool="gmail_create_reply_draft", dependencies=["s2", "s3"]),
        ],
    )
    assert [s.step_id for s in graph.ready_steps()] == ["s1"]
    assert [s.step_id for s in graph.topological_order()] == ["s1", "s2", "s3", "s4"]

    graph.record_step_outcome("s1", ok=True, verified=True, evidence="searched")
    # Both s2 and s3 unlock together in parallel
    assert {s.step_id for s in graph.ready_steps()} == {"s2", "s3"}
    assert graph.match_step_for_tool("list_directory").step_id == "s3"  # type: ignore[union-attr]
    assert graph.match_step_for_tool("gmail_read_thread").step_id == "s2"  # type: ignore[union-attr]

    # Cycle must be rejected
    with pytest.raises(TaskGraphError, match="cycle"):
        TaskGraph(
            goal="Cyclic",
            steps=[
                TaskStepNode(step_id="a", step_number=1, objective="A", dependencies=["b"]),
                TaskStepNode(step_id="b", step_number=2, objective="B", dependencies=["a"]),
            ],
        )

    # Unknown dependency must be rejected
    with pytest.raises(TaskGraphError, match="unknown step"):
        TaskGraph(
            goal="Broken",
            steps=[TaskStepNode(step_id="a", step_number=1, objective="A", dependencies=["missing"])],
        )


def test_completion_gate_prevents_false_completed_status(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    reg = ToolRegistry()
    reg.register(
        ToolSpec(
            name="inspect_project",
            description="inspect",
            args_model=_PayloadArgs,
            handler=lambda item="": {"files": ["logo.svg"], "verified": True},
            risk_level="safe",
            read_only=True,
        )
    )
    reg.register(
        ToolSpec(
            name="send_update",
            description="send",
            args_model=_PayloadArgs,
            handler=lambda item="": {"sent": True, "verified": True},
            risk_level="approval_required",
            capabilities=("external_send",),
        )
    )
    plan = ExecutionPlan(
        goal="Inspect folder and then send update",
        summary="Inspect then send",
        steps=[
            PlanStep(step_number=1, action="Inspect folder", tool="filesystem", required_tool="inspect_project", requires_approval=False),
            PlanStep(step_number=2, action="Send email", tool="email", required_tool="send_update", dependencies=[1], requires_approval=True),
        ],
    )
    # Model completes step 1, skips step 2, and claims it is finished!
    client = _FakeClient(
        [
            _tool_call("inspect_project", {"item": "nova"}),
            {"role": "assistant", "content": "All done!"},
        ]
    )
    orch = Orchestrator(
        client=client,
        planner=_FakePlanner(plan),  # type: ignore[arg-type]
        registry=reg,
        permissions=PermissionChecker(mode="balanced"),
        system_prompt="s",
        store=store,
    )
    structured = orch.run_structured("Inspect folder and then send update")
    assert structured["status"] == "partial"
    assert structured["metrics"]["all_verified"] is False
    assert structured["task_graph"]["steps"][0]["status"] == "verified"
    assert structured["task_graph"]["steps"][1]["status"] == "ready"
    persisted_steps = store.get_task_steps(store.get_recent_tasks(1)[0]["id"])
    assert len(persisted_steps) == 2
    assert persisted_steps[0]["status"] == "verified"
    trace = store.get_task_trace(store.get_recent_tasks(1)[0]["id"])
    assert trace is not None and trace["outcome"]["status"] == "partial"
    store.close()


def test_side_effect_ledger_prevents_duplicate_send_on_resume(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "ledger.db")
    reg = ToolRegistry()
    send_calls: list[str] = []

    def _send(item: str = "") -> dict[str, Any]:
        send_calls.append(item)
        return {"sent": True, "verified": True, "message_id": "m_900", "evidence": "verified in SENT"}

    reg.register(
        ToolSpec(
            name="send_client_email",
            description="send",
            args_model=_PayloadArgs,
            handler=_send,
            risk_level="approval_required",
            capabilities=("external_send",),
            verification_required=True,
        )
    )
    reg.register(
        ToolSpec(
            name="followup_step",
            description="followup",
            args_model=_PayloadArgs,
            handler=lambda item="": {"done": True, "verified": True},
            risk_level="safe",
            read_only=True,
        )
    )
    checker = PermissionChecker(mode="balanced", approval_handler=lambda _t, _a: True)

    # First run: executes send_client_email (verified), then gets cancelled before finishing step 2!
    client1 = _FakeClient([_tool_call("send_client_email", {"item": "draft_1"}), _tool_call("followup_step", {"item": "log"})])
    orch = Orchestrator(client=client1, registry=reg, permissions=checker, system_prompt="s", store=store)

    def _cancel_after_send(ev: dict[str, Any]) -> None:
        if ev.get("type") == "tool_result" and ev.get("tool") == "send_client_email":
            orch.cancel_current_task("interrupted after send")

    orch.on_event = _cancel_after_send
    first_ans = orch.run("send draft_1 and then log it")
    assert "Stopped" in first_ans
    assert send_calls == ["draft_1"]
    assert store.get_latest_resumable_checkpoint() is not None

    # Resume: model mistakenly tries to call send_client_email(draft_1) AGAIN, then runs followup_step
    orch.on_event = None
    orch.client = _FakeClient(
        [
            _tool_call("send_client_email", {"item": "draft_1"}),
            _tool_call("followup_step", {"item": "log"}),
            {"role": "assistant", "content": "Resumed and finished without double-sending."},
        ]
    )
    resumed = orch.resume_last_task()
    assert "Resumed and finished" in resumed
    # CRITICAL: send handler was NOT invoked a second time!
    assert send_calls == ["draft_1"]
    store.close()


def test_unknown_outcome_side_effect_blocks_blind_retry(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "unknown.db")
    reg = ToolRegistry()
    attempts = [0]

    def _flaky_send(item: str = "") -> dict[str, Any]:
        attempts[0] += 1
        err = RuntimeError("Network timeout during send")
        err.error_type = "outcome_unknown"  # type: ignore[attr-defined]
        raise err

    reg.register(
        ToolSpec(
            name="send_client_email",
            description="send",
            args_model=_PayloadArgs,
            handler=_flaky_send,
            risk_level="approval_required",
            capabilities=("external_send",),
            verification_required=True,
        )
    )
    checker = PermissionChecker(mode="balanced", approval_handler=lambda _t, _a: True)
    client = _FakeClient(
        [
            _tool_call("send_client_email", {"item": "draft_9"}),
            _tool_call("send_client_email", {"item": "draft_9"}),
            {"role": "assistant", "content": "Stopped to check Sent mail first."},
        ]
    )
    events: list[dict[str, Any]] = []
    orch = Orchestrator(client=client, registry=reg, permissions=checker, system_prompt="s", store=store, on_event=events.append)
    orch.run("send draft_9")
    assert attempts[0] == 1  # never blindly retried after outcome_unknown
    store.close()


def test_token_budget_and_structured_task_list_outcome(tmp_path: Path) -> None:
    class _TokenProvider:
        model = "tok-model"

        def __init__(self) -> None:
            self.calls = 0

        def capabilities(self) -> dict[str, bool]:
            return {"tools": True, "streaming": False, "profiles": True}

        def chat_with_profile(self, messages: list[dict[str, Any]], *, tools: Any, profile: InferenceProfile, model: Any = None, on_token: Any = None) -> dict[str, Any]:
            self.calls += 1
            return _tool_call("noop", {"item": str(self.calls)})

        def last_metrics_dict(self) -> dict[str, Any]:
            return {"prompt_tokens": 60, "eval_tokens": 60, "tokens_per_sec": 20.0}

    reg = ToolRegistry()
    reg.register(ToolSpec(name="noop", description="noop", args_model=_PayloadArgs, handler=lambda item="": {"ok": item}, risk_level="safe", read_only=True))
    store = TaskStore(tmp_path / "budget.db")
    orch = Orchestrator(
        client=_FakeClient([]),
        provider=_TokenProvider(),
        registry=reg,
        permissions=PermissionChecker(mode="balanced"),
        system_prompt="s",
        store=store,
        token_budget=100,
    )
    res = orch.run_structured("keep going")
    assert res["status"] == "budget_exceeded"
    assert "token budget" in res["answer"].lower()

    # Structured multi-task list
    orch2 = Orchestrator(
        client=_FakeClient(
            [
                {"role": "assistant", "content": "Task 1 done"},
                {"role": "assistant", "content": "Task 2 done"},
            ]
        ),
        registry=reg,
        permissions=PermissionChecker(mode="balanced"),
        system_prompt="s",
        store=store,
    )
    tl_res = orch2.run_structured("1. Check inbox\n2. Summarize folder")
    assert "2 of 2 done" in tl_res["answer"]
    assert tl_res["task_list"]["ok"] is True
    assert len(tl_res["task_list"]["items"]) == 2
    summary = store.get_metrics_summary()
    assert summary["task_count"] >= 3
    store.close()
