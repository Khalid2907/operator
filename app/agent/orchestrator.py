import json
import os
import re
import time
from collections import deque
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
from app.personal_voice.engine import PersonalVoiceEngine
from app.security.permissions import PermissionChecker
from app.security.redactor import SecretRedactor, get_default_redactor
from app.security.untrusted import fence_tool_output_for_model, is_web_taint_source_tool
from app.skills.loader import SkillRegistry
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

_TOOL_CALL_TAG_RE = re.compile(r"<tool_call>\s*(\{[\s\S]*?\})\s*</tool_call>", re.IGNORECASE)
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", re.IGNORECASE)

# Hard per-turn cap for read/memory/status tools so small local models cannot spiral
# into repetitive hallucinated queries with slightly varied arguments.
_READ_TOOL_PER_TURN_CAP: dict[str, int] = {
    "recall_memory": 2,
    "check_computer_permissions": 2,
    "get_active_window": 3,
    "list_windows": 2,
    "list_applications": 2,
}


def _needs_planning(goal: str) -> bool:
    """Skip the separate Planner LLM call on short/direct requests to cut latency."""
    lowered = f" {goal.strip().lower()} "
    if len(goal.split()) >= 18:
        return True
    return any(hint in lowered for hint in _MULTI_STEP_HINTS)


def detect_ping_pong_cycle(recent_signatures: list[str]) -> int | None:
    """Detect A->B->A->B (period 2) or A->B->C->A->B->C (period 3) tool oscillation cycles."""
    n = len(recent_signatures)
    if n >= 4:
        tail4 = recent_signatures[-4:]
        if tail4[0] == tail4[2] and tail4[1] == tail4[3] and tail4[0] != tail4[1]:
            return 2
    if n >= 6:
        tail6 = recent_signatures[-6:]
        if tail6[:3] == tail6[3:] and len(set(tail6[:3])) > 1:
            return 3
    return None


def extract_plain_text_tool_calls(
    content: str,
    allowed_tools: set[str],
) -> list[dict[str, Any]]:
    """Rescue leaked JSON or `<tool_call>{...}</tool_call>` payloads emitted in plain assistant text.

    Only promotes calls targeting an actually registered tool name with a valid JSON dict body.
    """
    text = (content or "").strip()
    if not text or "{" not in text or '"name"' not in text:
        return []

    candidates: list[str] = []
    tag_matches = _TOOL_CALL_TAG_RE.findall(text)
    if tag_matches:
        candidates.extend(tag_matches)
    else:
        fence_matches = _FENCED_JSON_RE.findall(text)
        if fence_matches:
            candidates.extend(fence_matches)
        elif text.startswith("{") and text.endswith("}"):
            candidates.append(text)

    promoted: list[dict[str, Any]] = []
    for raw in candidates[:3]:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(parsed, dict):
            continue
        name = parsed.get("name")
        if not isinstance(name, str) or name not in allowed_tools:
            continue
        args = parsed.get("arguments", {})
        if args is None:
            args = {}
        if not isinstance(args, dict):
            continue
        promoted.append({"function": {"name": name, "arguments": args}})
    return promoted


class Orchestrator:
    """Runs plan-then-execute with single-system folding, taint/fencing, verification & recovery."""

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
        personal_voice: PersonalVoiceEngine | None = None,
        skills: SkillRegistry | None = None,
        redactor: SecretRedactor | None = None,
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
        self.personal_voice = personal_voice
        self.skills = skills
        self.redactor = redactor or get_default_redactor()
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
        """Execute a task with dynamic tool routing, single-system folding, taint fencing, and recovery."""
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
                behind = front.get("target_app_behind_rivo")
                if front.get("is_rivo_self") and isinstance(behind, dict) and behind.get("app"):
                    app_name = str(behind.get("app", ""))
                    win_title = str(behind.get("title", ""))
                    self.session_state.active_app = app_name
                    if win_title:
                        self.session_state.active_window_title = win_title
                    win_part = f" | Window: {win_title}" if win_title else ""
                    live_screen_line = (
                        f"User desktop app behind Rivo HUD: App={app_name}{win_part} "
                        "(do NOT focus Python/Rivo itself)"
                    )
                else:
                    app_name = str((front.get("app") or {}).get("name", ""))
                    win_title = str(front.get("window_title", ""))
                    if app_name and app_name not in {"Rivo", "Python"}:
                        self.session_state.active_app = app_name
                        if win_title:
                            self.session_state.active_window_title = win_title
                        win_part = f" | Window: {win_title}" if win_title else ""
                        live_screen_line = f"Live desktop focus right now: App={app_name}{win_part}"
            except Exception:
                pass

        # Single-System-Message Folding: Qwen 3.5 chat templates degrade when multiple
        # `role: "system"` messages appear after index 0, so merge all system context into messages[0].
        system_sections: list[str] = [self.system_prompt]
        if self.personal_voice is not None:
            voice_ctx = self.personal_voice.format_style_context(goal)
            if voice_ctx:
                system_sections.append(voice_ctx)
        if self.memory is not None:
            mem_ctx = self.memory.format_context(query=goal)
            if mem_ctx:
                system_sections.append(mem_ctx)
        if self.skills is not None:
            skills_catalog = self.skills.format_catalog()
            if skills_catalog:
                system_sections.append(skills_catalog)
        if live_screen_line:
            system_sections.append(live_screen_line)
        session_ctx = self.session_state.format_prompt_context()
        if session_ctx:
            system_sections.append(session_ctx)
        if plan is not None and any(step.tool != "none" for step in plan.steps):
            system_sections.append(
                "EXECUTION PLAN (follow as a guide, adjusting if tool outputs show something different):\n"
                f"{self._format_plan(plan)}"
            )

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": "\n\n".join(system_sections)},
        ]

        # Inject bounded multi-turn history for natural follow-up instructions
        prior_msgs = self.conversation.to_messages()
        if prior_msgs:
            messages.extend(prior_msgs)

        messages.append({"role": "user", "content": goal})

        # Dynamic intent-based tool routing (cuts 55+ schemas to ~8-12 relevant schemas)
        all_registered = set(self.registry.list_tools())
        total_tools = len(all_registered)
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
        recent_signatures: deque[str] = deque(maxlen=12)
        tool_name_counts: dict[str, int] = {}
        turn_tainted = False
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

                tool_calls = reply.get("tool_calls") or []
                if not tool_calls:
                    # Plain-text tool-call repair promoter for local 4B models that leak raw JSON
                    promoted = extract_plain_text_tool_calls(
                        str(reply.get("content") or ""),
                        all_registered,
                    )
                    if promoted:
                        tool_calls = promoted
                        reply = {**reply, "tool_calls": promoted}

                messages.append(reply)
                in_recovery = False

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
                        "turn_tainted": turn_tainted,
                    }
                    self.conversation.add_turn(
                        goal,
                        answer,
                        tools_summary=", ".join(completed_summaries[-6:]),
                    )
                    if self.personal_voice is not None:
                        try:
                            self.personal_voice.record_live_interaction(goal, answer)
                        except Exception:
                            pass
                    if self.store is not None and task_id is not None:
                        self.store.finish_task(
                            task_id=task_id,
                            status="completed",
                            final_answer=self.redactor.redact_text(answer),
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

                    recent_signatures.append(signature)
                    ping_pong_period = detect_ping_pong_cycle(list(recent_signatures))
                    read_cap = _READ_TOOL_PER_TURN_CAP.get(name)
                    per_tool_cap_exceeded = (
                        read_cap is not None and tool_name_counts.get(name, 0) >= read_cap
                    )

                    outcome: dict[str, Any]
                    if (
                        signature == last_blocked_signature
                        or same_call_streak >= 3
                        or ping_pong_period is not None
                        or per_tool_cap_exceeded
                    ):
                        if per_tool_cap_exceeded:
                            reason_detail = (
                                f"Tool '{name}' was already called {read_cap} times in this turn."
                            )
                        elif ping_pong_period is not None:
                            reason_detail = f"Ping-pong oscillation cycle (period {ping_pong_period}) detected."
                        else:
                            reason_detail = "Repeated identical tool call blocked by loop guard."
                        outcome = {
                            "ok": False,
                            "error": (
                                f"{reason_detail} Stop calling '{name}' and reply directly to the user "
                                "with the information you already have, or ask clearly for the next instruction."
                            ),
                            "risk_level": None,
                            "decision": "loop_guard_blocked",
                            "duration_ms": 0,
                        }
                        safe_args_for_ui = self.redactor.redact_value(raw_args)
                        self._emit({"type": "tool_call", "step": step, "tool": name, "args": safe_args_for_ui})
                        self._emit({"type": "tool_result", "step": step, "tool": name, "outcome": outcome})
                        print(f"[Step {step}] Loop guard blocked: {name}({safe_args_for_ui}) -> {reason_detail}")
                    else:
                        tool_name_counts[name] = tool_name_counts.get(name, 0) + 1
                        if self.handoff is not None and name in _SCREEN_CONTROL_TOOLS:
                            self.handoff.activate_screen_control(f"Running {name.replace('_', ' ')}")
                        safe_args_for_ui = self.redactor.redact_value(raw_args)
                        self._emit({"type": "tool_call", "step": step, "tool": name, "args": safe_args_for_ui})
                        print(f"[Step {step}] Tool call: {name}({safe_args_for_ui})")
                        outcome = self.registry.execute(
                            name,
                            raw_args,
                            self.permissions,
                            turn_tainted=turn_tainted,
                        )
                        status = "OK" if outcome.get("ok") else "ERROR"
                        self.session_state.record_tool_outcome(name, raw_args, outcome)

                        if is_web_taint_source_tool(name) and outcome.get("ok"):
                            turn_tainted = True

                        # Stage-1 loop warning on 2nd consecutive identical call before hard-blocking on 3rd
                        if same_call_streak == 2 and outcome.get("ok"):
                            outcome = {
                                **outcome,
                                "loop_warning": (
                                    "Notice: you just ran this exact tool with identical arguments twice. "
                                    "Do not call it a third time; move to the next step or answer the user."
                                ),
                            }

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

                        redacted_outcome = self.redactor.redact_value(outcome)
                        self._emit({"type": "tool_result", "step": step, "tool": name, "outcome": redacted_outcome})
                        print(
                            f"[Step {step}] Result ({status}, {outcome.get('duration_ms', 0)}ms): "
                            f"{redacted_outcome}"
                        )
                        if (not outcome.get("ok")) or outcome.get("risk_level") == "approval_required":
                            last_blocked_signature = signature
                        else:
                            last_blocked_signature = None

                    redacted_for_log = self.redactor.redact_value(outcome)
                    if self.store is not None and task_id is not None:
                        self.store.log_tool_event(
                            task_id=task_id,
                            step_number=step,
                            tool_name=name,
                            arguments=self.redactor.redact_value(raw_args),
                            risk_level=outcome.get("risk_level"),
                            decision=outcome.get("decision"),
                            ok=bool(outcome.get("ok")),
                            result=redacted_for_log.get("result", redacted_for_log.get("error")),
                            duration_ms=int(outcome.get("duration_ms", 0)),
                        )

                    compact_payload = compact_tool_outcome(redacted_for_log)
                    fenced_payload = fence_tool_output_for_model(name, compact_payload)
                    messages.append(
                        {
                            "role": "tool",
                            "content": fenced_payload,
                        }
                    )

                    # Trigger targeted dynamic replanning once on recoverable multi-step failure.
                    # Sent as a `user` runtime update (not a mid-conversation `system` message!).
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
                                    "role": "user",
                                    "content": f"[RUNTIME PLAN UPDATE]\nRevised plan after error:\n{formatted_replan}",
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
                    final_answer=self.redactor.redact_text(str(exc)),
                    total_steps=steps_used,
                    duration_ms=_elapsed_ms(),
                    prompt_tokens=total_prompt_tokens,
                    eval_tokens=total_eval_tokens,
                    tools_routed=len(routed_names),
                    tools_total=total_tools,
                )
            self._emit({"type": "error", "error": self.redactor.redact_text(str(exc))})
            raise
        finally:
            if self.handoff is not None and not self.handoff.is_cancelled():
                self.handoff.end_agent_control()
