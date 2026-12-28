import json
from typing import Any

from app.llm.ollama_client import OllamaClient
from app.security.permissions import PermissionChecker
from app.tools.registry import ToolRegistry


class Orchestrator:
    """Runs the observe -> think -> act -> verify agent loop."""

    def __init__(
        self,
        client: OllamaClient,
        registry: ToolRegistry,
        permissions: PermissionChecker,
        system_prompt: str,
        max_steps: int = 8,
    ) -> None:
        self.client = client
        self.registry = registry
        self.permissions = permissions
        self.system_prompt = system_prompt
        self.max_steps = max_steps

    def run(self, goal: str) -> str:
        """Execute a multi-step task until the model finishes or hits max_steps."""
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": goal},
        ]
        tools = self.registry.to_ollama_tools()

        for step in range(1, self.max_steps + 1):
            reply = self.client.chat_messages(
                messages,
                tools=tools,
                think=False,
            )
            messages.append(reply)

            tool_calls = reply.get("tool_calls") or []
            if not tool_calls:
                return reply.get("content", "").strip()

            for call in tool_calls:
                fn = call["function"]
                name = fn["name"]
                raw_args = fn.get("arguments", {})

                print(f"[Step {step}] Tool call: {name}({raw_args})")
                outcome = self.registry.execute(name, raw_args, self.permissions)
                status = "OK" if outcome.get("ok") else "ERROR"
                print(f"[Step {step}] Result ({status}): {outcome}")

                messages.append(
                    {
                        "role": "tool",
                        "content": json.dumps(outcome, ensure_ascii=False),
                    }
                )

        return (
            f"Stopped after {self.max_steps} steps before finishing. "
            "Check the step log above for what completed."
        )
