"""Standard ActionReceipt contract for every Rivo tool execution.

A receipt records what was proposed, which policy decision was made, whether the
tool was actually executed, and what post-condition evidence (if any) exists.
Receipts never embed raw secret-bearing arguments: they carry a stable digest.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass, field
from typing import Any


def args_digest(tool_name: str, arguments: dict[str, Any]) -> str:
    payload = json.dumps(
        {"tool": tool_name, "args": arguments},
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


@dataclass
class ActionReceipt:
    tool: str
    args_digest: str
    ok: bool
    executed: bool
    verified: bool
    verification_required: bool
    decision: str | None = None
    risk_level: str | None = None
    error_type: str | None = None
    evidence: str = ""
    capabilities: list[str] = field(default_factory=list)
    approval_digest: str = ""
    preview: dict[str, Any] = field(default_factory=dict)
    duration_ms: int = 0
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def status(self) -> str:
        if not self.executed:
            if self.decision in {"user_denied", "policy_blocked"}:
                return "denied"
            return "not_executed"
        if not self.ok:
            return "failed"
        if self.verification_required and not self.verified:
            return "unverified"
        return "verified" if self.verified else "completed"


def build_receipt(
    tool_name: str,
    arguments: dict[str, Any],
    outcome: dict[str, Any],
) -> dict[str, Any]:
    """Derive the standard receipt from a registry outcome."""
    executed = bool(outcome.get("executed", outcome.get("ok", False)))
    ok = bool(outcome.get("ok", False))
    evidence = str(outcome.get("evidence") or "")
    if not evidence and isinstance(outcome.get("verification"), dict):
        evidence = str(outcome["verification"].get("evidence") or "")
    receipt = ActionReceipt(
        tool=tool_name,
        args_digest=args_digest(tool_name, arguments or {}),
        ok=ok,
        executed=executed,
        verified=bool(outcome.get("verified", False)),
        verification_required=bool(outcome.get("verification_required", False)),
        decision=outcome.get("decision"),
        risk_level=outcome.get("risk_level"),
        error_type=outcome.get("error_type"),
        evidence=evidence,
        capabilities=list(outcome.get("capabilities") or []),
        approval_digest=str(outcome.get("approval_digest") or ""),
        preview=dict(outcome.get("preview") or {}),
        duration_ms=int(outcome.get("duration_ms") or 0),
    )
    return receipt.to_dict()
