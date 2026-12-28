from typing import Any, Literal

RiskLevel = Literal["safe", "approval_required", "blocked"]


class PermissionChecker:
    """Enforces permission policies before any tool executes.

    Core rule: The LLM proposes actions; Python decides whether they run.
    """

    def check(
        self,
        tool_name: str,
        risk_level: RiskLevel,
        arguments: dict[str, Any],
    ) -> bool:
        if risk_level == "safe":
            return True

        if risk_level == "blocked":
            print(f"[SECURITY] Blocked tool '{tool_name}' (policy: blocked).")
            return False

        # risk_level == "approval_required"
        print(f"\n[APPROVAL REQUIRED] Tool: {tool_name}")
        print(f"Arguments: {arguments}")
        try:
            answer = input("Allow this action? [y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\n[SECURITY] Approval cancelled — action denied.")
            return False

        return answer in {"y", "yes"}
