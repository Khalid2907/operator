from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from app.security.permissions import PermissionChecker, RiskLevel


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[..., Any]
    risk_level: RiskLevel = "approval_required"


class ToolRegistry:
    """Stores approved tools, exports Ollama schemas, and runs validated calls."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"Tool '{spec.name}' is already registered.")
        self._tools[spec.name] = spec

    def list_tools(self) -> list[str]:
        return list(self._tools.keys())

    def to_ollama_tools(self) -> list[dict[str, Any]]:
        """Convert registered tools to Ollama's /api/chat tool schema format."""
        return [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.args_model.model_json_schema(),
                },
            }
            for spec in self._tools.values()
        ]

    def execute(
        self,
        name: str,
        raw_args: dict[str, Any] | None,
        permissions: PermissionChecker,
    ) -> dict[str, Any]:
        """Validate arguments, enforce permissions, and invoke the tool safely."""
        spec = self._tools.get(name)
        if spec is None:
            return {"ok": False, "error": f"Unknown tool: '{name}'."}

        try:
            validated = spec.args_model.model_validate(raw_args or {})
        except ValidationError as exc:
            return {"ok": False, "error": f"Invalid arguments for '{name}': {exc}"}

        clean_args = validated.model_dump()

        if not permissions.check(spec.name, spec.risk_level, clean_args):
            return {"ok": False, "error": f"Permission denied for tool '{name}'."}

        try:
            result = spec.handler(**clean_args)
            return {"ok": True, "result": result}
        except Exception as exc:
            return {"ok": False, "error": f"Tool '{name}' failed: {exc}"}
