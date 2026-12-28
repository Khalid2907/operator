from typing import Literal

from pydantic import BaseModel, Field

ToolName = Literal["filesystem", "browser", "desktop", "none"]


class PlanStep(BaseModel):
    step_number: int = Field(..., ge=1, description="1-based order of the step")
    action: str = Field(..., min_length=1, description="Concrete action to perform")
    tool: ToolName = Field(..., description="Approved tool category for this step")
    requires_approval: bool = Field(
        ...,
        description="True if this step modifies, moves, deletes, sends, or changes system state",
    )


class ExecutionPlan(BaseModel):
    goal: str = Field(..., min_length=1, description="The user's original objective")
    steps: list[PlanStep] = Field(..., min_length=1, description="Ordered steps to achieve the goal")
    summary: str = Field(..., min_length=1, description="Brief overview of the plan")
