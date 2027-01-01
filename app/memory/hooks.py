"""Verified-outcome episodic/procedural memory hook with provenance & strict privacy guards.

Rules (ADR-010):
- Writes ONLY when a task completes with verified consequential actions (or an explicit
  user correction). Unverified, partial, failed, or cancelled runs are NEVER stored.
- Never persists secrets, tokens, credentials, raw tool payloads, webpage text, or email
  bodies. When a turn touched untrusted web/email data, stores only a compact procedural
  summary (goal headline + verified tool chain + receipt digests).
- Every record carries provenance (`source="verified_task_outcome"`, `source_reference`,
  linked `receipt_digests`) and can be opted out or deleted by the user at any time.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import os
import re
from typing import Any

from app.agent.memory import MemoryManager
from app.memory.models import MemoryRecord
from app.memory.store import contains_sensitive_credential
from app.security.redactor import SecretRedactor, get_default_redactor

_EMAIL_BODY_MARKERS_RE = re.compile(
    r"(?:<<<EXTERNAL_UNTRUSTED_CONTENT|From:\s|Subject:\s|Body:\s|Dear\s+\w+,|Best regards)",
    re.IGNORECASE,
)
_EMAIL_ADDR_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _compact_goal(goal: str, *, max_len: int = 140) -> str:
    clean = " ".join((goal or "").split()).strip()
    clean = _EMAIL_ADDR_RE.sub("[email]", clean)
    return clean if len(clean) <= max_len else clean[: max_len - 1] + "…"


class VerifiedOutcomeMemoryHook:
    """Safely records compact episodic/procedural memories from verified task outcomes."""

    def __init__(
        self,
        memory: MemoryManager,
        *,
        enabled: bool | None = None,
        redactor: SecretRedactor | None = None,
    ) -> None:
        self.memory = memory
        env_flag = os.getenv("RIVO_MEMORY_AUTO_RECORD", "1").strip().lower()
        self.enabled: bool = (env_flag not in {"0", "false", "no", "off"}) if enabled is None else bool(enabled)
        self.redactor = redactor or get_default_redactor()

    def on_task_finalized(
        self,
        *,
        task_id: int | None,
        goal: str,
        status: str,
        all_verified: bool,
        verified_actions: int,
        receipts: list[dict[str, Any]],
        turn_tainted: bool = False,
        project_name: str | None = None,
    ) -> dict[str, Any] | None:
        """Store a compact verified episode/procedure record if all safety gates pass."""
        if not self.enabled:
            return None
        if status != "completed" or not all_verified or verified_actions <= 0:
            return None

        verified_receipts = [
            r for r in (receipts or []) if isinstance(r, dict) and r.get("ok") and r.get("verified")
        ]
        if not verified_receipts:
            return None

        raw_goal = self.redactor.redact_text(goal or "")
        if contains_sensitive_credential(raw_goal) or "[REDACTED" in raw_goal:
            return None
        if _EMAIL_BODY_MARKERS_RE.search(raw_goal):
            return None

        safe_goal = _compact_goal(raw_goal)
        tool_chain = [str(r.get("tool") or "") for r in verified_receipts if r.get("tool")]
        unique_tools = list(dict.fromkeys(tool_chain))
        receipt_digests = [
            str(r.get("args_digest") or "") for r in verified_receipts if r.get("args_digest")
        ]

        # Build strictly compact, non-sensitive procedural summary (never raw email/web bodies!)
        taint_note = " (external content isolated; bodies excluded)" if turn_tainted else ""
        content = (
            f"Verified workflow completed for goal: '{safe_goal}'. "
            f"Tools verified: {', '.join(unique_tools[:8])} "
            f"({len(verified_receipts)} verified action(s)){taint_note}."
        )
        if contains_sensitive_credential(content) or "[REDACTED" in content:
            return None

        digest_seed = f"{task_id or ''}:{safe_goal}:{','.join(receipt_digests[:6])}"
        slug = hashlib.sha256(digest_seed.encode("utf-8")).hexdigest()[:12]
        mem_id = f"episode_{task_id}_{slug}" if task_id is not None else f"episode_{slug}"

        record = MemoryRecord(
            memory_id=mem_id,
            memory_scope="interaction",
            category="projects" if project_name else "historical_context",
            classification="HISTORICAL",
            title=f"Verified workflow: {safe_goal[:80]}",
            content=content,
            source="verified_task_outcome",
            source_reference=f"task:{task_id}" if task_id is not None else "task:ephemeral",
            evidence_quote=f"receipts={','.join(receipt_digests[:6])}",
            verification_state="SOURCE_SUPPORTED",
            created_at=_utc_now_iso(),
            confidence=0.9,
            status="active",
            sensitivity="personal",
            tags=["verified_workflow", *unique_tools[:6]],
            project_name=project_name,
            metadata={
                "task_id": task_id,
                "verified_actions": verified_actions,
                "receipt_digests": receipt_digests[:12],
                "tools": unique_tools[:12],
                "turn_tainted": bool(turn_tainted),
            },
        )
        return self.memory.personal.upsert(record, change_reason="verified_task_outcome")

    def record_user_correction(
        self,
        *,
        memory_id: str,
        title: str,
        corrected_content: str,
        category: str = "preferences",
        reason: str = "user_correction",
    ) -> dict[str, Any]:
        """Store or update an explicit user correction with USER_CONFIRMED provenance."""
        clean = self.redactor.redact_text(corrected_content or "").strip()
        if not clean:
            raise ValueError("Corrected memory content cannot be empty.")
        if contains_sensitive_credential(clean) or "[REDACTED" in clean:
            raise PermissionError("Refused to store sensitive credential in memory.")
        rec = MemoryRecord(
            memory_id=memory_id.strip(),
            memory_scope="personal",
            category=category,  # type: ignore[arg-type]
            classification="PREFERENCE" if category == "preferences" else "FACT",
            title=title.strip()[:200],
            content=clean[:2000],
            source="user_explicit_correction",
            source_reference="user:direct",
            verification_state="USER_CONFIRMED",
            created_at=_utc_now_iso(),
            last_confirmed_at=_utc_now_iso(),
            confidence=1.0,
            status="active",
            sensitivity="personal",
            tags=["user_confirmed"],
        )
        return self.memory.personal.upsert(rec, change_reason=reason)
