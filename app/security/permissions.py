from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

RiskLevel = Literal["safe", "approval_required", "blocked"]
ApprovalMode = Literal["standard", "auto", "strict"]
DecisionType = Literal[
    "auto_allowed",
    "session_trusted",
    "user_approved",
    "user_denied",
    "policy_blocked",
]


@dataclass(frozen=True)
class PermissionDecision:
    allowed: bool
    decision: DecisionType
    reason: str


class PermissionChecker:
    """Enforces permission policies before any tool executes.

    Core rule: The LLM proposes actions; Python decides whether they run.

    Modes:
    - "standard" (default): Safe tools run automatically; approval-required tools
      prompt once unless trusted for the session via trust_tool().
    - "auto": Auto-allows approval-required tools (still blocks "blocked" tools).
    - "strict": Prompts on every approval-required tool call.
    """

    def __init__(
        self,
        approval_handler: Callable[[str, dict[str, Any]], bool] | None = None,
        *,
        mode: ApprovalMode = "standard",
    ) -> None:
        self._approval_handler = approval_handler
        self.mode: ApprovalMode = mode
        self._trusted_tools: set[str] = set()

    def set_mode(self, mode: ApprovalMode) -> None:
        self.mode = mode

    def trust_tool(self, tool_name: str) -> None:
        """Trust an approval-required tool for the remainder of the current session."""
        self._trusted_tools.add(tool_name)

    def clear_trusted_tools(self) -> None:
        self._trusted_tools.clear()

    def trusted_tools(self) -> list[str]:
        return sorted(self._trusted_tools)

    def check(
        self,
        tool_name: str,
        risk_level: RiskLevel,
        arguments: dict[str, Any],
    ) -> PermissionDecision:
        if risk_level == "safe":
            return PermissionDecision(
                allowed=True,
                decision="auto_allowed",
                reason=f"Tool '{tool_name}' is marked safe.",
            )

        if risk_level == "blocked":
            reason = f"Tool '{tool_name}' is blocked by security policy."
            print(f"[SECURITY] {reason}")
            return PermissionDecision(
                allowed=False,
                decision="policy_blocked",
                reason=reason,
            )

        # risk_level == "approval_required"
        if self.mode == "auto":
            return PermissionDecision(
                allowed=True,
                decision="auto_allowed",
                reason=f"Auto-approved '{tool_name}' (approval mode: auto).",
            )

        if self.mode == "standard" and tool_name in self._trusted_tools:
            return PermissionDecision(
                allowed=True,
                decision="session_trusted",
                reason=f"Tool '{tool_name}' is trusted for this session.",
            )

        if self._approval_handler is not None:
            approved = bool(self._approval_handler(tool_name, arguments))
            if approved:
                return PermissionDecision(
                    allowed=True,
                    decision="user_approved",
                    reason="Approved by user.",
                )
            return PermissionDecision(
                allowed=False,
                decision="user_denied",
                reason="Denied by user.",
            )

        print(f"\n[APPROVAL REQUIRED] Tool: {tool_name}")
        print(f"Arguments: {arguments}")
        try:
            answer = input("Allow this action? [y/N/a(lways)]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\n[SECURITY] Approval cancelled — action denied.")
            return PermissionDecision(
                allowed=False,
                decision="user_denied",
                reason="Approval prompt cancelled.",
            )

        if answer in {"a", "always"}:
            self.trust_tool(tool_name)
            return PermissionDecision(
                allowed=True,
                decision="user_approved",
                reason="Approved and trusted for this session in terminal.",
            )

        if answer in {"y", "yes"}:
            return PermissionDecision(
                allowed=True,
                decision="user_approved",
                reason="Approved by user in terminal.",
            )

        return PermissionDecision(
            allowed=False,
            decision="user_denied",
            reason="Denied by user in terminal.",
        )
