import hashlib
import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

RiskLevel = Literal["safe", "approval_required", "blocked"]
Capability = Literal[
    "screen_read",
    "ui_control",
    "app_launch",
    "browser_read",
    "browser_control",
    "filesystem_read",
    "filesystem_write",
    "filesystem_delete",
    "downloads",
    "clipboard",
    "memory_read",
    "memory_write",
    "external_read",
    "external_send",
    "external_submit",
    "purchase",
    "destructive",
    "sensitive_upload",
    "credential_access",
    "system_config",
    "shell_execution",
    "financial",
]

# Capabilities that must NEVER be silently trusted by autonomy mode or session trust.
# They always require a fresh, explicit approval bound to the exact action digest.
ALWAYS_APPROVAL_CAPABILITIES: frozenset[str] = frozenset(
    {
        "external_send",
        "external_submit",
        "purchase",
        "destructive",
        "sensitive_upload",
        "financial",
        "credential_access",
        "system_config",
    }
)
ApprovalMode = Literal["standard", "auto", "strict", "balanced", "autonomous", "assisted"]
AutonomyLevel = Literal["assisted", "balanced", "autonomous"]
CategoryPolicy = Literal["allow", "ask", "deny"]
PermissionCategory = Literal[
    "screen_observation",
    "accessibility",
    "browser_interaction",
    "filesystem_read",
    "filesystem_write",
    "filesystem_delete",
    "app_launch",
    "input_control",
    "downloads",
    "shell_execution",
    "system_config",
]
DecisionType = Literal[
    "auto_allowed",
    "session_trusted",
    "user_approved",
    "user_denied",
    "policy_blocked",
]

# Map legacy and new autonomy level names cleanly
_MODE_TO_LEVEL: dict[ApprovalMode, AutonomyLevel] = {
    "strict": "assisted",
    "assisted": "assisted",
    "standard": "balanced",
    "balanced": "balanced",
    "auto": "autonomous",
    "autonomous": "autonomous",
}

DEFAULT_CATEGORY_POLICIES: dict[AutonomyLevel, dict[PermissionCategory, CategoryPolicy]] = {
    "assisted": {
        "screen_observation": "allow",
        "accessibility": "allow",
        "filesystem_read": "allow",
        "app_launch": "ask",
        "browser_interaction": "ask",
        "filesystem_write": "ask",
        "input_control": "ask",
        "downloads": "ask",
        "filesystem_delete": "ask",
        "shell_execution": "deny",
        "system_config": "deny",
    },
    "balanced": {
        "screen_observation": "allow",
        "accessibility": "allow",
        "filesystem_read": "allow",
        "filesystem_write": "allow",
        "app_launch": "allow",
        "browser_interaction": "allow",
        "input_control": "ask",
        "downloads": "ask",
        "filesystem_delete": "ask",
        "shell_execution": "deny",
        "system_config": "deny",
    },
    "autonomous": {
        "screen_observation": "allow",
        "accessibility": "allow",
        "filesystem_read": "allow",
        "filesystem_write": "allow",
        "app_launch": "allow",
        "browser_interaction": "allow",
        "input_control": "allow",
        "downloads": "allow",
        # Destructive deletion still asks unless user explicitly overrides in policy config
        "filesystem_delete": "ask",
        # Hard security boundaries remain denied even in autonomous mode
        "shell_execution": "deny",
        "system_config": "deny",
    },
}


# Categories automatically downgraded from allow -> ask when a turn has ingested
# untrusted external web/screen content (prevents indirect prompt-injection hijacking).
TAINT_SENSITIVE_CATEGORIES: frozenset[PermissionCategory] = frozenset(
    {
        "input_control",
        "filesystem_write",
        "filesystem_delete",
        "app_launch",
        "downloads",
    }
)

# High-impact semantic UI labels (English + Arabic) that ALWAYS require explicit approval
# even in autonomous mode or when the underlying click tool is session-trusted.
_RISKY_UI_LABEL_RE = re.compile(
    r"(?:"
    r"\b(?:delete|remove|erase|wipe|format|uninstall|destroy|purge|"
    r"send|post|publish|tweet|submit|reply\s+all|"
    r"buy|purchase|pay|checkout|place\s+order|confirm\s+order|transfer|wire|"
    r"sign\s*out|log\s*out|logout|disconnect|revoke|reset\s+all|empty\s+trash)\b"
    r"|(?:امسح|احذف|ابعت|ارسل|ادفع|اشترى|اشتري|تأكيد\s+الدفع|تسجيل\s+الخروج)"
    r")",
    re.IGNORECASE,
)

# Keyboard shortcuts that quit apps or permanently empty trash/delete items.
_RISKY_SHORTCUT_COMBOS: frozenset[tuple[str, frozenset[str]]] = frozenset(
    {
        ("q", frozenset({"command"})),
        ("delete", frozenset({"command", "shift"})),
        ("backspace", frozenset({"command", "shift"})),
    }
)


def _normalize_mod(mod: str) -> str:
    m = mod.strip().lower()
    if m in {"cmd", "command", "meta", "super"}:
        return "command"
    if m in {"opt", "option", "alt"}:
        return "option"
    if m in {"ctrl", "control"}:
        return "control"
    return m


def detect_semantic_ui_risk(tool_name: str, arguments: dict[str, Any]) -> str | None:
    """Detect high-impact UI actions (send, delete, buy, pay, Cmd+Q) from actual tool arguments."""
    if tool_name in {"click_on_screen", "click_element", "browser_click"}:
        for field in ("target", "query", "text", "selector"):
            val = str(arguments.get(field) or "").strip()
            if val and _RISKY_UI_LABEL_RE.search(val):
                return f"semantic_ui_risk:target='{val[:60]}'"

    if tool_name == "browser_fill" and bool(arguments.get("submit")):
        return "semantic_ui_risk:form_submit"

    if tool_name == "execute_command_line":
        raw = str(arguments.get("command_line") or "")
        # Parse each line conservatively: command lines must not be a side door around
        # the semantic UI risk gate (shortcuts, destructive/Send/Delete actions).
        for line in raw.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith(("#", "//")):
                continue
            lowered = stripped.lower()
            # Risky keyboard combos such as: press cmd+q / press command+shift+delete
            combo_match = re.search(
                r"\b(?:press|hold)\s+(?:cmd|command|meta)\s*[+\s]\s*"
                r"(shift\s*[+\s]\s*)?(q|delete|backspace)\b",
                lowered,
            )
            if combo_match:
                key = combo_match.group(2)
                shift = bool(combo_match.group(1))
                mods = {"command"} | ({"shift"} if shift else set())
                if (key, frozenset(mods)) in _RISKY_SHORTCUT_COMBOS:
                    return f"semantic_ui_risk:command_shortcut={combo_match.group(0)[:60]}"
            # Free-form command lines with high-impact UI labels. Read-only narration
            # verbs (say/note/task/done/inspect/point) are not actions that confirm/send.
            head = re.split(r"[\s:(]+", lowered, maxsplit=1)[0]
            if head not in {"say", "note", "done", "task", "inspect", "point", "wait"}:
                label_hit = _RISKY_UI_LABEL_RE.search(stripped)
                if label_hit:
                    return f"semantic_ui_risk:command_label='{label_hit.group(0)[:40]}'"
        return None

    if tool_name == "press_key":
        key = str(arguments.get("key") or "").strip().lower()
        mods = frozenset(_normalize_mod(str(m)) for m in (arguments.get("modifiers") or []))
        if (key, mods) in _RISKY_SHORTCUT_COMBOS:
            return f"semantic_ui_risk:shortcut={'+'.join(sorted(mods))}+{key}"

    if tool_name == "press_shortcut":
        raw = str(arguments.get("shortcut") or "").strip().lower()
        parts = [p.strip() for p in re.split(r"[+\s-]+", raw) if p.strip()]
        if len(parts) >= 2:
            key = parts[-1]
            mods = frozenset(_normalize_mod(m) for m in parts[:-1])
            if (key, mods) in _RISKY_SHORTCUT_COMBOS:
                return f"semantic_ui_risk:shortcut={raw}"

    return None


@dataclass(frozen=True)
class PermissionDecision:
    allowed: bool
    decision: DecisionType
    reason: str
    preview: dict[str, Any] = field(default_factory=dict)
    approval_digest: str = ""
    capabilities: tuple[str, ...] = ()


def action_digest(
    tool_name: str,
    arguments: dict[str, Any],
    preview: dict[str, Any] | None = None,
) -> str:
    """Stable digest binding an approval to the exact action + user-visible preview."""
    payload = {
        "tool": tool_name,
        "arguments": arguments,
        "preview": preview or {},
    }
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class PermissionChecker:
    """Enforces configurable autonomy levels and category policies before any tool executes.

    Core rules:
    - The LLM proposes actions; Python enforces permissions outside the model.
    - Autonomy levels ("assisted" / "balanced" / "autonomous") control routine approvals,
      NEVER macOS OS privacy/TCC grants (Accessibility, Screen Recording, Microphone).
    - Fundamental security categories ("shell_execution", "system_config") stay denied by default.
    """

    def __init__(
        self,
        approval_handler: Callable[[str, dict[str, Any]], bool] | None = None,
        *,
        mode: ApprovalMode = "standard",
        category_overrides: dict[PermissionCategory, CategoryPolicy] | None = None,
        policy_file: Path | str | None = None,
    ) -> None:
        self._approval_handler = approval_handler
        self.mode: ApprovalMode = mode
        self._trusted_tools: set[str] = set()
        self._active_approval: dict[str, Any] = {}
        self.last_approval_preview: dict[str, Any] = {}
        self.last_approval_digest: str = ""
        self._category_overrides: dict[PermissionCategory, CategoryPolicy] = dict(
            category_overrides or {}
        )
        if policy_file is not None:
            self.load_policy_file(Path(policy_file))

    @property
    def autonomy_level(self) -> AutonomyLevel:
        return _MODE_TO_LEVEL[self.mode]

    def set_mode(self, mode: ApprovalMode) -> None:
        self.mode = mode

    def set_category_policy(self, category: PermissionCategory, policy: CategoryPolicy) -> None:
        self._category_overrides[category] = policy

    def effective_policies(self) -> dict[PermissionCategory, CategoryPolicy]:
        base = dict(DEFAULT_CATEGORY_POLICIES[self.autonomy_level])
        base.update(self._category_overrides)
        return base

    def load_policy_file(self, path: Path) -> bool:
        """Load optional user autonomy config from JSON without editing source code."""
        if not path.exists():
            return False
        data = json.loads(path.read_text(encoding="utf-8"))
        level = data.get("autonomy_level")
        if level in _MODE_TO_LEVEL:
            self.mode = level
        overrides = data.get("category_overrides") or {}
        valid_cats = set(DEFAULT_CATEGORY_POLICIES["balanced"].keys())
        for k, v in overrides.items():
            if k in valid_cats and v in {"allow", "ask", "deny"}:
                self._category_overrides[k] = v  # type: ignore[index]
        return True

    def trust_tool(self, tool_name: str) -> None:
        """Trust an approval-required tool for the remainder of the current session."""
        self._trusted_tools.add(tool_name)

    def clear_trusted_tools(self) -> None:
        self._trusted_tools.clear()

    def trusted_tools(self) -> list[str]:
        return sorted(self._trusted_tools)

    def _resolve_effective_risk(
        self,
        risk_level: RiskLevel,
        category: PermissionCategory | None,
    ) -> tuple[RiskLevel, str]:
        if risk_level == "blocked":
            return "blocked", "hard_blocked"
        if category is None:
            return risk_level, "tool_default"
        policy = self.effective_policies().get(category, "ask")
        if policy == "deny":
            return "blocked", f"category:{category}=deny"
        if policy == "allow":
            return "safe", f"category:{category}=allow"
        return "approval_required", f"category:{category}=ask"

    def active_approval_request(self) -> dict[str, Any]:
        """Return the approval request currently waiting on the user (thread-safe snapshot)."""
        req = self._active_approval
        return {
            "tool": req.get("tool", ""),
            "arguments": dict(req.get("arguments", {})),
            "preview": dict(req.get("preview", {})),
            "digest": req.get("digest", ""),
            "reason": req.get("reason", ""),
        }

    def check(
        self,
        tool_name: str,
        risk_level: RiskLevel,
        arguments: dict[str, Any],
        *,
        category: PermissionCategory | None = None,
        turn_tainted: bool = False,
        capabilities: Iterable[str] | None = None,
        preview: dict[str, Any] | None = None,
    ) -> PermissionDecision:
        effective_risk, source = self._resolve_effective_risk(risk_level, category)
        force_explicit_prompt = False
        caps = tuple(dict.fromkeys(str(c) for c in (capabilities or ())))
        digest = action_digest(tool_name, arguments, preview or {})
        self.last_approval_preview = dict(preview or {})
        self.last_approval_digest = digest

        hard_cap = next((c for c in caps if c in ALWAYS_APPROVAL_CAPABILITIES), None)
        hard_dynamic = None
        if tool_name == "browser_fill" and bool(arguments.get("submit")):
            hard_dynamic = "external_submit"
        elif tool_name == "execute_command_line":
            risk_hit = detect_semantic_ui_risk(tool_name, arguments)
            if risk_hit:
                hard_dynamic = "destructive_or_external_ui_action"

        # 1. Capability/effect risk: consequential external/destructive effects always
        #    need a human decision, regardless of autonomy mode or session trust.
        if effective_risk != "blocked" and (hard_cap or hard_dynamic):
            effective_risk = "approval_required"
            source = f"{source}+capability:{hard_cap or hard_dynamic}"
            force_explicit_prompt = True

        # 2. Context-aware semantic UI safety gate (Delete / Send / Buy / Pay / Cmd+Q):
        #    Always escalates to explicit user approval even in autonomous/session-trusted mode.
        if effective_risk != "blocked":
            ui_risk = detect_semantic_ui_risk(tool_name, arguments)
            if ui_risk is not None:
                effective_risk = "approval_required"
                source = f"{source}+{ui_risk}"
                force_explicit_prompt = True

        # 3. Turn-taint escalation: after reading untrusted web/OCR/AX content in the current
        #    turn, downgrade sensitive side-effecting categories from allow -> ask.
        if (
            turn_tainted
            and effective_risk == "safe"
            and category in TAINT_SENSITIVE_CATEGORIES
        ):
            effective_risk = "approval_required"
            source = f"{source}+turn_tainted"
            force_explicit_prompt = True

        if effective_risk == "blocked":
            reason = f"Tool '{tool_name}' is blocked by security policy ({source})."
            print(f"[SECURITY] {reason}")
            return PermissionDecision(
                allowed=False,
                decision="policy_blocked",
                reason=reason,
                preview=dict(preview or {}),
                approval_digest=digest,
                capabilities=caps,
            )

        if effective_risk == "safe":
            return PermissionDecision(
                allowed=True,
                decision="auto_allowed",
                reason=f"Allowed '{tool_name}' ({self.autonomy_level}, {source}).",
                preview=dict(preview or {}),
                approval_digest=digest,
                capabilities=caps,
            )

        # effective_risk == "approval_required"
        if not force_explicit_prompt:
            if self.autonomy_level == "autonomous" and category is None:
                return PermissionDecision(
                    allowed=True,
                    decision="auto_allowed",
                    reason=f"Auto-approved '{tool_name}' (autonomy: autonomous).",
                    preview=dict(preview or {}),
                    approval_digest=digest,
                    capabilities=caps,
                )

            if self.autonomy_level in {"balanced", "autonomous"} and tool_name in self._trusted_tools:
                return PermissionDecision(
                    allowed=True,
                    decision="session_trusted",
                    reason=f"Tool '{tool_name}' is trusted for this session.",
                    preview=dict(preview or {}),
                    approval_digest=digest,
                    capabilities=caps,
                )

        # Expose the exact request to UI/voice adapters before invoking the approval handler.
        self._active_approval = {
            "tool": tool_name,
            "arguments": dict(arguments),
            "preview": dict(preview or {}),
            "digest": digest,
            "reason": source,
        }
        try:
            if self._approval_handler is not None:
                approved = bool(self._approval_handler(tool_name, arguments))
            else:
                print(f"\n[APPROVAL REQUIRED] Tool: {tool_name} ({source})")
                if preview:
                    print(f"Preview: {preview}")
                print(f"Arguments: {arguments}")
                try:
                    answer = input("Allow this action? [y/N/a(lways)]: ").strip().lower()
                except (EOFError, KeyboardInterrupt):
                    print("\n[SECURITY] Approval cancelled — action denied.")
                    answer = ""
            if self._approval_handler is not None:
                if approved:
                    return PermissionDecision(
                        allowed=True,
                        decision="user_approved",
                        reason=f"Approved by user ({source}).",
                        preview=dict(preview or {}),
                        approval_digest=digest,
                        capabilities=caps,
                    )
                return PermissionDecision(
                    allowed=False,
                    decision="user_denied",
                    reason=f"Denied by user ({source}).",
                    preview=dict(preview or {}),
                    approval_digest=digest,
                    capabilities=caps,
                )

            if answer in {"a", "always"}:
                # Trusting a tool for the session NEVER bypasses hard capabilities above,
                # which continue to force an explicit prompt on every call.
                if not force_explicit_prompt:
                    self.trust_tool(tool_name)
                return PermissionDecision(
                    allowed=True,
                    decision="user_approved",
                    reason="Approved and trusted for this session in terminal.",
                    preview=dict(preview or {}),
                    approval_digest=digest,
                    capabilities=caps,
                )
            if answer in {"y", "yes"}:
                return PermissionDecision(
                    allowed=True,
                    decision="user_approved",
                    reason="Approved by user in terminal.",
                    preview=dict(preview or {}),
                    approval_digest=digest,
                    capabilities=caps,
                )
            return PermissionDecision(
                allowed=False,
                decision="user_denied",
                reason="Denied by user in terminal.",
                preview=dict(preview or {}),
                approval_digest=digest,
                capabilities=caps,
            )
        finally:
            self._active_approval = {}
