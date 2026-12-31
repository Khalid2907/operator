from pydantic import ValidationError

from app.llm.ollama_client import OllamaClient
from app.llm.profiles import get_profile
from app.llm.prompts import PLANNER_SYSTEM_PROMPT
from app.llm.schemas import ExecutionPlan, PlannerDraft


class Planner:
    def __init__(self, client: OllamaClient):
        self.client = client

    def _parse_plan(self, raw_content: str) -> ExecutionPlan:
        """Accept either compact PlannerDraft or full ExecutionPlan JSON."""
        try:
            return PlannerDraft.model_validate_json(raw_content).to_execution_plan()
        except ValidationError:
            return ExecutionPlan.model_validate_json(raw_content)

    def create_plan(self, goal: str, *, model: str | None = None) -> ExecutionPlan:
        """Turn a natural-language goal into a validated, verifiable ExecutionPlan."""
        profile = get_profile("planning")
        messages = [
            {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
            {"role": "user", "content": goal},
        ]

        reply = self.client.chat_messages(
            messages,
            format=PlannerDraft.model_json_schema(),
            think=profile.think,
            options=profile.to_ollama_options(),
            model=model,
        )
        raw_content = reply.get("content", "").strip()

        if not raw_content:
            raise ValueError("Planner received an empty response from the model.")

        try:
            return self._parse_plan(raw_content)
        except ValidationError as exc:
            raise ValueError(
                f"Model returned invalid ExecutionPlan JSON: {exc}\nRaw output: {raw_content}"
            ) from exc

    def replan(
        self,
        goal: str,
        *,
        completed_steps: list[str],
        failure_reason: str,
        model: str | None = None,
    ) -> ExecutionPlan:
        """Revise remaining plan steps cleanly after a recoverable tool failure."""
        profile = get_profile("planning")
        completed_block = (
            "\n".join(f"- {s}" for s in completed_steps) if completed_steps else "- None yet"
        )
        prompt = (
            f"Original goal: {goal}\n"
            f"Already completed:\n{completed_block}\n"
            f"Failure encountered: {failure_reason}\n"
            "Produce a revised ExecutionPlan for the REMAINING steps only, avoiding the failed approach "
            "or using tool 'none' if blocked by missing permissions."
        )
        messages = [
            {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ]
        reply = self.client.chat_messages(
            messages,
            format=PlannerDraft.model_json_schema(),
            think=profile.think,
            options=profile.to_ollama_options(),
            model=model,
        )
        raw_content = reply.get("content", "").strip()
        if not raw_content:
            raise ValueError("Planner received an empty replan response.")
        return self._parse_plan(raw_content)
