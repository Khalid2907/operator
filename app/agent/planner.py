from pydantic import ValidationError

from app.llm.ollama_client import OllamaClient
from app.llm.prompts import PLANNER_SYSTEM_PROMPT
from app.llm.schemas import ExecutionPlan


class Planner:
    def __init__(self, client: OllamaClient):
        self.client = client

    def create_plan(self, goal: str) -> ExecutionPlan:
        """Turn a natural-language goal into a validated ExecutionPlan."""
        messages = [
            {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
            {"role": "user", "content": goal},
        ]

        reply = self.client.chat_messages(
            messages,
            format=ExecutionPlan.model_json_schema(),
            think=False,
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
