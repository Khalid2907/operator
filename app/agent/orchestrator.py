import json
import os
import time
from collections.abc import Callable
from typing import Any, Protocol

from app.agent.context import ConversationBuffer, compact_tool_outcome
from app.agent.memory import MemoryManager
from app.agent.planner import Planner
from app.computer.handoff import HandoffController
from app.computer.perception import PerceptionEngine
from app.computer.session_state import ComputerSessionState
from app.llm.ollama_client import OllamaClient
from app.llm.profiles import ProfileName, get_profile
from app.llm.schemas import ExecutionPlan
from app.security.permissions import PermissionChecker
from app.storage.database import TaskStore
from app.tools.registry import ToolRegistry
from app.tools.router import ToolRouter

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

_SCREEN_CONTROL_TOOLS = frozenset(
    {
        "focus_window",
        "open_application",
        "open_browser_tab",
        "click_on_screen",
        "click_element",
        "click_coordinates",
        "type_text",
        "press_key",
        "press_shortcut",
        "scroll",
        "capture_screen",
        "inspect_accessibility_tree",
        "ground_ui_target",
        "annotate_screen",
        "request_human_handoff",
    }
)


def _needs_planning(goal: str) -> bool:
    """Skip the separate Planner LLM call on short/direct requests to cut latency."""
    lowered = f" {goal.strip().lower()} "
    if len(goal.split()) >= 18:
        return True
    return any(hint in lowered for hint in _MULTI_STEP_HINTS)


class Orchestrator:
    """Runs plan-then-execute with dynamic tool routing, multi-turn context, verification & recovery."""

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
        handoff: HandoffController | None = None,
        perception: PerceptionEngine | None = None,
        tool_router: ToolRouter | None = None,
        conversation: ConversationBuffer | None = None,
        on_event: EventCallback | None = None,
        max_steps: int | None = None,
        adaptive_think: bool | None = None,
    ) -> None:
        self.client = client
        self.registry = registry
        self.permissions = permissions
        self.system_prompt = system_prompt
        self.planner = planner
        self.store = store
        self.memory = memory
        self.session_state = session_state or ComputerSessionState()
        self.handoff = handoff
        self.perception = perception
        self.tool_router = tool_router or ToolRouter(registry, max_tools=12)
        self.conversation = conversation or ConversationBuffer(max_turns=6)
        self.on_event = on_event
        self.max_steps = (
            max_steps
            if max_steps is not None
            else int(os.getenv("RIVO_MAX_STEPS", "12"))
        )
        self.adaptive_think = (
            adaptive_think
            if adaptive_think is not None
            else os.getenv("RIVO_ADAPTIVE_THINK", "0").strip() == "1"
        )
        self.last_run_metrics: dict[str, Any] = {}

    def reset_conversation(self) -> None:
        """Clear multi-turn conversation buffer and temporary session state."""
        self.conversation.clear()
        self.session_state = ComputerSessionState()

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

    def _call_model(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]],
        profile_name: ProfileName,
    ) -> dict[str, Any]:
        profile = get_profile(profile_name, adaptive_think=self.adaptive_think)
        if isinstance(self.client, OllamaClient):
            return self.client.chat_messages(
                messages,
                tools=tools,
                think=profile.think,
                options=profile.to_ollama_options(),
            )
        return self.client.chat_messages(
            messages,
            tools=tools,
            think=profile.think,
        )

    def run(self, goal: str) -> str:
        """Execute a task with dynamic tool routing, multi-turn history, verification, and replanning."""
        started = time.perf_counter()

        def _elapsed_ms() -> int:
            return int((time.perf_counter() - started) * 1000)

        plan: ExecutionPlan | None = None
        plan_json: str | None = None
        plan_categories: list[str] = []
        if self.planner is not None and _needs_planning(goal):
            try:
                plan = self.planner.create_plan(goal)
                plan_json = plan.model_dump_json()
                plan_categories = [s.tool for s in plan.steps if s.tool != "none"]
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

        if self.handoff is not None:
            self.handoff.begin_agent_control(goal)

        # Capture fast (<20ms) live screen awareness so voice references ("here", "this app") work immediately
        live_screen_line = ""
        if self.perception is not None:
            try:
                front = self.perception.get_active_window()
                app_name = str((front.get("app") or {}).get("name", ""))
                win_title = str(front.get("window_title", ""))
                if app_name:
                    self.session_state.active_app = app_name
                    if win_title:
                        self.session_state.active_window_title = win_title
                    win_part = f" | Window: {win_title}" if win_title else ""
                    live_screen_line = f"Live desktop focus right now: App={app_name}{win_part}"
            except Exception:
                pass

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt},
        ]
        if self.memory is not None:
            mem_ctx = self.memory.format_context(query=goal)
            if mem_ctx:
                messages.append({"role": "system", "content": mem_ctx})
        if live_screen_line:
            messages.append({"role": "system", "content": live_screen_line})
        session_ctx = self.session_state.format_prompt_context()
        if session_ctx:
            messages.append({"role": "system", "content": session_ctx})

        # Inject bounded multi-turn history for natural follow-up instructions
        prior_msgs = self.conversation.to_messages()
        if prior_msgs:
            messages.extend(prior_msgs)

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

        # Dynamic intent-based tool routing (cuts 52+ schemas to ~8-12 relevant schemas)
        total_tools = len(self.registry.list_tools())
        extra_tools: set[str] = set()
        routed_names = self.tool_router.route(
            goal,
            session_state=self.session_state,
            plan_categories=plan_categories,
            extra_tools=extra_tools,
        )
        tools = self.registry.to_ollama_tools(routed_names)

        last_blocked_signature: str | None = None
        last_call_signature: str | None = None
        same_call_streak = 0
        steps_used = 0
        replanned = False
        in_recovery = False
        completed_summaries: list[str] = []
        total_prompt_tokens = 0
        total_eval_tokens = 0
        last_tps = 0.0

        def _drain_live_redirects() -> None:
            nonlocal routed_names, tools
            if self.handoff is None:
                return
            redirects = self.handoff.pop_redirects()
            if not redirects:
                return
            for instr in redirects:
                self._emit({"type": "redirect", "instruction": instr})
                messages.append(
                    {
                        "role": "user",
                        "content": f"[LIVE VOICE REDIRECT]: {instr}",
                    }
                )
                # Expand routed tools immediately for the redirected instruction
                new_routed = self.tool_router.route(
                    instr,
                    session_state=self.session_state,
                    extra_tools=extra_tools | set(routed_names),
                )
                routed_names = new_routed
                tools = self.registry.to_ollama_tools(routed_names)

        def _check_handoff_or_cancelled() -> str | None:
            if self.handoff is None:
                return None
            if not self.handoff.wait_if_paused():
                cancel_msg = "Stopped — you have full control."
                if self.store is not None and task_id is not None:
                    self.store.finish_task(
                        task_id=task_id,
                        status="cancelled",
                        final_answer=cancel_msg,
                        total_steps=steps_used,
                        duration_ms=_elapsed_ms(),
                        prompt_tokens=total_prompt_tokens,
                        eval_tokens=total_eval_tokens,
                        tools_routed=len(routed_names),
                        tools_total=total_tools,
                    )
                self._emit({"type": "answer", "content": cancel_msg, "steps": steps_used})
                return cancel_msg
            _drain_live_redirects()
            return None

        try:
            for step in range(1, self.max_steps + 1):
                cancelled = _check_handoff_or_cancelled()
                if cancelled is not None:
                    return cancelled

                steps_used = step
                profile_name: ProfileName = "recovery" if in_recovery else "tool_call"
                reply = self._call_model(messages, tools=tools, profile_name=profile_name)

                if isinstance(self.client, OllamaClient) and self.client.last_metrics is not None:
                    m = self.client.last_metrics
                    total_prompt_tokens += m.prompt_tokens
                    total_eval_tokens += m.eval_tokens
                    if m.tokens_per_sec > 0:
                        last_tps = m.tokens_per_sec

                messages.append(reply)
                in_recovery = False

                tool_calls = reply.get("tool_calls") or []
                if not tool_calls:
                    answer = reply.get("content", "").strip()
                    elapsed = _elapsed_ms()
                    self.last_run_metrics = {
                        "prompt_tokens": total_prompt_tokens,
                        "eval_tokens": total_eval_tokens,
                        "tokens_per_sec": last_tps,
                        "tools_routed": len(routed_names),
                        "tools_total": total_tools,
                        "steps": steps_used,
                        "duration_ms": elapsed,
                    }
                    self.conversation.add_turn(
                        goal,
                        answer,
                        tools_summary=", ".join(completed_summaries[-6:]),
                    )
                    if self.store is not None and task_id is not None:
                        self.store.finish_task(
                            task_id=task_id,
                            status="completed",
                            final_answer=answer,
                            total_steps=steps_used,
                            duration_ms=elapsed,
                            prompt_tokens=total_prompt_tokens,
                            eval_tokens=total_eval_tokens,
                            tools_routed=len(routed_names),
                            tools_total=total_tools,
                        )
                    self._emit({"type": "metrics", **self.last_run_metrics})
                    self._emit({"type": "answer", "content": answer, "steps": steps_used})
                    return answer

                for call in tool_calls:
                    cancelled = _check_handoff_or_cancelled()
                    if cancelled is not None:
                        return cancelled

                    fn = call["function"]
                    name = fn["name"]
                    raw_args = fn.get("arguments", {}) or {}
                    signature = json.dumps(
                        {"name": name, "args": raw_args},
                        sort_keys=True,
                        ensure_ascii=False,
                    )

                    if signature == last_call_signature:
                        same_call_streak += 1
                    else:
                        last_call_signature = signature
                        same_call_streak = 1

                    outcome: dict[str, Any]
                    if signature == last_blocked_signature or same_call_streak >= 3:
                        outcome = {
                            "ok": False,
                            "error": (
                                "Repeated identical tool call blocked by loop guard. "
                                "Do NOT call the same tool with the same arguments again; "
                                "try a different tool or explain clearly to the user."
                            ),
                            "risk_level": None,
                            "decision": "loop_guard_blocked",
                            "duration_ms": 0,
                        }
                    else:
                        if self.handoff is not None and name in _SCREEN_CONTROL_TOOLS:
                            self.handoff.activate_screen_control(f"Running {name.replace('_', ' ')}")
                        self._emit({"type": "tool_call", "step": step, "tool": name, "args": raw_args})
                        print(f"[Step {step}] Tool call: {name}({raw_args})")
                        outcome = self.registry.execute(
                            name, raw_args, self.permissions
                        )
                        status = "OK" if outcome.get("ok") else "ERROR"
                        self.session_state.record_tool_outcome(name, raw_args, outcome)

                        # Dynamic tool expansion when discover_tools returns new matching tools
                        if name == "discover_tools" and outcome.get("ok"):
                            discovered = outcome.get("result") or []
                            if isinstance(discovered, list):
                                for item in discovered:
                                    tname = item.get("name") if isinstance(item, dict) else None
                                    if isinstance(tname, str) and self.registry.get_spec(tname):
                                        extra_tools.add(tname)
                                routed_names = self.tool_router.route(
                                    goal,
                                    session_state=self.session_state,
                                    plan_categories=plan_categories,
                                    extra_tools=extra_tools,
                                )
                                tools = self.registry.to_ollama_tools(routed_names)

                        if outcome.get("ok"):
                            ver_tag = " [verified]" if outcome.get("verified") else ""
                            completed_summaries.append(f"{name}{ver_tag}")
                        else:
                            in_recovery = True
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
                            "content": compact_tool_outcome(outcome),
                        }
                    )

                    # Trigger targeted dynamic replanning once on recoverable multi-step failure
                    if (
                        not outcome.get("ok")
                        and plan is not None
                        and self.planner is not None
                        and not replanned
                        and outcome.get("decision") not in {"policy_blocked", "user_denied", "loop_guard_blocked"}
                        and "permission" not in str(outcome.get("error", "")).lower()
                    ):
                        replanned = True
                        try:
                            revised = self.planner.replan(
                                goal,
                                completed_steps=completed_summaries,
                                failure_reason=str(outcome.get("error", "")),
                            )
                            formatted_replan = self._format_plan(revised)
                            self._emit({"type": "plan", "plan": f"[REVISED]\n{formatted_replan}"})
                            messages.append(
                                {
                                    "role": "system",
                                    "content": f"Revised plan after error:\n{formatted_replan}",
                                }
                            )
                        except Exception:
                            pass

            stop_msg = (
                f"Stopped after {self.max_steps} steps before finishing. "
                "Check the step log above for what completed."
            )
            elapsed = _elapsed_ms()
            if self.store is not None and task_id is not None:
                self.store.finish_task(
                    task_id=task_id,
                    status="max_steps",
                    final_answer=stop_msg,
                    total_steps=steps_used,
                    duration_ms=elapsed,
                    prompt_tokens=total_prompt_tokens,
                    eval_tokens=total_eval_tokens,
                    tools_routed=len(routed_names),
                    tools_total=total_tools,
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
                    prompt_tokens=total_prompt_tokens,
                    eval_tokens=total_eval_tokens,
                    tools_routed=len(routed_names),
                    tools_total=total_tools,
                )
            self._emit({"type": "error", "error": str(exc)})
            raise
        finally:
            if self.handoff is not None and not self.handoff.is_cancelled():
                self.handoff.end_agent_control()
