from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

RiskLevel = Literal["safe", "approval_required", "blocked"]
DecisionType = Literal[
    "auto_allowed",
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
    """

    def __init__(
        self,
        approval_handler: Callable[[str, dict[str, Any]], bool] | None = None,
    ) -> None:
        self._approval_handler = approval_handler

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
            answer = input("Allow this action? [y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\n[SECURITY] Approval cancelled — action denied.")
            return PermissionDecision(
                allowed=False,
                decision="user_denied",
                reason="Approval prompt cancelled.",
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
