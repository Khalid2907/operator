from pydantic import ValidationError

from app.llm.ollama_client import OllamaClient
from app.llm.profiles import get_profile
from app.llm.prompts import PLANNER_SYSTEM_PROMPT
from app.llm.schemas import ExecutionPlan


class Planner:
    def __init__(self, client: OllamaClient):
        self.client = client

    def create_plan(self, goal: str) -> ExecutionPlan:
        """Turn a natural-language goal into a validated ExecutionPlan."""
        profile = get_profile("planning")
        messages = [
            {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
            {"role": "user", "content": goal},
        ]

        reply = self.client.chat_messages(
            messages,
            format=ExecutionPlan.model_json_schema(),
            think=profile.think,
            options=profile.to_ollama_options(),
        )
        raw_content = reply.get("content", "").strip()

        if not raw_content:
            raise ValueError("Planner received an empty response from the model.")

        try:
            return ExecutionPlan.model_validate_json(raw_content)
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
            format=ExecutionPlan.model_json_schema(),
            think=profile.think,
            options=profile.to_ollama_options(),
        )
        raw_content = reply.get("content", "").strip()
        if not raw_content:
            raise ValueError("Planner received an empty replan response.")
        return ExecutionPlan.model_validate_json(raw_content)
