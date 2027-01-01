"""Typed errors for external integrations.

Every failure carries a stable machine-readable code so tools can return
actionable guidance without leaking tokens or raw HTTP bodies containing secrets.
"""

from __future__ import annotations

from typing import Any, Literal

IntegrationErrorCode = Literal[
    "not_configured",
    "not_connected",
    "reauth_required",
    "scope_missing",
    "invalid_state",
    "oauth_denied",
    "callback_timeout",
    "port_in_use",
    "token_exchange_failed",
    "token_refresh_failed",
    "credential_store_error",
    "not_found",
    "invalid_arguments",
    "rate_limited",
    "auth_expired",
    "api_error",
    "network_error",
    "outcome_unknown",
]


class IntegrationError(RuntimeError):
    """Classified integration failure with safe-to-log details."""

    def __init__(
        self,
        code: IntegrationErrorCode | str,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = message
        self.status_code = status_code
        self.retryable = retryable
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "error_type": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.status_code is not None:
            out["status_code"] = self.status_code
        if self.details:
            out["details"] = self.details
        return out


class HttpTransportError(IntegrationError):
    """Raised when the underlying HTTP request cannot complete (timeout/DNS/TLS)."""

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__("network_error", message, retryable=retryable)
