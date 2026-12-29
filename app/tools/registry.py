import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from app.security.permissions import PermissionCategory, PermissionChecker, RiskLevel

VerifierFn = Callable[[dict[str, Any], Any], dict[str, Any]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[..., Any]
    risk_level: RiskLevel = "approval_required"
    permission_category: PermissionCategory | None = None
    verifier: VerifierFn | None = None


def _compact_schema(obj: Any) -> Any:
    """Recursively strip verbose Pydantic 'title' keys to cut prompt token latency."""
    if isinstance(obj, dict):
        return {
            k: _compact_schema(v)
            for k, v in obj.items()
            if k != "title"
        }
    if isinstance(obj, list):
        return [_compact_schema(item) for item in obj]
    return obj


class ToolRegistry:
    """Stores approved tools, exports Ollama schemas, and runs validated + verified calls."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"Tool '{spec.name}' is already registered.")
        self._tools[spec.name] = spec

    def list_tools(self) -> list[str]:
        return list(self._tools.keys())

    def get_spec(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def to_ollama_tools(self) -> list[dict[str, Any]]:
        """Convert registered tools to compact Ollama /api/chat tool schemas."""
        return [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": _compact_schema(spec.args_model.model_json_schema()),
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
        """Validate arguments, enforce permissions, run tool, verify outcome, and time execution."""
        started = time.perf_counter()

        def _elapsed_ms() -> int:
            return int((time.perf_counter() - started) * 1000)

        spec = self._tools.get(name)
        if spec is None:
            return {
                "ok": False,
                "error": f"Unknown tool: '{name}'.",
                "risk_level": None,
                "decision": None,
                "duration_ms": _elapsed_ms(),
            }

        try:
            validated = spec.args_model.model_validate(raw_args or {})
        except ValidationError as exc:
            return {
                "ok": False,
                "error": f"Invalid arguments for '{name}': {exc}",
                "risk_level": spec.risk_level,
                "decision": None,
                "duration_ms": _elapsed_ms(),
            }

        clean_args = validated.model_dump()
        perm = permissions.check(
            spec.name,
            spec.risk_level,
            clean_args,
            category=spec.permission_category,
        )

        if not perm.allowed:
            return {
                "ok": False,
                "error": f"Permission denied for tool '{name}': {perm.reason}",
                "risk_level": spec.risk_level,
                "permission_category": spec.permission_category,
                "decision": perm.decision,
                "duration_ms": _elapsed_ms(),
            }

        try:
            result = spec.handler(**clean_args)
            outcome: dict[str, Any] = {
                "ok": True,
                "result": result,
                "risk_level": spec.risk_level,
                "permission_category": spec.permission_category,
                "decision": perm.decision,
                "duration_ms": _elapsed_ms(),
            }
            if spec.verifier is not None:
                ver = spec.verifier(clean_args, result)
                outcome["verification"] = ver
                outcome["verified"] = bool(ver.get("verified", True))
            return outcome
        except Exception as exc:
            return {
                "ok": False,
                "error": f"Tool '{name}' failed: {exc}",
                "risk_level": spec.risk_level,
                "permission_category": spec.permission_category,
                "decision": perm.decision,
                "duration_ms": _elapsed_ms(),
            }
