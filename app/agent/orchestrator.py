import json
import os
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any, Protocol

from app.agent.context import ConversationBuffer, compact_tool_outcome
from app.agent.memory import MemoryManager
from app.agent.planner import Planner
from app.agent.receipts import args_digest, build_receipt
from app.agent.task_runtime import (
    IDEMPOTENT_GUARD_CAPABILITIES,
    StructuredTaskListOutcome,
    TaskGraph,
    TaskGraphError,
    goal_scope_id,
    make_idempotency_key,
)
from app.agent.trace import TraceRecorder
from app.computer.handoff import HandoffController
from app.computer.perception import PerceptionEngine
from app.computer.prefetch import ScreenContextPrefetcher
from app.computer.session_state import ComputerSessionState
from app.computer.task_queue import ListResult, TaskList, split
from app.computer.task_queue import report as task_list_report
from app.llm.profiles import ProfileName, get_profile
from app.llm.provider import ModelProvider, provider_for_client
from app.llm.router import ModelRouter
from app.llm.schemas import ExecutionPlan
from app.memory.hooks import VerifiedOutcomeMemoryHook
from app.personal_voice.engine import PersonalVoiceEngine
from app.security.capabilities import infer_capabilities
from app.security.permissions import PermissionChecker
from app.security.redactor import SecretRedactor, get_default_redactor
from app.security.untrusted import fence_tool_output_for_model, is_web_taint_source_tool
from app.skills.loader import SkillRegistry
from app.storage.database import TaskStore
from app.tools.registry import ToolRegistry
from app.tools.router import ToolRouter
from app.voice.semantic_vad import is_guide_intent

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
    "compare",
    "research",
    "report",
    "summarize all",
    "step by step",
    "multi-step",
    "first ",
)

_RESUME_HINTS = re.compile(
    r"^\s*(?:continue|resume)(?:\s+(?:where\s+(?:you|we)\s+stopped|last\s+task|the\s+task|it|now))?\s*[.!?]*$",
    re.IGNORECASE,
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

_DESKTOP_DEICTICS = re.compile(
    r"\b(?:screen|window|this app|here|button|click|discord|safari|chrome|finder|notes|calculator|handoff|visible)\b",
    re.IGNORECASE,
)

_TOOL_CALL_TAG_RE = re.compile(r"<tool_call>\s*(\{[\s\S]*?\})\s*</tool_call>", re.IGNORECASE)
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", re.IGNORECASE)

_READ_TOOL_PER_TURN_CAP: dict[str, int] = {
    "recall_memory": 2,
    "check_computer_permissions": 2,
    "get_active_window": 3,
    "list_windows": 2,
    "list_applications": 2,
    "search_files": 2,
}


def _needs_planning(goal: str) -> bool:
    """Use structured LLM planning for genuine multi-step tasks; skip redundant calls on single deterministic workflows."""
    lowered = f" {goal.strip().lower()} "
    # Deterministic folder organization already has plan_directory_organization -> execute_directory_organization
    if any(w in lowered for w in (" organize ", " organizing ", " sort ", " sorting ")) and any(
        w in lowered for w in (" download", " folder", " directory", " desktop", " documents", " fixture")
    ):
        return False
    if len(goal.split()) >= 18:
        return True
    return any(hint in lowered for hint in _MULTI_STEP_HINTS)


def _recovery_hint_for_error(error_type: str, tool_name: str, error_text: str) -> str:
    """Generate cause-specific recovery instructions instead of one generic hint."""
    if error_type == "os_permission_required":
        return (
            "A macOS Privacy & Security permission is missing for Rivo (NOT the target app). "
            "Do NOT retry this tool; clearly report the exact macOS System Settings pane needed for Rivo."
        )
    if error_type == "not_found":
        return (
            f"Target was not found in '{tool_name}'. Search with search_files or inspect_directory "
            "(check workspace, Downloads, Desktop, or Documents), or report honestly if it does not exist."
        )
    if error_type == "scope_denied":
        return (
            "That path is outside authorized folders or is a protected sensitive location. "
            "Do NOT bypass it; explain the authorized folders (workspace, Downloads, Desktop, Documents) clearly."
        )
    if error_type == "already_exists":
        return (
            "Target already exists — never overwrite silently. Choose a non-colliding filename or report the conflict."
        )
    if error_type == "invalid_arguments":
        return "Correct the exact required parameter names/types listed in the error before retrying once."
    if error_type == "ui_not_found":
        return (
            "UI element was not found. Refresh perception with capture_screen or inspect_accessibility_tree "
            "before trying an alternative target."
        )
    if error_type == "timeout":
        return "The operation timed out. Inspect current state before retrying once or report the timeout."
    if error_type == "permission_denied":
        return "Action was denied by user or security policy. Respect the denial and summarize clearly."
    return (
        f"Inspect the error from '{tool_name}' carefully ({error_text[:100]}). "
        "Change strategy rather than repeating the same call, and never claim an action succeeded without evidence."
    )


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
    """Rescue leaked JSON or `<tool_call>{...}</tool_call>` payloads emitted in plain assistant text."""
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
    """Autonomous OBSERVE->UNDERSTAND->PLAN->EXECUTE->VERIFY->RECOVER execution engine."""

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
        memory_hook: VerifiedOutcomeMemoryHook | None = None,
        personal_voice: PersonalVoiceEngine | None = None,
        skills: SkillRegistry | None = None,
        redactor: SecretRedactor | None = None,
        session_state: ComputerSessionState | None = None,
        handoff: HandoffController | None = None,
        perception: PerceptionEngine | None = None,
        prefetcher: ScreenContextPrefetcher | None = None,
        tool_router: ToolRouter | None = None,
        model_router: ModelRouter | None = None,
        provider: ModelProvider | None = None,
        conversation: ConversationBuffer | None = None,
        on_event: EventCallback | None = None,
        max_steps: int | None = None,
        adaptive_think: bool | None = None,
        deadline_seconds: float | None = None,
        token_budget: int | None = None,
        max_tool_retries: int = 3,
    ) -> None:
        self.client = client
        self.registry = registry
        self.permissions = permissions
        self.system_prompt = system_prompt
        self.planner = planner
        self.store = store
        self.memory = memory
        self.memory_hook = memory_hook or (
            VerifiedOutcomeMemoryHook(memory, redactor=redactor) if memory is not None else None
        )
        self.personal_voice = personal_voice
        self.skills = skills
        self.redactor = redactor or get_default_redactor()
        self.session_state = session_state or ComputerSessionState()
        self.handoff = handoff
        self.perception = perception
        self.prefetcher = prefetcher
        self.tool_router = tool_router or ToolRouter(registry, max_tools=14)
        self.model_router = model_router
        self.provider = provider or provider_for_client(client, model_router=model_router)
        self.conversation = conversation or ConversationBuffer(max_turns=6)
        self.on_event = on_event
        self.max_steps = (
            max_steps
            if max_steps is not None
            else int(os.getenv("RIVO_MAX_STEPS", "14"))
        )
        self.adaptive_think = (
            adaptive_think
            if adaptive_think is not None
            else os.getenv("RIVO_ADAPTIVE_THINK", "0").strip() == "1"
        )
        env_deadline = os.getenv("RIVO_TASK_DEADLINE_S", "0").strip()
        self.deadline_seconds = (
            deadline_seconds
            if deadline_seconds is not None
            else (float(env_deadline) if env_deadline else 0.0)
        )
        env_budget = os.getenv("RIVO_TOKEN_BUDGET", "0").strip()
        self.token_budget = (
            token_budget
            if token_budget is not None
            else (int(env_budget) if env_budget else 0)
        )
        self.max_tool_retries = max(1, max_tool_retries)
        self.last_run_metrics: dict[str, Any] = {}
        self.last_trace: TraceRecorder | None = None
        self.last_task_graph: TaskGraph | None = None
        self.last_task_list_result: StructuredTaskListOutcome | None = None
        self._active_trace: TraceRecorder | None = None
        self._resume_scope_id: str | None = None
        self._resume_graph: TaskGraph | None = None
        self._cancel_event = threading.Event()

    def cancel_current_task(self, reason: str = "Cancelled by user") -> None:
        """Immediately signal cancellation to in-flight tools and the active agent loop."""
        self._cancel_event.set()
        if self.handoff is not None:
            self.handoff.cancel(reason)

    def reset_conversation(self) -> None:
        """Clear multi-turn conversation buffer and temporary session state."""
        self.conversation.clear()
        self.session_state = ComputerSessionState()

    def _emit(self, event: dict[str, Any]) -> None:
        trace = self._active_trace
        if trace is not None:
            try:
                trace.record(event)
            except Exception:
                pass
        if self.on_event is not None:
            self.on_event(event)

    def _format_plan(self, plan: ExecutionPlan) -> str:
        lines = [f"Goal: {plan.goal}"]
        for step in plan.steps:
            status_tag = f" ({step.status})" if step.status != "pending" else ""
            if step.tool == "none":
                lines.append(f"  {step.step_number}. (direct response){status_tag} {step.action}")
            else:
                flag = " [APPROVAL]" if step.requires_approval else ""
                req = f":{step.required_tool}" if step.required_tool else ""
                lines.append(f"  {step.step_number}. [{step.tool}{req}]{flag}{status_tag} {step.action}")
        return "\n".join(lines)

    def _select_model(self, role: str, *, goal: str, tools_attached: bool) -> str | None:
        if self.model_router is None or self.provider is None:
            return None
        choice = self.model_router.select(role, goal=goal, tools_attached=tools_attached)  # type: ignore[arg-type]
        return choice.model

    def _call_model(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        profile_name: ProfileName,
        goal: str = "",
        stream_tokens: bool = False,
        voice_origin: bool = False,
        navigation_mode: str | None = None,
    ) -> dict[str, Any]:
        profile = get_profile(profile_name, adaptive_think=self.adaptive_think)
        if self.provider is not None:
            has_tools = bool(tools)
            if profile_name == "recovery":
                role = "recovery"
            elif profile_name == "guide" or navigation_mode == "guide":
                role = "guide"
            elif self.model_router is not None:
                role = self.model_router.classify_goal_role(
                    goal,
                    has_tools=has_tools,
                    voice_origin=voice_origin,
                    navigation_mode=navigation_mode,
                )
            else:
                role = "voice_control" if voice_origin else "tool_call"
            chosen_model = self._select_model(role, goal=goal, tools_attached=has_tools)
            token_cb = (
                (lambda chunk: self._emit({"type": "token", "text": chunk}))
                if stream_tokens and self.on_event is not None
                else None
            )
            return self.provider.chat_with_profile(
                messages,
                tools=tools if tools else None,
                profile=profile,
                model=chosen_model,
                on_token=token_cb,
            )
        return self.client.chat_messages(
            messages,
            tools=tools or [],
            think=profile.think,
        )

    def resume_last_task(self) -> str:
        """Resume the most recent cancelled/interrupted/max_steps task from its SQLite checkpoint."""
        if self.store is None:
            return "No task store attached — cannot resume a previous task."
        cp = self.store.get_latest_resumable_checkpoint()
        if cp is None:
            return "There is no interrupted or paused task to resume."
        snap = dict(cp.get("session_snapshot") or {})
        self._resume_scope_id = str(snap.pop("_idempotency_scope", "") or "") or goal_scope_id(str(cp.get("goal") or ""))
        raw_graph = snap.pop("_task_graph", None)
        if isinstance(raw_graph, dict) and raw_graph.get("steps"):
            try:
                self._resume_graph = TaskGraph.from_dict(raw_graph)
            except TaskGraphError:
                self._resume_graph = None
        else:
            self._resume_graph = None
        self.session_state.restore_snapshot(snap)
        prior_done = cp.get("completed_steps") or []
        prior_err = cp.get("last_error") or ""
        resume_prompt = (
            f"Resume this interrupted task from where it stopped: {cp['goal']}\n"
            f"Already completed steps: {', '.join(prior_done) if prior_done else 'none'}.\n"
            + (f"Previous blocker/error: {prior_err}\n" if prior_err else "")
            + "Continue cleanly without repeating already completed destructive actions."
        )
        self.store.clear_checkpoint(int(cp["task_id"]))
        return self.run(resume_prompt)

    def run_structured(self, goal: str, *, voice_origin: bool = False) -> dict[str, Any]:
        """Run a goal and return both the human answer and structured runtime evidence."""
        self.last_task_list_result = None
        answer = self.run(goal, voice_origin=voice_origin)
        return {
            "goal": goal,
            "answer": answer,
            "status": str(self.last_run_metrics.get("status") or "completed"),
            "metrics": dict(self.last_run_metrics),
            "task_graph": self.last_task_graph.to_dict() if self.last_task_graph is not None else None,
            "task_list": self.last_task_list_result.to_dict() if self.last_task_list_result is not None else None,
            "trace_summary": self.last_trace.summary() if self.last_trace is not None else None,
        }

    def run(self, goal: str, *, voice_origin: bool = False) -> str:
        """Execute a task, or a Freefall-style task list, with OBSERVE->PLAN->EXECUTE->VERIFY->RECOVER.

        A numbered/bulleted goal ("1. ...\n2. ...\nkeep going if one fails") is
        split into independent tasks run in order (each with its own planner run
        and confirmation rules). A stop, a declined confirmation, or a task that
        ends by asking the user a question stops the list unless it says
        "keep going if one fails".
        """
        # Resume check (top-level only; _run_one never re-checks, so resume
        # prompts inside a task list cannot recurse).
        if _RESUME_HINTS.match(goal) and self.store is not None:
            cp = self.store.get_latest_resumable_checkpoint()
            if cp is not None:
                return self.resume_last_task()

        # Freefall-style multi-task list.
        task_list = split(goal)
        if task_list is not None and len(task_list.items) >= 2:
            return self._run_task_list(goal, task_list)

        return self._run_one(goal, voice_origin=voice_origin)

    def _run_task_list(self, goal: str, task_list: TaskList) -> str:
        """Run each task of a Freefall task list in order, recording structured outcomes."""
        ran: list[tuple[str, str]] = []
        not_run: list[str] = []
        per_task: list[dict[str, Any]] = []
        why = ""
        for i, text in enumerate(task_list.items):
            if self._cancel_event.is_set():
                not_run = task_list.items[i:]
                why = "stopped"
                break
            try:
                answer = self._run_one(text)
                run_status = str(self.last_run_metrics.get("status") or "completed")
                item_outcome = "done" if run_status == "completed" else (
                    "stopped" if run_status == "cancelled" else "failed"
                )
                ran.append((text, item_outcome))
                per_task.append(
                    {
                        "index": i,
                        "task": text,
                        "status": item_outcome,
                        "run_status": run_status,
                        "answer": answer,
                        "metrics": dict(self.last_run_metrics),
                    }
                )
                self._emit(
                    {
                        "type": "task_list_step",
                        "index": i,
                        "task": text,
                        "status": item_outcome,
                        "answer": answer,
                    }
                )
                if item_outcome != "done" and not task_list.keep_going:
                    not_run = task_list.items[i + 1 :]
                    why = "stopped" if item_outcome == "stopped" else f"task {i + 1} did not finish"
                    break
            except Exception as exc:
                ran.append((text, "failed"))
                per_task.append(
                    {
                        "index": i,
                        "task": text,
                        "status": "failed",
                        "run_status": "failed",
                        "error": str(exc),
                    }
                )
                self._emit(
                    {
                        "type": "task_list_step",
                        "index": i,
                        "task": text,
                        "status": "failed",
                        "error": str(exc),
                    }
                )
                if not task_list.keep_going:
                    not_run = task_list.items[i + 1 :]
                    why = f"task {i + 1} did not finish"
                    break
        result = ListResult(ran=ran, not_run=not_run, why=why)
        summary_report = task_list_report(result, len(task_list.items))
        self.last_task_list_result = StructuredTaskListOutcome(
            total=len(task_list.items),
            ok=result.ok,
            why=why,
            items=per_task,
            not_run=list(not_run),
            report=summary_report,
        )
        return summary_report

    def _run_one(self, goal: str, *, voice_origin: bool = False) -> str:
        """Execute a single task with OBSERVE->PLAN->EXECUTE->VERIFY->RECOVER and checkpointing."""
        self._cancel_event.clear()
        started = time.perf_counter()
        trace = TraceRecorder(goal, redactor=self.redactor)
        self.last_trace = trace
        self._active_trace = trace
        active_nav_mode = self.handoff.navigation_mode if self.handoff is not None else None
        effective_guide = (active_nav_mode == "guide") or is_guide_intent(goal)
        prefetch_hit = False

        def _elapsed_ms() -> int:
            return int((time.perf_counter() - started) * 1000)

        def _finish_trace(status: str, answer: str, metrics: dict[str, Any]) -> None:
            if trace is self._active_trace:
                trace.finish(status=status, answer=answer, metrics=metrics)
                self.last_trace = trace
                self._active_trace = None

        # 1. Dynamic intent-based tool routing FIRST so we know whether screen perception is needed
        all_registered = set(self.registry.list_tools())
        total_tools = len(all_registered)
        extra_tools: set[str] = set()
        plan: ExecutionPlan | None = None
        task_graph: TaskGraph | None = self._resume_graph
        self._resume_graph = None
        scope_id = self._resume_scope_id or goal_scope_id(goal)
        self._resume_scope_id = None
        plan_json: str | None = None
        plan_categories: list[str] = []

        if task_graph is None and self.planner is not None and _needs_planning(goal):
            try:
                plan_model = self._select_model("planning", goal=goal, tools_attached=False)
                plan = (
                    self.planner.create_plan(goal, model=plan_model)
                    if plan_model is not None
                    else self.planner.create_plan(goal)
                )
                plan_json = plan.model_dump_json()
                plan_categories = [s.tool for s in plan.steps if s.tool != "none"]
                for s in plan.steps:
                    if s.required_tool and s.required_tool in all_registered:
                        extra_tools.add(s.required_tool)
                try:
                    task_graph = TaskGraph.from_execution_plan(plan)
                except TaskGraphError as gexc:
                    self._emit({"type": "plan_error", "error": f"Invalid plan dependency graph: {gexc}"})
                    task_graph = None
                formatted_plan = self._format_plan(plan)
                self._emit({"type": "plan", "plan": formatted_plan})
                self._emit(
                    {
                        "type": "plan_progress",
                        **(task_graph.progress_dict() if task_graph is not None else plan.progress_dict()),
                    }
                )
                print("\n[PLAN]")
                print(formatted_plan)
                print()
            except Exception as exc:
                self._emit({"type": "plan_error", "error": str(exc)})
                print(f"[PLAN] Skipped planning due to error: {exc}\n")
        elif task_graph is not None:
            plan_categories = [s.tool for s in task_graph.steps if s.tool != "none"]
            for s in task_graph.steps:
                if s.required_tool and s.required_tool in all_registered:
                    extra_tools.add(s.required_tool)
            self._emit({"type": "plan_progress", **task_graph.progress_dict()})

        self.last_task_graph = task_graph

        if effective_guide:
            for guide_tool in ("annotate_screen", "inspect_accessibility_tree", "ground_ui_target"):
                if guide_tool in all_registered:
                    extra_tools.add(guide_tool)

        routed_names = self.tool_router.route(
            goal,
            session_state=self.session_state,
            plan_categories=plan_categories,
            extra_tools=extra_tools,
        )
        tools = self.registry.to_ollama_tools(routed_names)

        task_id: int | None = None
        if self.store is not None:
            task_id = self.store.start_task(
                goal=goal,
                model=self.client.model,
                plan_json=plan_json,
            )
            if task_graph is not None:
                self.store.upsert_task_steps(task_id, task_graph.to_dict()["steps"])

        if self.handoff is not None:
            self.handoff.begin_agent_control(goal)

        # 2. Conditional live desktop observation: prefer speculative prefetcher (~0ms hit)
        #    warmed during speech onset, falling back to direct PerceptionEngine lookup.
        live_screen_line = ""
        needs_screen_obs = bool(
            (self.perception is not None or self.prefetcher is not None)
            and (
                effective_guide
                or (set(routed_names) & _SCREEN_CONTROL_TOOLS)
                or _DESKTOP_DEICTICS.search(goal)
            )
        )
        if needs_screen_obs:
            prefetched = self.prefetcher.consume_fresh() if self.prefetcher is not None else None
            if prefetched is not None and prefetched.active_app:
                prefetch_hit = True
                self.session_state.active_app = prefetched.active_app
                if prefetched.window_title:
                    self.session_state.active_window_title = prefetched.window_title
                live_screen_line = prefetched.format_prompt_block()
            elif self.perception is not None:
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

        # 3. Single-System-Message Folding (optimal for Qwen 3.5 chat templates)
        system_sections: list[str] = [self.system_prompt]
        if effective_guide:
            system_sections.append(
                "[ACTIVE NAVIGATION MODE: GUIDE]\n"
                "Show and point only. Use inspect_accessibility_tree / ground_ui_target and annotate_screen "
                "to highlight the target visually. NEVER click, type, scroll, or mutate the desktop."
            )
        elif active_nav_mode:
            system_sections.append(f"[ACTIVE NAVIGATION MODE: {active_nav_mode.upper()}]")
        if voice_origin:
            system_sections.append(
                "[VOICE INTERACTION]\n"
                "The user spoke this request aloud. Keep the final answer concise (1-2 natural spoken sentences), "
                "skip markdown tables/URLs/pixel coordinates, and state only verified outcomes."
            )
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
                "EXECUTION PLAN (follow step by step, verifying each step and adjusting if outputs differ):\n"
                f"{self._format_plan(plan)}"
            )

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": "\n\n".join(system_sections)},
        ]

        prior_msgs = self.conversation.to_messages()
        if prior_msgs:
            messages.extend(prior_msgs)
        messages.append({"role": "user", "content": goal})

        last_blocked_signature: str | None = None
        last_call_signature: str | None = None
        same_call_streak = 0
        consecutive_loop_blocks = 0
        recent_signatures: deque[str] = deque(maxlen=12)
        tool_name_counts: dict[str, int] = {}
        tool_failure_counts: dict[str, int] = {}
        turn_tainted = False
        steps_used = 0
        replanned = False
        in_recovery = False
        recovery_attempts = 0
        verified_actions: int = 0
        failed_actions: int = 0
        blocked_actions: int = 0
        unverified_actions: int = 0
        unverified_tools: list[str] = []
        last_error_text = ""
        completed_summaries: list[str] = []
        run_receipts: list[dict[str, Any]] = []
        total_prompt_tokens = 0
        total_eval_tokens = 0
        last_tps = 0.0

        def _persist_checkpoint(status: str) -> None:
            if self.store is None or task_id is None:
                return
            snap = dict(self.session_state.summary())
            snap["_idempotency_scope"] = scope_id
            if task_graph is not None:
                snap["_task_graph"] = task_graph.to_dict()
                self.store.upsert_task_steps(task_id, task_graph.to_dict()["steps"])
            self.store.save_checkpoint(
                task_id=task_id,
                goal=goal,
                status=status,
                plan_json=plan.model_dump_json() if plan is not None else plan_json,
                completed_steps=completed_summaries,
                session_snapshot=snap,
                last_error=last_error_text,
            )

        def _drain_live_redirects() -> None:
            nonlocal routed_names, tools
            if self.handoff is None:
                return
            redirects = self.handoff.pop_redirects()
            if not redirects:
                return
            for instr in redirects:
                self._emit({"type": "redirect", "instruction": instr})
                messages.append({"role": "user", "content": f"[LIVE VOICE REDIRECT]: {instr}"})
                new_routed = self.tool_router.route(
                    instr,
                    session_state=self.session_state,
                    extra_tools=extra_tools | set(routed_names),
                )
                routed_names = new_routed
                tools = self.registry.to_ollama_tools(routed_names)

        def _check_handoff_or_cancelled() -> str | None:
            cancelled_now = self._cancel_event.is_set()
            if self.handoff is not None and not cancelled_now and not self.handoff.wait_if_paused():
                cancelled_now = True
            if cancelled_now:
                cancel_msg = "Stopped — you have full control. Say 'continue' anytime to resume from checkpoint."
                _persist_checkpoint("cancelled")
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
                _finish_trace("cancelled", cancel_msg, {"steps": steps_used})
                return cancel_msg
            _drain_live_redirects()
            return None

        def _count_outcome(outcome: dict[str, Any], name: str) -> None:
            nonlocal verified_actions, unverified_actions
            if not outcome.get("ok"):
                return
            if not outcome.get("verification_required"):
                return
            if outcome.get("verified"):
                verified_actions += 1
            elif outcome.get("executed", True):
                unverified_actions += 1
                unverified_tools.append(name)

        def _finalize_answer(answer: str, *, status: str = "completed") -> str:
            elapsed = _elapsed_ms()
            effective_status = status
            graph_report = task_graph.completion_report() if task_graph is not None else None
            if effective_status == "completed":
                if graph_report is not None and not graph_report["can_complete"]:
                    effective_status = str(graph_report["recommended_status"])
                elif blocked_actions > 0 and verified_actions == 0:
                    effective_status = "blocked"
                elif unverified_actions > 0:
                    effective_status = "partial"

            verification_warning = ""
            if unverified_actions:
                names = ", ".join(dict.fromkeys(unverified_tools))
                verification_warning = (
                    f"{unverified_actions} consequential action(s) ran without verification "
                    f"evidence ({names}). Treat their outcome as unconfirmed."
                )
                if answer:
                    answer = f"{answer.rstrip()}\n\nVerification note: {verification_warning}"
            elif graph_report is not None and not graph_report["can_complete"] and effective_status in {"partial", "blocked"}:
                rem = graph_report.get("remaining_steps") or []
                blk = graph_report.get("blocked_steps") or []
                fld = graph_report.get("failed_steps") or []
                parts = []
                if blk:
                    parts.append(f"blocked={','.join(blk)}")
                if fld:
                    parts.append(f"failed={','.join(fld)}")
                if rem:
                    parts.append(f"remaining={','.join(rem)}")
                if parts:
                    verification_warning = f"Task ended {effective_status} ({'; '.join(parts)})."

            all_verified = (
                failed_actions == 0
                and unverified_actions == 0
                and (graph_report is None or bool(graph_report["can_complete"]))
            )
            self.last_task_graph = task_graph
            self.last_run_metrics = {
                "status": effective_status,
                "prompt_tokens": total_prompt_tokens,
                "eval_tokens": total_eval_tokens,
                "tokens_per_sec": last_tps,
                "tools_routed": len(routed_names),
                "tools_total": total_tools,
                "steps": steps_used,
                "duration_ms": elapsed,
                "turn_tainted": turn_tainted,
                "verified_actions": verified_actions,
                "unverified_actions": unverified_actions,
                "failed_actions": failed_actions,
                "blocked_actions": blocked_actions,
                "all_verified": all_verified,
                "recovery_attempts": recovery_attempts,
                "task_graph_report": graph_report,
                "voice_origin": voice_origin,
                "prefetch_hit": prefetch_hit,
                "navigation_mode": "guide" if effective_guide else (active_nav_mode or "background"),
                "model": self.model_router.last_choice.model if self.model_router else self.client.model,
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
            if self.memory_hook is not None:
                try:
                    self.memory_hook.on_task_finalized(
                        task_id=task_id,
                        goal=goal,
                        status=effective_status,
                        all_verified=all_verified,
                        verified_actions=verified_actions,
                        receipts=run_receipts,
                        turn_tainted=turn_tainted,
                    )
                except Exception:
                    pass
            if self.store is not None and task_id is not None:
                if task_graph is not None:
                    self.store.upsert_task_steps(task_id, task_graph.to_dict()["steps"])
                self.store.finish_task(
                    task_id=task_id,
                    status=effective_status,
                    final_answer=self.redactor.redact_text(answer),
                    total_steps=steps_used,
                    duration_ms=elapsed,
                    prompt_tokens=total_prompt_tokens,
                    eval_tokens=total_eval_tokens,
                    tools_routed=len(routed_names),
                    tools_total=total_tools,
                )
                if effective_status == "completed":
                    self.store.clear_checkpoint(task_id)
                else:
                    _persist_checkpoint(effective_status)
            self._emit(
                {
                    "type": "verification",
                    "status": effective_status,
                    "verified_actions": verified_actions,
                    "unverified_actions": unverified_actions,
                    "failed_actions": failed_actions,
                    "blocked_actions": blocked_actions,
                    "recovery_attempts": recovery_attempts,
                    "all_verified": all_verified,
                    "warning": verification_warning,
                }
            )
            self._emit({"type": "metrics", **self.last_run_metrics})
            self._emit({"type": "answer", "content": answer, "steps": steps_used, "status": effective_status})
            _finish_trace(effective_status, answer, self.last_run_metrics)
            if self.store is not None and task_id is not None:
                try:
                    self.store.save_task_trace(task_id, trace.to_dict())
                except Exception:
                    pass
            return answer

        def _advance_plan_progress(
            tool_name: str,
            outcome: dict[str, Any],
            *,
            matched_step_id: str | None = None,
        ) -> None:
            tool_ok = bool(outcome.get("ok"))
            verified = bool(outcome.get("verified"))
            ver_req = bool(outcome.get("verification_required"))
            blocked = outcome.get("decision") in {"user_denied", "policy_blocked"} or outcome.get("error_type") in {
                "os_permission_required",
                "permission_denied",
                "scope_denied",
            }
            if task_graph is not None:
                target = (
                    task_graph.get_step(matched_step_id)
                    if matched_step_id
                    else task_graph.match_step_for_tool(tool_name)
                )
                if target is not None:
                    task_graph.record_step_outcome(
                        target.step_id,
                        ok=tool_ok,
                        verified=verified,
                        verification_required=ver_req,
                        evidence=str(outcome.get("evidence") or outcome.get("error") or ""),
                        receipt=outcome.get("receipt") if isinstance(outcome.get("receipt"), dict) else None,
                        blocked=blocked,
                    )
                    if self.store is not None and task_id is not None:
                        self.store.upsert_task_steps(task_id, task_graph.to_dict()["steps"])
                    self._emit({"type": "plan_progress", **task_graph.progress_dict()})
                return
            if plan is None:
                return
            nxt = plan.next_pending_step()
            if nxt is None:
                return
            if tool_ok:
                nxt.status = "verified" if verified else "completed"
            else:
                nxt.status = "failed"
            self._emit({"type": "plan_progress", **plan.progress_dict()})

        try:
            for step in range(1, self.max_steps + 1):
                cancelled = _check_handoff_or_cancelled()
                if cancelled is not None:
                    return cancelled

                if self.deadline_seconds > 0 and (time.perf_counter() - started) >= self.deadline_seconds:
                    stop_budget = (
                        f"Stopped: task deadline of {self.deadline_seconds:.0f}s exceeded "
                        f"after {steps_used} step(s). What completed is in the step log."
                    )
                    return _finalize_answer(stop_budget, status="budget_exceeded")
                if self.token_budget > 0 and (total_prompt_tokens + total_eval_tokens) >= self.token_budget:
                    stop_budget = (
                        f"Stopped: token budget of {self.token_budget} reached "
                        f"({total_prompt_tokens + total_eval_tokens} tokens used)."
                    )
                    return _finalize_answer(stop_budget, status="budget_exceeded")

                steps_used = step
                if in_recovery:
                    profile_name: ProfileName = "recovery"
                elif effective_guide:
                    profile_name = "guide"
                elif voice_origin:
                    profile_name = "voice_control"
                else:
                    profile_name = "tool_call"
                reply = self._call_model(
                    messages,
                    tools=tools,
                    profile_name=profile_name,
                    goal=goal,
                    voice_origin=voice_origin,
                    navigation_mode="guide" if effective_guide else active_nav_mode,
                )

                metrics_dict = self.provider.last_metrics_dict() if self.provider is not None else None
                if metrics_dict:
                    total_prompt_tokens += int(metrics_dict.get("prompt_tokens") or 0)
                    total_eval_tokens += int(metrics_dict.get("eval_tokens") or 0)
                    tps = float(metrics_dict.get("tokens_per_sec") or 0.0)
                    if tps > 0:
                        last_tps = tps

                tool_calls = reply.get("tool_calls") or []
                if not tool_calls:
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
                    answer = str(reply.get("content") or "").strip()
                    return _finalize_answer(answer, status="completed")

                # Prepare batch; execute independent safe read-only calls concurrently!
                batch_names = [c["function"]["name"] for c in tool_calls]
                run_parallel = (
                    len(tool_calls) > 1
                    and self.registry.can_run_parallel(batch_names)
                    and len(set(batch_names)) == len(batch_names)
                )
                parallel_outcomes: list[dict[str, Any]] | None = None
                if run_parallel:
                    batch_args = [(c["function"]["name"], c["function"].get("arguments", {}) or {}) for c in tool_calls]
                    for n_i, a_i in batch_args:
                        safe_a = self.redactor.redact_value(a_i)
                        self._emit({"type": "tool_call", "step": step, "tool": n_i, "args": safe_a})
                        print(f"[Step {step}] Tool call (parallel): {n_i}({safe_a})")
                    parallel_outcomes = self.registry.execute_batch(
                        batch_args,
                        self.permissions,
                        turn_tainted=turn_tainted,
                        cancel_event=self._cancel_event,
                    )

                for idx, call in enumerate(tool_calls):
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
                    if parallel_outcomes is not None:
                        tool_name_counts[name] = tool_name_counts.get(name, 0) + 1
                        outcome = parallel_outcomes[idx]
                        self.session_state.record_tool_outcome(name, raw_args, outcome)
                        if outcome.get("ok"):
                            consecutive_loop_blocks = 0
                            _count_outcome(outcome, name)
                            ver_tag = " [verified]" if outcome.get("verified") else ""
                            completed_summaries.append(f"{name}{ver_tag}")
                            _advance_plan_progress(name, outcome)
                        else:
                            failed_actions += 1
                            tool_failure_counts[name] = tool_failure_counts.get(name, 0) + 1
                            in_recovery = True
                            recovery_attempts += 1
                            last_error_text = str(outcome.get("error", ""))
                            _advance_plan_progress(name, outcome)
                        redacted_outcome = self.redactor.redact_value(outcome)
                        self._emit({"type": "tool_result", "step": step, "tool": name, "outcome": redacted_outcome})
                    elif (
                        signature == last_blocked_signature
                        or same_call_streak >= 3
                        or ping_pong_period is not None
                        or per_tool_cap_exceeded
                        or tool_failure_counts.get(name, 0) >= self.max_tool_retries
                    ):
                        consecutive_loop_blocks += 1
                        if tool_failure_counts.get(name, 0) >= self.max_tool_retries:
                            reason_detail = (
                                f"Tool '{name}' reached its per-tool retry limit ({self.max_tool_retries})."
                            )
                        elif per_tool_cap_exceeded:
                            reason_detail = f"Tool '{name}' was already called {read_cap} times in this turn."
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
                            "error_type": "loop_blocked",
                            "risk_level": None,
                            "decision": "loop_guard_blocked",
                            "duration_ms": 0,
                        }
                        safe_args_for_ui = self.redactor.redact_value(raw_args)
                        self._emit({"type": "tool_call", "step": step, "tool": name, "args": safe_args_for_ui})
                        self._emit({"type": "tool_result", "step": step, "tool": name, "outcome": outcome})
                        print(f"[Step {step}] Loop guard blocked: {name}({safe_args_for_ui}) -> {reason_detail}")
                    else:
                        consecutive_loop_blocks = 0
                        tool_name_counts[name] = tool_name_counts.get(name, 0) + 1
                        if self.handoff is not None and name in _SCREEN_CONTROL_TOOLS:
                            self.handoff.activate_screen_control(f"Running {name.replace('_', ' ')}")
                        safe_args_for_ui = self.redactor.redact_value(raw_args)
                        self._emit({"type": "tool_call", "step": step, "tool": name, "args": safe_args_for_ui})
                        print(f"[Step {step}] Tool call: {name}({safe_args_for_ui})")

                        matched_node = task_graph.match_step_for_tool(name) if task_graph is not None else None
                        matched_step_id = matched_node.step_id if matched_node is not None else ""
                        if matched_node is not None and task_graph is not None:
                            task_graph.mark_in_progress(matched_node.step_id)

                        spec_for_idem = self.registry.get_spec(name)
                        call_caps = (
                            set(spec_for_idem.capabilities)
                            if (spec_for_idem is not None and spec_for_idem.capabilities)
                            else set(
                                infer_capabilities(
                                    name,
                                    raw_args,
                                    spec_for_idem.permission_category if spec_for_idem else None,
                                    read_only=spec_for_idem.read_only if spec_for_idem else False,
                                )
                            )
                        )
                        is_guarded_side_effect = bool(
                            self.store is not None and (call_caps & IDEMPOTENT_GUARD_CAPABILITIES)
                        )
                        idem_key = (
                            make_idempotency_key(scope_id, matched_step_id, name, raw_args)
                            if is_guarded_side_effect
                            else ""
                        )

                        prior_effect = (
                            self.store.get_side_effect(idem_key)
                            if (is_guarded_side_effect and self.store is not None)
                            else None
                        )
                        if prior_effect is not None and prior_effect["status"] == "confirmed":
                            outcome = {
                                "ok": True,
                                "executed": False,
                                "deduplicated": True,
                                "verified": bool(prior_effect["verified"]),
                                "verification_required": True,
                                "result": prior_effect["result"],
                                "evidence": (
                                    f"Side-effect ledger prevented duplicate '{name}' on resume "
                                    f"({prior_effect['evidence']})."
                                ),
                                "risk_level": spec_for_idem.risk_level if spec_for_idem else None,
                                "decision": "idempotent_replay",
                                "duration_ms": 0,
                            }
                            outcome["receipt"] = build_receipt(name, raw_args, outcome)
                        elif prior_effect is not None and prior_effect["status"] == "unknown":
                            outcome = {
                                "ok": False,
                                "executed": False,
                                "verified": False,
                                "verification_required": True,
                                "error": (
                                    f"Previous '{name}' attempt had an unknown outcome "
                                    f"({prior_effect['evidence']}). Verify external state before retrying."
                                ),
                                "error_type": "outcome_unknown",
                                "risk_level": spec_for_idem.risk_level if spec_for_idem else None,
                                "decision": "idempotent_unknown_blocked",
                                "duration_ms": 0,
                            }
                            outcome["receipt"] = build_receipt(name, raw_args, outcome)
                        else:
                            if is_guarded_side_effect and self.store is not None:
                                self.store.record_side_effect(
                                    idem_key=idem_key,
                                    scope_id=scope_id,
                                    task_id=task_id,
                                    step_id=matched_step_id,
                                    tool_name=name,
                                    args_digest=args_digest(name, raw_args),
                                    status="in_flight",
                                )
                            outcome = self.registry.execute(
                                name,
                                raw_args,
                                self.permissions,
                                turn_tainted=turn_tainted,
                                cancel_event=self._cancel_event,
                            )
                            if is_guarded_side_effect and self.store is not None:
                                if outcome.get("ok") and outcome.get("executed", True):
                                    self.store.record_side_effect(
                                        idem_key=idem_key,
                                        scope_id=scope_id,
                                        task_id=task_id,
                                        step_id=matched_step_id,
                                        tool_name=name,
                                        args_digest=args_digest(name, raw_args),
                                        status="confirmed" if outcome.get("verified") else "unknown",
                                        verified=bool(outcome.get("verified")),
                                        evidence=str(outcome.get("evidence") or ""),
                                        result=self.redactor.redact_value(outcome.get("result")),
                                    )
                                elif outcome.get("error_type") == "outcome_unknown":
                                    self.store.record_side_effect(
                                        idem_key=idem_key,
                                        scope_id=scope_id,
                                        task_id=task_id,
                                        step_id=matched_step_id,
                                        tool_name=name,
                                        args_digest=args_digest(name, raw_args),
                                        status="unknown",
                                        verified=False,
                                        evidence=str(outcome.get("error") or ""),
                                    )
                                else:
                                    self.store.record_side_effect(
                                        idem_key=idem_key,
                                        scope_id=scope_id,
                                        task_id=task_id,
                                        step_id=matched_step_id,
                                        tool_name=name,
                                        args_digest=args_digest(name, raw_args),
                                        status="failed",
                                        verified=False,
                                        evidence=str(outcome.get("error") or ""),
                                    )
                        status = "OK" if outcome.get("ok") else "ERROR"
                        self.session_state.record_tool_outcome(name, raw_args, outcome)

                        if is_web_taint_source_tool(name) and outcome.get("ok"):
                            turn_tainted = True

                        if same_call_streak == 2 and outcome.get("ok"):
                            outcome = {
                                **outcome,
                                "loop_warning": (
                                    "Notice: you just ran this exact tool with identical arguments twice. "
                                    "Do not call it a third time; move to the next step or answer the user."
                                ),
                            }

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
                            _count_outcome(outcome, name)
                            ver_tag = " [verified]" if outcome.get("verified") else ""
                            completed_summaries.append(f"{name}{ver_tag}")
                            _advance_plan_progress(name, outcome, matched_step_id=matched_step_id)
                        else:
                            failed_actions += 1
                            tool_failure_counts[name] = tool_failure_counts.get(name, 0) + 1
                            if outcome.get("decision") in {"user_denied", "policy_blocked"} or outcome.get("error_type") in {
                                "os_permission_required",
                                "permission_denied",
                                "scope_denied",
                            }:
                                blocked_actions += 1
                            in_recovery = True
                            recovery_attempts += 1
                            err_type = str(outcome.get("error_type") or "tool_error")
                            last_error_text = str(outcome.get("error", ""))
                            hint = _recovery_hint_for_error(err_type, name, last_error_text)
                            outcome = {**outcome, "recovery_hint": hint}
                            self._emit(
                                {
                                    "type": "recovery",
                                    "step": step,
                                    "tool": name,
                                    "error_type": err_type,
                                    "attempt": recovery_attempts,
                                    "hint": hint,
                                }
                            )
                            _advance_plan_progress(name, outcome, matched_step_id=matched_step_id)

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
                    if isinstance(redacted_for_log.get("receipt"), dict):
                        run_receipts.append(dict(redacted_for_log["receipt"]))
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
                            receipt=outcome.get("receipt") if isinstance(outcome.get("receipt"), dict) else None,
                        )

                    compact_payload = compact_tool_outcome(redacted_for_log)
                    fenced_payload = fence_tool_output_for_model(name, compact_payload)
                    messages.append({"role": "tool", "content": fenced_payload})

                    # Save resumable checkpoint after each tool step
                    _persist_checkpoint("running")

                    # Hard loop-guard breaker: if the model repeatedly ignores loop-guard blocks,
                    # stop calling tools and synthesize an honest final answer immediately!
                    if consecutive_loop_blocks >= 2:
                        messages.append(
                            {
                                "role": "user",
                                "content": (
                                    "[LOOP BREAKER]: Stop calling tools. Summarize concisely what actually "
                                    "succeeded, what failed or was blocked, and what is needed next."
                                ),
                            }
                        )
                        synth = self._call_model(
                            messages,
                            tools=None,
                            profile_name="conversational",
                            goal=goal,
                            stream_tokens=True,
                        )
                        ans = str(synth.get("content") or "").strip() or (
                            "Stopped because the same tool call kept repeating. Check the step log for details."
                        )
                        return _finalize_answer(ans, status="completed")

                    # Dynamic replanning once on recoverable multi-step failure
                    if (
                        not outcome.get("ok")
                        and plan is not None
                        and self.planner is not None
                        and not replanned
                        and outcome.get("decision") not in {"policy_blocked", "user_denied", "loop_guard_blocked"}
                        and outcome.get("error_type") not in {"os_permission_required", "scope_denied", "permission_denied"}
                        and "permission" not in str(outcome.get("error", "")).lower()
                    ):
                        replanned = True
                        try:
                            replan_model = self._select_model("recovery", goal=goal, tools_attached=False)
                            revised = (
                                self.planner.replan(
                                    goal,
                                    completed_steps=completed_summaries,
                                    failure_reason=str(outcome.get("error", "")),
                                    model=replan_model,
                                )
                                if replan_model is not None
                                else self.planner.replan(
                                    goal,
                                    completed_steps=completed_summaries,
                                    failure_reason=str(outcome.get("error", "")),
                                )
                            )
                            plan = revised
                            try:
                                task_graph = TaskGraph.from_execution_plan(revised)
                            except TaskGraphError:
                                task_graph = None
                            formatted_replan = self._format_plan(revised)
                            self._emit({"type": "plan", "plan": f"[REVISED]\n{formatted_replan}"})
                            self._emit(
                                {
                                    "type": "plan_progress",
                                    **(task_graph.progress_dict() if task_graph is not None else revised.progress_dict()),
                                }
                            )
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
                "Check the step log above for what completed, or say 'continue' to resume."
            )
            return _finalize_answer(stop_msg, status="max_steps")

        except Exception as exc:
            last_error_text = str(exc)
            _persist_checkpoint("failed")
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
            _finish_trace("failed", str(exc), {"steps": steps_used})
            raise
        finally:
            self.permissions.clear_task_trust()
            if self._active_trace is trace:
                self._active_trace = None
            if self.handoff is not None and not self.handoff.is_cancelled():
                self.handoff.end_agent_control()
