"""Navigation modes for Rivo's computer use, ported from Freefall's four modes.

Freefall runs every request in exactly one mode so the user always knows whether
Rivo is merely planning, acting behind the scenes, driving the real mouse and
keyboard, or only guiding (showing, never acting):

    DRY_RUN   Plan the input and show the companion at the target. Posts nothing.
              The pointer stays put; moving the mouse or typing stops the command.
    BACKGROUND Act in the target app through Accessibility (press, focus, insert
              text), else send input to that app only. Another app can stay in front.
              The pointer never moves; you keep working in other apps.
    DRIVE     Use the real mouse and keyboard, like a person. Needs opt-in.
              The pointer moves; you take over by moving the mouse or typing.
    GUIDE     Answer "how do I...?" then fly the companion to the right spot with a
              label and draw circles, arrows and highlights. Never clicks or types:
              every acting command is refused in code.

Rivo keeps one active mode per session. The mode gates the computer-use tools:
Guide refuses anything that mutates the Mac, and Dry-run plans but never posts.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

NavigationMode = Literal["dry-run", "background", "drive", "guide"]

# Modes whose tools may mutate the Mac (click, type, press, scroll, open, ...).
MUTATING_MODES: frozenset[NavigationMode] = frozenset({"dry-run", "background", "drive"})
# Modes in which the agent may move the real cursor.
CURSOR_MOVE_MODES: frozenset[NavigationMode] = frozenset({"drive"})


@dataclass(frozen=True)
class NavigationModeChange:
    prev_mode: NavigationMode
    new_mode: NavigationMode
    reason: str
    generation: int
    timestamp: float


ModeChangeListener = Callable[[NavigationModeChange], None]


class NavigationController:
    """Thread-safe active navigation mode with generation fencing.

    Used by the orchestrator and the computer-use tools to decide whether a
    requested action may run, post, move the cursor, or must be refused (Guide).
    """

    def __init__(
        self,
        initial_mode: NavigationMode = "background",
        *,
        on_mode_change: ModeChangeListener | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._mode: NavigationMode = initial_mode
        self._generation: int = 0
        self._reason: str = ""
        self._listeners: list[ModeChangeListener] = []
        self._history: list[NavigationModeChange] = []
        self._max_history = 60
        if on_mode_change is not None:
            self._listeners.append(on_mode_change)

    @property
    def mode(self) -> NavigationMode:
        with self._lock:
            return self._mode

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason

    def is_guide(self) -> bool:
        with self._lock:
            return self._mode == "guide"

    def is_dry_run(self) -> bool:
        with self._lock:
            return self._mode == "dry-run"

    def is_drive(self) -> bool:
        with self._lock:
            return self._mode == "drive"

    def may_mutate(self) -> bool:
        """Whether the current mode allows actions that change the Mac."""
        with self._lock:
            return self._mode in MUTATING_MODES

    def may_move_cursor(self) -> bool:
        """Whether the current mode allows the agent to move the real cursor."""
        with self._lock:
            return self._mode in CURSOR_MOVE_MODES

    def acting_allowed(self) -> tuple[bool, str]:
        """(allowed, reason) for a mutating computer-use action in this mode."""
        with self._lock:
            if self._mode == "guide":
                return False, "Guide mode shows and draws only — it never clicks or types."
            if self._mode == "dry-run":
                return True, "Dry-run: planning only, nothing is posted to the Mac."
            return True, ""

    def subscribe(self, listener: ModeChangeListener) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def unsubscribe(self, listener: ModeChangeListener) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def set_mode(
        self,
        new_mode: NavigationMode,
        reason: str = "",
        *,
        expected_generation: int | None = None,
    ) -> NavigationModeChange | None:
        """Atomically switch mode. Returns the change record, or None on stale
        generation / no-op rejection."""
        listeners_snapshot: list[ModeChangeListener] = []
        with self._lock:
            if expected_generation is not None and expected_generation != self._generation:
                return None
            if new_mode == self._mode:
                # Re-confirming the same mode is still a no-op change record.
                return None
            prev = self._mode
            self._mode = new_mode
            self._reason = reason.strip()[:200]
            self._generation += 1
            ev = NavigationModeChange(
                prev_mode=prev,
                new_mode=new_mode,
                reason=self._reason,
                generation=self._generation,
                timestamp=time.monotonic(),
            )
            self._history.append(ev)
            if len(self._history) > self._max_history:
                self._history = self._history[-self._max_history:]
            listeners_snapshot = list(self._listeners)
        for cb in listeners_snapshot:
            try:
                cb(ev)
            except Exception:
                pass
        return ev

    def history(self, limit: int = 20) -> list[NavigationModeChange]:
        with self._lock:
            return list(self._history)[-max(1, limit):]
