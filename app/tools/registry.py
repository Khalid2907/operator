from concurrent.futures import ThreadPoolExecutor
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from app.agent.receipts import build_receipt
from app.security.capabilities import build_preview, infer_capabilities
from app.security.permissions import PermissionCategory, PermissionChecker, RiskLevel

VerifierFn = Callable[[dict[str, Any], Any], dict[str, Any]]

# Safe unambiguous single-field parameter aliases commonly emitted by small local LLMs
_ARG_ALIASES: dict[str, tuple[str, ...]] = {
    "app_name": ("app", "application", "name"),
    "path": ("file", "filepath", "file_path", "dir", "directory", "folder", "target_dir"),
    "source": ("src", "from", "old_path", "source_path"),
    "destination": ("dst", "dest", "to", "new_path", "target_path"),
    "new_name": ("name", "destination", "target_name", "rename_to"),
    "plan_id": ("tx_id", "transaction_id", "id"),
    "url": ("link", "href", "uri"),
    "query": ("q", "search", "keyword", "term"),
    "image_path": ("image", "screenshot", "path"),
    "host": ("hostname", "ip", "address", "target"),
}


CONSEQUENTIAL_CAPABILITIES: frozenset[str] = frozenset(
    {
        "ui_control",
        "app_launch",
        "browser_control",
        "filesystem_write",
        "filesystem_delete",
        "downloads",
        "clipboard",
        "external_send",
        "external_submit",
        "purchase",
        "destructive",
        "sensitive_upload",
        "credential_access",
        "system_config",
        "shell_execution",
        "financial",
    }
)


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
    read_only: bool = False
    capabilities: tuple[str, ...] = ()
    verification_required: bool | None = None
    approval_preview: Callable[[dict[str, Any]], dict[str, Any]] | None = None

    def requires_verification(self, capabilities: Iterable[str] | None = None) -> bool:
        """Whether this tool can cause a consequential effect needing evidence."""
        if self.verification_required is not None:
            return self.verification_required
        if self.verifier is not None:
            return True
        if self.risk_level == "approval_required":
            return True
        caps = set(capabilities) if capabilities is not None else set(self.capabilities)
        return bool(caps & CONSEQUENTIAL_CAPABILITIES)


def classify_error(exc: BaseException) -> str:
    """Map Python/tool exceptions into actionable recovery categories."""
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, FileNotFoundError):
        return "not_found"
    if isinstance(exc, FileExistsError):
        return "already_exists"
    if isinstance(exc, PermissionError):
        return "scope_denied"
    if isinstance(exc, LookupError):
        return "ui_not_found"
    explicit = getattr(exc, "error_type", None)
    if isinstance(explicit, str) and explicit:
        return explicit
    msg = str(exc).lower()
    if "accessibility permission" in msg or "screen recording permission" in msg or "permission_required" in msg:
        return "os_permission_required"
    if "not found" in msg or "no such file" in msg:
        return "not_found"
    if "outside" in msg and ("scope" in msg or "authorized" in msg or "workspace" in msg):
        return "scope_denied"
    if "timed out" in msg or "timeout" in msg:
        return "timeout"
    if "cancelled" in msg or "canceled" in msg:
        return "cancelled"
    return "tool_error"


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
        self._schema_cache: dict[str, dict[str, Any]] = {}
        self._max_concurrent = max(1, max_concurrent_tools)
        self._exec_sem = threading.Semaphore(self._max_concurrent)

    def _run_with_timeout(
        self,
        handler: Callable[..., Any],
        clean_args: dict[str, Any],
        timeout_seconds: float,
        *,
        cancel_event: threading.Event | None = None,
    ) -> Any:
        """Execute a tool handler under a bounded semaphore + cancellation-aware timeout guard."""
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Tool execution cancelled by user.")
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

        deadline = time.monotonic() + timeout_seconds
        while not done.is_set():
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Tool execution cancelled by user.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Tool execution timed out after {timeout_seconds:.1f}s.")
            done.wait(timeout=min(0.1, remaining))

        if "error" in box:
            raise box["error"]
        return box.get("value")

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"Tool '{spec.name}' is already registered.")
        self._tools[spec.name] = spec
        self._schema_cache.pop(spec.name, None)

    def list_tools(self) -> list[str]:
        return list(self._tools.keys())

    def get_spec(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def _schema_for(self, spec: ToolSpec) -> dict[str, Any]:
        cached = self._schema_cache.get(spec.name)
        if cached is None:
            cached = {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": _compact_schema(spec.args_model.model_json_schema()),
                },
            }
            self._schema_cache[spec.name] = cached
        return cached

    def to_ollama_tools(self, names: Iterable[str] | None = None) -> list[dict[str, Any]]:
        """Convert all or a routed subset of tools to compact Ollama /api/chat tool schemas (cached)."""
        if names is None:
            specs = list(self._tools.values())
        else:
            specs = [self._tools[n] for n in names if n in self._tools]
        return [self._schema_for(spec) for spec in specs]

    def can_run_parallel(self, names: list[str]) -> bool:
        """True when all calls in a batch are independent safe read-only observations."""
        if len(names) < 2:
            return False
        for name in names:
            spec = self._tools.get(name)
            if spec is None or spec.risk_level != "safe":
                return False
            if not (spec.read_only or spec.permission_category in {"filesystem_read", "screen_observation"}):
                return False
        return True

    def execute_batch(
        self,
        calls: list[tuple[str, dict[str, Any] | None]],
        permissions: PermissionChecker,
        *,
        turn_tainted: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> list[dict[str, Any]]:
        """Execute independent safe read-only calls concurrently; otherwise preserve strict order."""
        names = [c[0] for c in calls]
        if not self.can_run_parallel(names):
            return [
                self.execute(
                    n,
                    a,
                    permissions,
                    turn_tainted=turn_tainted,
                    cancel_event=cancel_event,
                )
                for n, a in calls
            ]

        max_workers = min(len(calls), self._max_concurrent)
        with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="rivo-batch") as pool:
            futs = [
                pool.submit(
                    self.execute,
                    n,
                    a,
                    permissions,
                    turn_tainted=turn_tainted,
                    cancel_event=cancel_event,
                )
                for n, a in calls
            ]
            return [f.result() for f in futs]

    def execute(
        self,
        name: str,
        raw_args: dict[str, Any] | None,
        permissions: PermissionChecker,
        *,
        turn_tainted: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Execute a tool and attach a standard ActionReceipt to the outcome."""
        outcome = self._execute_inner(
            name,
            raw_args,
            permissions,
            turn_tainted=turn_tainted,
            cancel_event=cancel_event,
        )
        outcome["receipt"] = build_receipt(name, raw_args or {}, outcome)
        return outcome

    def _execute_inner(
        self,
        name: str,
        raw_args: dict[str, Any] | None,
        permissions: PermissionChecker,
        *,
        turn_tainted: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Validate arguments, enforce permissions, run tool under timeout, verify, and time execution."""
        started = time.perf_counter()

        def _elapsed_ms() -> int:
            return int((time.perf_counter() - started) * 1000)

        spec = self._tools.get(name)
        if spec is None:
            return {
                "ok": False,
                "executed": False,
                "verified": False,
                "verification_required": False,
                "error": f"Unknown tool: '{name}'. Use discover_tools to find valid tool names.",
                "error_type": "unknown_tool",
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
                "executed": False,
                "verified": False,
                "verification_required": spec.requires_verification(),
                "error": _format_validation_error(name, exc, spec.args_model),
                "error_type": "invalid_arguments",
                "risk_level": spec.risk_level,
                "decision": None,
                "duration_ms": _elapsed_ms(),
            }

        clean_args = validated.model_dump()
        caps = spec.capabilities or infer_capabilities(
            spec.name, clean_args, spec.permission_category, read_only=spec.read_only
        )
        requires_verification = spec.requires_verification(caps)
        preview: dict[str, Any] = {}
        if spec.approval_preview is not None:
            try:
                preview = dict(spec.approval_preview(clean_args) or {})
            except Exception as exc:  # preview failure must never hide the action risk
                preview = {"preview_error": str(exc)}
        else:
            try:
                preview = build_preview(spec.name, clean_args)
            except Exception:
                preview = {}
        perm = permissions.check(
            spec.name,
            spec.risk_level,
            clean_args,
            category=spec.permission_category,
            turn_tainted=turn_tainted,
            capabilities=caps,
            preview=preview,
        )

        if not perm.allowed:
            return {
                "ok": False,
                "executed": False,
                "verified": False,
                "verification_required": requires_verification,
                "error": f"Permission denied for tool '{name}': {perm.reason}",
                "error_type": "permission_denied",
                "risk_level": spec.risk_level,
                "permission_category": spec.permission_category,
                "decision": perm.decision,
                "capabilities": list(caps),
                "approval_digest": perm.approval_digest,
                "preview": perm.preview,
                "duration_ms": _elapsed_ms(),
            }

        try:
            result = self._run_with_timeout(
                spec.handler,
                clean_args,
                spec.timeout_seconds,
                cancel_event=cancel_event,
            )
            outcome: dict[str, Any] = {
                "ok": True,
                "executed": True,
                "result": result,
                "risk_level": spec.risk_level,
                "permission_category": spec.permission_category,
                "decision": perm.decision,
                "capabilities": list(caps),
                "approval_digest": perm.approval_digest,
                "preview": perm.preview,
                "verification_required": requires_verification,
                "duration_ms": _elapsed_ms(),
            }
            if spec.verifier is not None:
                ver = spec.verifier(clean_args, result)
                outcome["verification"] = ver
                outcome["verified"] = bool(ver.get("verified", False))
                outcome["evidence"] = ver.get("evidence", "verifier provided no evidence")
                if not outcome["verified"]:
                    outcome["verification_warning"] = str(
                        ver.get("evidence", "Post-action verification failed.")
                    )
            elif isinstance(result, dict) and "verified" in result:
                outcome["verified"] = bool(result["verified"])
                outcome["evidence"] = result.get("evidence", result.get("verification", "tool reported verification"))
            elif requires_verification:
                # Consequential action with no built-in verifier: never fabricate success.
                outcome["verified"] = False
                outcome["evidence"] = "no postcondition verifier supplied for consequential action"
                outcome["verification_warning"] = (
                    "Action dispatched, but no verification evidence was produced."
                )
            else:
                # Read-only observation tools: the returned payload is the evidence.
                outcome["verified"] = True
                outcome["evidence"] = "result returned by tool"
            if isinstance(result, dict):
                # Dry-run/planned actions did not execute; never let them count as complete.
                if result.get("dry_run") is True or result.get("executed") is False:
                    outcome["executed"] = False
                    if result.get("dry_run") is True:
                        outcome["verified"] = False
                        outcome["evidence"] = str(
                            result.get("evidence") or "Dry-run: planned only, nothing executed."
                        )
                # Preserve the tool's own honesty signal: a handler explicitly reporting
                # verified=False cannot be overridden by registry inference.
                if result.get("verified") is False:
                    outcome["verified"] = False
            return outcome
        except Exception as exc:
            return {
                "ok": False,
                "executed": False,
                "verified": False,
                "verification_required": requires_verification,
                "error": f"Tool '{name}' failed: {exc}",
                "error_type": classify_error(exc),
                "risk_level": spec.risk_level,
                "permission_category": spec.permission_category,
                "decision": perm.decision,
                "capabilities": list(caps),
                "approval_digest": perm.approval_digest,
                "preview": perm.preview,
                "duration_ms": _elapsed_ms(),
            }
