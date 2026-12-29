import json
import time
from collections.abc import Callable
from typing import Any, Protocol

from app.agent.memory import MemoryManager
from app.agent.planner import Planner
from app.computer.session_state import ComputerSessionState
from app.llm.schemas import ExecutionPlan
from app.security.permissions import PermissionChecker
from app.storage.database import TaskStore
from app.tools.registry import ToolRegistry

EventCallback = Callable[[dict[str, Any]], None]


class ChatClient(Protocol):
    model: str

    def chat_messages(
        self,
        messages: list[dict[str, Any]],
        *,
        think: bool | None = None,
        format: str | dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]: ...


_MULTI_STEP_HINTS = (
    " and then ",
    " then ",
    "organize",
    "compare",
    "research",
    "report",
    "summarize all",
    "step by step",
    "multi-step",
    "first ",
)


def _needs_planning(goal: str) -> bool:
    """Skip the separate Planner LLM call on short/direct requests to cut latency."""
    lowered = f" {goal.strip().lower()} "
    if len(goal.split()) >= 18:
        return True
    return any(hint in lowered for hint in _MULTI_STEP_HINTS)


class Orchestrator:
    """Runs plan-then-execute with observe -> think -> act -> verify and auditing."""

    def __init__(
        self,
        client: ChatClient,
        registry: ToolRegistry,
        permissions: PermissionChecker,
        system_prompt: str,
        *,
        planner: Planner | None = None,
        store: TaskStore | None = None,
        memory: MemoryManager | None = None,
        session_state: ComputerSessionState | None = None,
        on_event: EventCallback | None = None,
        max_steps: int = 8,
    ) -> None:
        self.client = client
        self.registry = registry
        self.permissions = permissions
        self.system_prompt = system_prompt
        self.planner = planner
        self.store = store
        self.memory = memory
        self.session_state = session_state or ComputerSessionState()
        self.on_event = on_event
        self.max_steps = max_steps

    def _emit(self, event: dict[str, Any]) -> None:
        if self.on_event is not None:
            self.on_event(event)

    def _format_plan(self, plan: ExecutionPlan) -> str:
        lines = [f"Goal: {plan.goal}"]
        for step in plan.steps:
            if step.tool == "none":
                lines.append(f"  {step.step_number}. (direct response) {step.action}")
            else:
                flag = " [APPROVAL]" if step.requires_approval else ""
                lines.append(f"  {step.step_number}. [{step.tool}]{flag} {step.action}")
        return "\n".join(lines)

    def run(self, goal: str) -> str:
        """Execute a task with optional planning, loop guards, and SQLite auditing."""
        started = time.perf_counter()

        def _elapsed_ms() -> int:
            return int((time.perf_counter() - started) * 1000)

        plan: ExecutionPlan | None = None
        plan_json: str | None = None
        if self.planner is not None and _needs_planning(goal):
            try:
                plan = self.planner.create_plan(goal)
                plan_json = plan.model_dump_json()
                formatted_plan = self._format_plan(plan)
                self._emit({"type": "plan", "plan": formatted_plan})
                print("\n[PLAN]")
                print(formatted_plan)
                print()
            except Exception as exc:
                self._emit({"type": "plan_error", "error": str(exc)})
                print(f"[PLAN] Skipped planning due to error: {exc}\n")

        task_id: int | None = None
        if self.store is not None:
            task_id = self.store.start_task(
                goal=goal,
                model=self.client.model,
                plan_json=plan_json,
            )

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt},
        ]
        if self.memory is not None:
            mem_ctx = self.memory.format_context(query=goal)
            if mem_ctx:
                messages.append({"role": "system", "content": mem_ctx})
        session_ctx = self.session_state.format_prompt_context()
        if session_ctx:
            messages.append({"role": "system", "content": session_ctx})
        messages.append({"role": "user", "content": goal})
        if plan is not None and any(step.tool != "none" for step in plan.steps):
            messages.append(
                {
                    "role": "system",
                    "content": (
                        "Follow this execution plan as a guide, adjusting if tool "
                        f"outputs show something different:\n{self._format_plan(plan)}"
                    ),
                }
            )

        tools = self.registry.to_ollama_tools()
        last_blocked_signature: str | None = None
        steps_used = 0

        try:
            for step in range(1, self.max_steps + 1):
                steps_used = step
                reply = self.client.chat_messages(
                    messages,
                    tools=tools,
                    think=False,
                )
                messages.append(reply)

                tool_calls = reply.get("tool_calls") or []
                if not tool_calls:
                    answer = reply.get("content", "").strip()
                    if self.store is not None and task_id is not None:
                        self.store.finish_task(
                            task_id=task_id,
                            status="completed",
                            final_answer=answer,
                            total_steps=steps_used,
                            duration_ms=_elapsed_ms(),
                        )
                    self._emit({"type": "answer", "content": answer, "steps": steps_used})
                    return answer

                for call in tool_calls:
                    fn = call["function"]
                    name = fn["name"]
                    raw_args = fn.get("arguments", {}) or {}
                    signature = json.dumps(
                        {"name": name, "args": raw_args},
                        sort_keys=True,
                        ensure_ascii=False,
                    )

                    outcome: dict[str, Any]
                    if signature == last_blocked_signature:
                        outcome = {
                            "ok": False,
                            "error": (
                                "Duplicate tool call blocked by loop guard. "
                                "Do not repeat the same call; use a different tool, "
                                "different arguments, or provide your final answer."
                            ),
                            "risk_level": None,
                            "decision": "loop_guard_blocked",
                            "duration_ms": 0,
                        }
                    else:
                        self._emit({"type": "tool_call", "step": step, "tool": name, "args": raw_args})
                        print(f"[Step {step}] Tool call: {name}({raw_args})")
                        outcome = self.registry.execute(
                            name, raw_args, self.permissions
                        )
                        status = "OK" if outcome.get("ok") else "ERROR"
                        self.session_state.record_tool_outcome(name, raw_args, outcome)
                        if not outcome.get("ok"):
                            outcome = {
                                **outcome,
                                "recovery_hint": (
                                    "Inspect the error carefully. If a macOS permission is missing, "
                                    "report the exact System Settings permission needed; if a UI element "
                                    "changed, re-observe before retrying; never claim the action succeeded."
                                ),
                            }
                        self._emit({"type": "tool_result", "step": step, "tool": name, "outcome": outcome})
                        print(
                            f"[Step {step}] Result ({status}, {outcome.get('duration_ms', 0)}ms): "
                            f"{outcome}"
                        )
                        if (not outcome.get("ok")) or outcome.get("risk_level") == "approval_required":
                            last_blocked_signature = signature
                        else:
                            last_blocked_signature = None

                    if self.store is not None and task_id is not None:
                        self.store.log_tool_event(
                            task_id=task_id,
                            step_number=step,
                            tool_name=name,
                            arguments=raw_args,
                            risk_level=outcome.get("risk_level"),
                            decision=outcome.get("decision"),
                            ok=bool(outcome.get("ok")),
                            result=outcome.get("result", outcome.get("error")),
                            duration_ms=int(outcome.get("duration_ms", 0)),
                        )

                    messages.append(
                        {
                            "role": "tool",
                            "content": json.dumps(outcome, ensure_ascii=False),
                        }
                    )

            stop_msg = (
                f"Stopped after {self.max_steps} steps before finishing. "
                "Check the step log above for what completed."
            )
            if self.store is not None and task_id is not None:
                self.store.finish_task(
                    task_id=task_id,
                    status="max_steps",
                    final_answer=stop_msg,
                    total_steps=steps_used,
                    duration_ms=_elapsed_ms(),
                )
            self._emit({"type": "answer", "content": stop_msg, "steps": steps_used})
            return stop_msg

        except Exception as exc:
            if self.store is not None and task_id is not None:
                self.store.finish_task(
                    task_id=task_id,
                    status="failed",
                    final_answer=str(exc),
                    total_steps=steps_used,
                    duration_ms=_elapsed_ms(),
                )
            self._emit({"type": "error", "error": str(exc)})
            raise
