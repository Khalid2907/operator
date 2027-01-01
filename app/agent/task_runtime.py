"""Durable TaskGraph runtime, dependency validation, completion gate & idempotency ledger.

Phase 4 core module: turns ExecutionPlan from prompt advice into an executable,
serializable dependency graph with honest completion gating and side-effect
deduplication across resumes.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
import time
from typing import Any, Literal

from app.llm.schemas import ExecutionPlan

StepNodeStatus = Literal[
    "pending",
    "ready",
    "in_progress",
    "verified",
    "completed",
    "failed",
    "blocked",
    "skipped",
]

SideEffectStatus = Literal["in_flight", "confirmed", "unknown", "failed"]

# Capabilities whose side effects must never silently execute twice on resume.
IDEMPOTENT_GUARD_CAPABILITIES: frozenset[str] = frozenset(
    {
        "external_send",
        "external_submit",
        "purchase",
        "destructive",
        "filesystem_delete",
        "sensitive_upload",
    }
)

_DOMAIN_TOOL_PREFIXES: dict[str, tuple[str, ...]] = {
    "filesystem": (
        "list_directory",
        "inspect_directory",
        "search_files",
        "read_file",
        "create_file",
        "create_directory",
        "move_file",
        "copy_file",
        "rename_file",
        "delete_file",
        "find_duplicate_files",
        "plan_directory_organization",
        "execute_directory_organization",
        "rollback_organization",
        "filesystem_",
    ),
    "browser": ("browser_", "fetch_webpage", "extract_links"),
    "desktop": (
        "focus_window",
        "open_application",
        "click_",
        "type_text",
        "press_",
        "scroll",
        "capture_screen",
        "inspect_accessibility_tree",
        "ground_ui_target",
        "execute_command_line",
    ),
    "email": ("gmail_",),
    "calendar": ("calendar_",),
    "memory": ("recall_memory", "save_memory", "save_structured_memory", "list_memories", "audit_personal_memories"),
}


class TaskGraphError(ValueError):
    """Raised when a task graph has missing dependencies or cycles."""


@dataclass
class TaskStepNode:
    step_id: str
    step_number: int
    objective: str
    tool: str = "none"
    required_tool: str = ""
    dependencies: list[str] = field(default_factory=list)
    requires_approval: bool = False
    expected_result: str = ""
    verification_condition: str = ""
    status: StepNodeStatus = "pending"
    attempts: int = 0
    max_attempts: int = 3
    evidence: str = ""
    receipts: list[dict[str, Any]] = field(default_factory=list)
    started_at: float | None = None
    finished_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskStepNode:
        return cls(
            step_id=str(data["step_id"]),
            step_number=int(data["step_number"]),
            objective=str(data["objective"]),
            tool=str(data.get("tool", "none")),
            required_tool=str(data.get("required_tool", "")),
            dependencies=[str(d) for d in (data.get("dependencies") or [])],
            requires_approval=bool(data.get("requires_approval", False)),
            expected_result=str(data.get("expected_result", "")),
            verification_condition=str(data.get("verification_condition", "")),
            status=data.get("status", "pending"),
            attempts=int(data.get("attempts", 0)),
            max_attempts=int(data.get("max_attempts", 3)),
            evidence=str(data.get("evidence", "")),
            receipts=list(data.get("receipts") or []),
            started_at=data.get("started_at"),
            finished_at=data.get("finished_at"),
        )


class TaskGraph:
    """Validated dependency graph of executable task steps with honest completion gating."""

    def __init__(
        self,
        goal: str,
        steps: list[TaskStepNode],
        *,
        summary: str = "",
        completion_criteria: str = "",
    ) -> None:
        self.goal = goal
        self.summary = summary
        self.completion_criteria = completion_criteria
        self.steps: list[TaskStepNode] = list(steps)
        self._by_id: dict[str, TaskStepNode] = {s.step_id: s for s in self.steps}
        self.validate()
        self.refresh_readiness()

    @classmethod
    def from_execution_plan(cls, plan: ExecutionPlan) -> TaskGraph:
        num_to_id = {s.step_number: (s.step_id or f"s{s.step_number}") for s in plan.steps}
        nodes: list[TaskStepNode] = []
        for s in plan.steps:
            sid = s.step_id or f"s{s.step_number}"
            dep_ids: list[str] = []
            for dep in s.dependencies:
                if dep in num_to_id and num_to_id[dep] != sid:
                    dep_ids.append(num_to_id[dep])
            nodes.append(
                TaskStepNode(
                    step_id=sid,
                    step_number=s.step_number,
                    objective=s.action,
                    tool=s.tool,
                    required_tool=s.required_tool,
                    dependencies=dep_ids,
                    requires_approval=s.requires_approval,
                    expected_result=s.expected_result,
                    verification_condition=s.verification_condition,
                    status=s.status if s.status != "pending" else "pending",
                )
            )
        return cls(
            goal=plan.goal,
            steps=nodes,
            summary=plan.summary,
            completion_criteria=plan.completion_criteria,
        )

    def validate(self) -> None:
        """Validate unique IDs, existing dependency refs, and DAG acyclicity."""
        if not self.steps:
            raise TaskGraphError("TaskGraph must contain at least one step.")
        ids = [s.step_id for s in self.steps]
        if len(ids) != len(set(ids)):
            raise TaskGraphError("TaskGraph contains duplicate step_id values.")
        id_set = set(ids)
        for s in self.steps:
            for dep in s.dependencies:
                if dep not in id_set:
                    raise TaskGraphError(f"Step '{s.step_id}' depends on unknown step '{dep}'.")
                if dep == s.step_id:
                    raise TaskGraphError(f"Step '{s.step_id}' cannot depend on itself.")

        # 3-color DFS cycle detection (0=unvisited, 1=visiting, 2=visited)
        color: dict[str, int] = {sid: 0 for sid in id_set}

        def _dfs(node_id: str) -> None:
            color[node_id] = 1
            for dep in self._by_id[node_id].dependencies:
                if color[dep] == 1:
                    raise TaskGraphError(f"Dependency cycle detected involving '{node_id}' and '{dep}'.")
                if color[dep] == 0:
                    _dfs(dep)
            color[node_id] = 2

        for sid in ids:
            if color[sid] == 0:
                _dfs(sid)

    def get_step(self, step_id: str) -> TaskStepNode | None:
        return self._by_id.get(step_id)

    def topological_order(self) -> list[TaskStepNode]:
        """Return steps in a valid dependency-respecting execution order."""
        in_degree: dict[str, int] = {s.step_id: len(s.dependencies) for s in self.steps}
        dependents: dict[str, list[str]] = {s.step_id: [] for s in self.steps}
        for s in self.steps:
            for dep in s.dependencies:
                dependents[dep].append(s.step_id)
        queue = [s.step_id for s in self.steps if in_degree[s.step_id] == 0]
        ordered: list[TaskStepNode] = []
        while queue:
            sid = queue.pop(0)
            ordered.append(self._by_id[sid])
            for child in dependents[sid]:
                in_degree[child] -= 1
                if in_degree[child] == 0:
                    queue.append(child)
        return ordered

    def dependencies_satisfied(self, step: TaskStepNode) -> bool:
        for dep_id in step.dependencies:
            dep = self._by_id[dep_id]
            if dep.status not in {"verified", "completed", "skipped"}:
                return False
        return True

    def refresh_readiness(self) -> list[TaskStepNode]:
        """Promote pending steps whose dependencies are satisfied to 'ready'."""
        ready: list[TaskStepNode] = []
        for s in self.steps:
            if s.status in {"pending", "ready"}:
                if self.dependencies_satisfied(s):
                    s.status = "ready"
                    ready.append(s)
                else:
                    s.status = "pending"
        return ready

    def ready_steps(self) -> list[TaskStepNode]:
        return self.refresh_readiness()

    def match_step_for_tool(self, tool_name: str) -> TaskStepNode | None:
        """Select the ready/in-progress step best matching an executed tool."""
        candidates = [s for s in self.steps if s.status == "in_progress"]
        candidates.extend(self.ready_steps())
        if not candidates:
            return None
        # 1. Exact required_tool match
        for s in candidates:
            if s.required_tool and s.required_tool == tool_name:
                return s
        # 2. Domain/prefix match
        for s in candidates:
            prefixes = _DOMAIN_TOOL_PREFIXES.get(s.tool, ())
            if prefixes and any(tool_name == p or tool_name.startswith(p) for p in prefixes):
                return s
        # 3. First ready non-'none' step, else first ready step
        for s in candidates:
            if s.tool != "none":
                return s
        return candidates[0]

    def mark_in_progress(self, step_id: str) -> TaskStepNode | None:
        step = self._by_id.get(step_id)
        if step is None or not self.dependencies_satisfied(step):
            return None
        step.status = "in_progress"
        if step.started_at is None:
            step.started_at = time.time()
        return step

    def record_step_outcome(
        self,
        step_id: str,
        *,
        ok: bool,
        verified: bool,
        verification_required: bool = False,
        evidence: str = "",
        receipt: dict[str, Any] | None = None,
        blocked: bool = False,
    ) -> TaskStepNode | None:
        step = self._by_id.get(step_id)
        if step is None:
            return None
        now = time.time()
        if step.started_at is None:
            step.started_at = now
        step.attempts += 1
        if receipt is not None:
            step.receipts.append(dict(receipt))
        if evidence:
            step.evidence = evidence

        if blocked:
            step.status = "blocked"
            step.finished_at = now
        elif not ok:
            step.status = "failed"
            step.finished_at = now
        elif verification_required and not verified:
            # Consequential step dispatched without verification proof must NOT mark verified.
            step.status = "failed"
            if not step.evidence:
                step.evidence = "Consequential step ran without verification evidence."
            step.finished_at = now
        else:
            step.status = "verified" if verified else "completed"
            step.finished_at = now

        self.refresh_readiness()
        return step

    def completion_report(self) -> dict[str, Any]:
        """Compute honest task completion status from step statuses and verification evidence."""
        done = [s for s in self.steps if s.status in {"verified", "completed"}]
        verified = [s for s in self.steps if s.status == "verified"]
        blocked = [s for s in self.steps if s.status == "blocked"]
        failed = [s for s in self.steps if s.status == "failed"]
        skipped = [s for s in self.steps if s.status == "skipped"]
        remaining = [
            s for s in self.steps if s.status in {"pending", "ready", "in_progress"} and s.tool != "none"
        ]

        can_complete = not blocked and not failed and not remaining
        if can_complete:
            recommended_status = "completed"
        elif blocked:
            recommended_status = "blocked"
        elif done:
            recommended_status = "partial"
        else:
            recommended_status = "failed"

        return {
            "can_complete": can_complete,
            "recommended_status": recommended_status,
            "total_steps": len(self.steps),
            "completed_steps": len(done),
            "verified_steps": len(verified),
            "failed_steps": [s.step_id for s in failed],
            "blocked_steps": [s.step_id for s in blocked],
            "skipped_steps": [s.step_id for s in skipped],
            "remaining_steps": [s.step_id for s in remaining],
        }

    def progress_dict(self) -> dict[str, Any]:
        rep = self.completion_report()
        return {
            "goal": self.goal,
            "total": rep["total_steps"],
            "completed": rep["completed_steps"],
            "verified": rep["verified_steps"],
            "failed": len(rep["failed_steps"]),
            "blocked": len(rep["blocked_steps"]),
            "can_complete": rep["can_complete"],
            "recommended_status": rep["recommended_status"],
            "steps": [
                {
                    "step_id": s.step_id,
                    "step_number": s.step_number,
                    "action": s.objective,
                    "tool": s.tool,
                    "required_tool": s.required_tool,
                    "dependencies": list(s.dependencies),
                    "expected_result": s.expected_result,
                    "verification_condition": s.verification_condition,
                    "requires_approval": s.requires_approval,
                    "status": s.status,
                    "attempts": s.attempts,
                    "evidence": s.evidence,
                }
                for s in self.steps
            ],
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "summary": self.summary,
            "completion_criteria": self.completion_criteria,
            "steps": [s.to_dict() for s in self.steps],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskGraph:
        return cls(
            goal=str(data.get("goal") or ""),
            summary=str(data.get("summary") or ""),
            completion_criteria=str(data.get("completion_criteria") or ""),
            steps=[TaskStepNode.from_dict(item) for item in (data.get("steps") or [])],
        )


def make_idempotency_key(
    scope_id: str,
    step_id: str,
    tool_name: str,
    arguments: dict[str, Any],
) -> str:
    """Stable idempotency key for a side-effecting step inside a task scope."""
    payload = json.dumps(
        {
            "scope": scope_id,
            "step_id": step_id,
            "tool": tool_name,
            "arguments": arguments or {},
        },
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def goal_scope_id(goal: str) -> str:
    return hashlib.sha256((goal or "").strip().encode("utf-8")).hexdigest()[:16]


@dataclass
class StructuredTaskListOutcome:
    """Programmatic outcome for multi-task lists (paired with legacy string report)."""

    total: int
    ok: bool
    why: str
    items: list[dict[str, Any]] = field(default_factory=list)
    not_run: list[str] = field(default_factory=list)
    report: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
