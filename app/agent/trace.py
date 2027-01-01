"""Structured, redacted execution trace for Rivo runs.

Captures the same events the UI consumes plus explicit stage markers. The trace is
JSON-serializable and never stores raw secrets; callers pass already-redacted values
or the recorder applies a redactor.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from app.security.redactor import SecretRedactor, get_default_redactor


@dataclass
class TraceEntry:
    seq: int
    ts: float
    stage: str
    type: str
    data: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "ts": self.ts,
            "stage": self.stage,
            "type": self.type,
            "data": self.data,
        }


@dataclass
class RunTrace:
    goal: str
    started_at: float = field(default_factory=time.time)
    entries: list[TraceEntry] = field(default_factory=list)
    outcome: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "started_at": self.started_at,
            "entries": [e.to_dict() for e in self.entries],
            "outcome": self.outcome,
        }


# Map event types to lifecycle stages for filtering/debugging.
EVENT_STAGE: dict[str, str] = {
    "plan": "plan",
    "plan_progress": "plan",
    "plan_error": "plan",
    "tool_call": "act",
    "tool_result": "observe",
    "approval_required": "approval",
    "verification": "verify",
    "recovery": "recover",
    "redirect": "steer",
    "navigation_mode_changed": "steer",
    "answer": "finalize",
    "error": "finalize",
    "metrics": "finalize",
    "token": "stream",
}


class TraceRecorder:
    """Bounded in-memory trace recorder with optional persistence hook."""

    def __init__(
        self,
        goal: str,
        *,
        redactor: SecretRedactor | None = None,
        max_entries: int = 500,
    ) -> None:
        self.redactor = redactor or get_default_redactor()
        self.max_entries = max_entries
        self.trace = RunTrace(goal=self.redactor.redact_text(goal))
        self._seq = 0

    def record(self, event: dict[str, Any]) -> None:
        if len(self.trace.entries) >= self.max_entries:
            return
        etype = str(event.get("type") or "event")
        if etype == "token":
            return  # high-volume streaming chunks are not trace steps
        self._seq += 1
        safe_data = self.redactor.redact_value(dict(event))
        self.trace.entries.append(
            TraceEntry(
                seq=self._seq,
                ts=round(time.time(), 4),
                stage=EVENT_STAGE.get(etype, "event"),
                type=etype,
                data=safe_data,
            )
        )

    def finish(
        self,
        *,
        status: str,
        answer: str,
        metrics: dict[str, Any] | None = None,
    ) -> None:
        self.trace.outcome = {
            "status": status,
            "answer": self.redactor.redact_text(answer),
            "metrics": self.redactor.redact_value(dict(metrics or {})),
            "finished_at": round(time.time(), 4),
        }

    def summary(self) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for e in self.trace.entries:
            counts[e.stage] = counts.get(e.stage, 0) + 1
        return {
            "goal": self.trace.goal,
            "status": self.trace.outcome.get("status", "running"),
            "entries": len(self.trace.entries),
            "stages": counts,
            "outcome": self.trace.outcome,
        }

    def to_dict(self) -> dict[str, Any]:
        return self.trace.to_dict()
