import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from app.security.permissions import PermissionCategory, PermissionChecker, RiskLevel

VerifierFn = Callable[[dict[str, Any], Any], dict[str, Any]]

# Safe unambiguous single-field parameter aliases commonly emitted by small local LLMs
_ARG_ALIASES: dict[str, tuple[str, ...]] = {
    "app_name": ("app", "application", "name"),
    "path": ("file", "filepath", "file_path", "dir", "directory", "folder"),
    "source": ("src", "from", "old_path"),
    "destination": ("dst", "dest", "to", "new_path"),
    "url": ("link", "href", "uri"),
    "query": ("q", "search", "keyword", "term"),
    "image_path": ("image", "screenshot", "path"),
    "host": ("hostname", "ip", "address", "target"),
}


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[..., Any]
    risk_level: RiskLevel = "approval_required"
    permission_category: PermissionCategory | None = None
    verifier: VerifierFn | None = None
    timeout_seconds: float = 45.0


def _compact_schema(obj: Any) -> Any:
    """Strip verbose Pydantic 'title' and empty-string defaults to cut prompt tokens."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if k == "title":
                continue
            if k == "default" and v == "":
                continue
            out[k] = _compact_schema(v)
        return out
    if isinstance(obj, list):
        return [_compact_schema(item) for item in obj]
    return obj


def _normalize_aliases(raw_args: dict[str, Any], args_model: type[BaseModel]) -> dict[str, Any]:
    """Repair unambiguous parameter name aliases without guessing values."""
    fields = set(args_model.model_fields.keys())
    if not raw_args or not fields:
        return dict(raw_args)
    repaired = dict(raw_args)
    for canonical, aliases in _ARG_ALIASES.items():
        if canonical in fields and canonical not in repaired:
            for alias in aliases:
                if alias in repaired and alias not in fields:
                    repaired[canonical] = repaired.pop(alias)
                    break
    return repaired


def _format_validation_error(tool_name: str, exc: ValidationError, args_model: type[BaseModel]) -> str:
    """Produce a concise, model-friendly parameter error instead of a verbose Pydantic traceback."""
    issues = []
    for err in exc.errors()[:4]:
        loc = ".".join(str(p) for p in err.get("loc", ())) or "arguments"
        msg = err.get("msg", "invalid value")
        issues.append(f"{loc}: {msg}")
    expected = ", ".join(
        f"{fname}{'*' if finfo.is_required() else ''}"
        for fname, finfo in args_model.model_fields.items()
    )
    return (
        f"Invalid arguments for '{tool_name}': {'; '.join(issues)}. "
        f"Expected parameters (*=required): [{expected or 'none'}]."
    )


class ToolRegistry:
    """Stores approved tools, exports compact Ollama schemas, and runs validated + verified calls."""

    def __init__(self, *, max_concurrent_tools: int = 4) -> None:
        self._tools: dict[str, ToolSpec] = {}
        self._exec_sem = threading.Semaphore(max(1, max_concurrent_tools))

    def _run_with_timeout(
        self,
        handler: Callable[..., Any],
        clean_args: dict[str, Any],
        timeout_seconds: float,
    ) -> Any:
        """Execute a tool handler under a bounded concurrency semaphore + daemon timeout guard."""
        if timeout_seconds <= 0:
            return handler(**clean_args)

        acquired = self._exec_sem.acquire(timeout=min(5.0, timeout_seconds))
        if not acquired:
            raise TimeoutError("Too many concurrent tool executions in flight.")

        box: dict[str, Any] = {}
        done = threading.Event()

        def _target() -> None:
            try:
                box["value"] = handler(**clean_args)
            except BaseException as exc:  # noqa: BLE001
                box["error"] = exc
            finally:
                done.set()
                self._exec_sem.release()

        worker = threading.Thread(target=_target, name="rivo-tool-exec", daemon=True)
        worker.start()
        if not done.wait(timeout=timeout_seconds):
            raise TimeoutError(f"Tool execution timed out after {timeout_seconds:.1f}s.")
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"Tool '{spec.name}' is already registered.")
        self._tools[spec.name] = spec

    def list_tools(self) -> list[str]:
        return list(self._tools.keys())

    def get_spec(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def to_ollama_tools(self, names: Iterable[str] | None = None) -> list[dict[str, Any]]:
        """Convert all or a routed subset of tools to compact Ollama /api/chat tool schemas."""
        if names is None:
            specs = list(self._tools.values())
        else:
            specs = [self._tools[n] for n in names if n in self._tools]
        return [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": _compact_schema(spec.args_model.model_json_schema()),
                },
            }
            for spec in specs
        ]

    def execute(
        self,
        name: str,
        raw_args: dict[str, Any] | None,
        permissions: PermissionChecker,
        *,
        turn_tainted: bool = False,
    ) -> dict[str, Any]:
        """Validate arguments, enforce permissions, run tool under timeout, verify, and time execution."""
        started = time.perf_counter()

        def _elapsed_ms() -> int:
            return int((time.perf_counter() - started) * 1000)

        spec = self._tools.get(name)
        if spec is None:
            return {
                "ok": False,
                "error": f"Unknown tool: '{name}'. Use discover_tools to find valid tool names.",
                "risk_level": None,
                "decision": None,
                "duration_ms": _elapsed_ms(),
            }

        repaired_args = _normalize_aliases(raw_args or {}, spec.args_model)
        try:
            validated = spec.args_model.model_validate(repaired_args)
        except ValidationError as exc:
            return {
                "ok": False,
                "error": _format_validation_error(name, exc, spec.args_model),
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
            turn_tainted=turn_tainted,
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
            result = self._run_with_timeout(spec.handler, clean_args, spec.timeout_seconds)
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
