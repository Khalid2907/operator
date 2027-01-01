from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

ToolName = Literal["filesystem", "browser", "desktop", "memory", "email", "calendar", "none"]
StepStatus = Literal["pending", "in_progress", "verified", "completed", "failed", "skipped"]


class PlanStep(BaseModel):
    step_number: int = Field(..., ge=1, description="1-based order of the step")
    step_id: str = Field(default="", description="Stable step identifier (e.g. 's1')")
    action: str = Field(..., min_length=1, description="Concrete action to perform")
    objective: str = Field(default="", description="Short objective of this step")
    tool: ToolName = Field(..., description="Approved tool category for this step")
    required_tool: str = Field(default="", description="Optional specific tool name hint")
    input_arguments: dict[str, Any] = Field(default_factory=dict, description="Optional structured input hints")
    expected_result: str = Field(default="", description="Observable expected outcome")
    dependencies: list[int] = Field(default_factory=list, description="Step numbers that must complete first")
    verification_condition: str = Field(default="", description="How to verify this step succeeded")
    requires_approval: bool = Field(
        ...,
        description="True if this step modifies, moves, deletes, sends, or changes system state",
    )
    status: StepStatus = Field(default="pending", description="Live execution status of this step")

    @model_validator(mode="after")
    def _populate_defaults(self) -> "PlanStep":
        if not self.step_id:
            self.step_id = f"s{self.step_number}"
        if not self.objective:
            self.objective = self.action
        return self


class ExecutionPlan(BaseModel):
    goal: str = Field(..., min_length=1, description="The user's original objective")
    steps: list[PlanStep] = Field(..., min_length=1, description="Ordered steps to achieve the goal")
    summary: str = Field(..., min_length=1, description="Brief overview of the plan")
    completion_criteria: str = Field(default="", description="Overall verification criteria for task completion")

    def next_pending_step(self) -> PlanStep | None:
        for s in self.steps:
            if s.status in {"pending", "in_progress"}:
                return s
        return None

    def mark_step(self, step_number: int, status: StepStatus) -> None:
        for s in self.steps:
            if s.step_number == step_number:
                s.status = status
                return

    def progress_dict(self) -> dict[str, Any]:
        total = len(self.steps)
        done = sum(1 for s in self.steps if s.status in {"verified", "completed"})
        failed = sum(1 for s in self.steps if s.status == "failed")
        return {
            "goal": self.goal,
            "total": total,
            "completed": done,
            "failed": failed,
            "steps": [
                {
                    "step_id": s.step_id,
                    "step_number": s.step_number,
                    "action": s.action,
                    "tool": s.tool,
                    "required_tool": s.required_tool,
                    "expected_result": s.expected_result,
                    "verification_condition": s.verification_condition,
                    "requires_approval": s.requires_approval,
                    "status": s.status,
                }
                for s in self.steps
            ],
        }


class PlannerStepDraft(BaseModel):
    """Compact schema given to local LLMs for reliable JSON-constrained plan generation."""

    step_number: int = Field(..., ge=1)
    action: str = Field(..., min_length=1)
    tool: ToolName
    required_tool: str = Field(default="")
    expected_result: str = Field(default="")
    verification_condition: str = Field(default="")
    requires_approval: bool


class PlannerDraft(BaseModel):
    goal: str = Field(..., min_length=1)
    steps: list[PlannerStepDraft] = Field(..., min_length=1)
    summary: str = Field(..., min_length=1)
    completion_criteria: str = Field(default="")

    def to_execution_plan(self) -> ExecutionPlan:
        return ExecutionPlan(
            goal=self.goal,
            summary=self.summary,
            completion_criteria=self.completion_criteria,
            steps=[
                PlanStep(
                    step_number=s.step_number,
                    step_id=f"s{s.step_number}",
                    action=s.action,
                    objective=s.action,
                    tool=s.tool,
                    required_tool=s.required_tool,
                    expected_result=s.expected_result,
                    dependencies=[s.step_number - 1] if s.step_number > 1 else [],
                    verification_condition=s.verification_condition,
                    requires_approval=s.requires_approval,
                    status="pending",
                )
                for s in self.steps
            ],
        )
