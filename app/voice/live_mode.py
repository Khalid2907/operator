"""Freefall-style Live voice mode for Rivo.

Freefall's Live mode keeps one realtime multimodal model connected: it hears you
continuously, sees the screen as it changes, and acts through tools while you are
still speaking. Saying "stop" ends the session; barge-in interrupts the current
action; the model only acts when addressed ("Hey Rivo, ...").

Rivo's `LiveVoiceSession` is the control structure for that mode:

- Always-on, addressed-only: utterances not addressed to Rivo are ignored.
- Barge-in / interruptions: "stop" cancels, "wait"/"take over" hands control to
  the user, "stop, change the plan" injects a live redirect.
- Hands control to the orchestrator via a caller-supplied `run_goal` callback
  and to the user via the shared `HandoffController`.

This module owns voice-session state only — it does not capture audio or stream
to a realtime model (those are platform/media concerns wired by the caller).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from app.computer.handoff import HandoffController
from app.voice.commands import classify_interruption, detect_handoff_command

LiveState = Literal["inactive", "listening", "acting", "paused", "stopped"]


@dataclass
class LiveTurn:
    """One processed voice turn in a live session."""

    text: str
    addressed: bool
    kind: Literal["command", "stop", "pause", "resume", "correction", "ignored"]
    handled: bool
    reason: str = ""
    instruction: str = ""


class LiveVoiceSession:
    """Always-on addressed voice session with barge-in and live handoff."""

    def __init__(
        self,
        *,
        handoff: HandoffController | None = None,
        run_goal: Callable[[str], str] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.handoff = handoff
        self.run_goal = run_goal
        self._state: LiveState = "inactive"
        self._started_at: float | None = None
        self._turns: list[LiveTurn] = []
        self._generation: int = 0

    @property
    def state(self) -> LiveState:
        with self._lock:
            return self._state

    @property
    def active(self) -> bool:
        with self._lock:
            return self._state in {"listening", "acting", "paused"}

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def start(self) -> None:
        with self._lock:
            if self._state != "inactive":
                return
            self._state = "listening"
            self._started_at = time.monotonic()
            self._generation += 1

    def stop(self) -> None:
        with self._lock:
            if self._state == "inactive":
                return
            self._state = "stopped"
            self._started_at = None
            self._generation += 1

    def pause(self) -> None:
        """Hand control to the user (Freefall: "take over" / "my turn")."""
        with self._lock:
            if self._state not in {"listening", "acting"}:
                return
            self._state = "paused"
        if self.handoff is not None:
            self.handoff.human_takeover("Live session paused — you have control")

    def resume(self, instruction: str = "") -> None:
        """Hand control back to Rivo (Freefall: "continue" / "your turn")."""
        with self._lock:
            if self._state != "paused":
                return
            self._state = "acting" if instruction else "listening"
        if self.handoff is not None:
            self.handoff.resume_agent_control(instruction)

    def cancel(self, reason: str = "Stopped by user") -> None:
        """Immediately stop the live session and cancel any in-flight action."""
        with self._lock:
            self._state = "stopped"
            self._started_at = None
            self._generation += 1
        if self.handoff is not None:
            self.handoff.cancel(reason)

    # ------------------------------------------------------------------ input
    def feed_transcript(self, text: str, *, addressed: bool) -> LiveTurn:
        """Process one live transcript. Returns the turn and its handling."""
        kind = "command"
        handled = False
        reason = ""
        instruction = ""

        if not addressed:
            kind = "ignored"
            reason = "not addressed to Rivo"
        else:
            interruption = classify_interruption(text)
            if interruption.kind == "cancel":
                kind = "stop"
                self.cancel("User said stop during live session")
                handled = True
                reason = "live session cancelled"
            elif interruption.kind == "pause":
                kind = "pause"
                self.pause()
                handled = True
                reason = "live session paused, control handed to user"
            elif interruption.kind == "correction":
                kind = "correction"
                instruction = interruption.replacement_command or ""
                handled = True
                reason = "live redirect injected"
                if self.handoff is not None and instruction:
                    self.handoff.inject_redirect(instruction)
                elif self.run_goal is not None and instruction:
                    goal_cb = self.run_goal

                    def _run() -> None:
                        try:
                            goal_cb(instruction)
                        except Exception:  # noqa: BLE001
                            pass

                    threading.Thread(target=_run, daemon=True).start()
            else:
                kind = "command"
                handled = True
                reason = "executing addressed command"
                if self.run_goal is not None:
                    goal_cb = self.run_goal

                    def _run() -> None:
                        try:
                            goal_cb(text)
                        except Exception:  # noqa: BLE001
                            pass

                    threading.Thread(target=_run, daemon=True).start()

        turn = LiveTurn(
            text=text, addressed=addressed, kind=kind, handled=handled,
            reason=reason, instruction=instruction,
        )
        with self._lock:
            self._turns.append(turn)
            if len(self._turns) > 200:
                self._turns = self._turns[-200:]
        return turn

    def turns(self, limit: int = 50) -> list[LiveTurn]:
        with self._lock:
            return list(self._turns)[-max(1, limit):]

    def elapsed_s(self) -> float:
        with self._lock:
            if self._started_at is None:
                return 0.0
            return time.monotonic() - self._started_at
