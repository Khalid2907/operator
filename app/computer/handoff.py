import math
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any, Literal

HandoffState = Literal[
    "idle",
    "agent_acting",
    "paused_human",
    "waiting_approval",
    "cancelled",
]

StateCallback = Callable[[HandoffState, str], None]


class HandoffController:
    """Thread-safe SkyDive-style Human <-> Agent computer handoff & live steering controller.

    Capabilities:
    - Seamless takeover: physical mouse movement (> threshold px) or spoken/UI "take over"
      immediately pauses the agent loop so Rivo never fights the user for the cursor.
    - Clean hand-back: user resumes after finishing a manual step (e.g., password login),
      and the agent re-observes the updated screen state before continuing.
    - Mid-action voice redirection: spoken instructions while Rivo is actively working are
      queued and injected directly before the next step so the agent pivots without restarting.
    - Instant cancellation: kill switch cleanly aborts the running task.
    """

    def __init__(
        self,
        *,
        on_state_change: StateCallback | None = None,
        mouse_takeover_px: float = 65.0,
        agent_move_grace_s: float = 0.85,
    ) -> None:
        self._lock = threading.RLock()
        self._resume_event = threading.Event()
        self._resume_event.set()
        self._state: HandoffState = "idle"
        self._reason: str = ""
        self._redirects: deque[str] = deque(maxlen=12)
        self._on_state_change = on_state_change
        self._mouse_takeover_px = mouse_takeover_px
        self._agent_move_grace_s = agent_move_grace_s

        # Cursor tracking to distinguish Rivo's own moves from physical human takeover
        self._expected_cursor: tuple[float, float] | None = None
        self._last_agent_move_ts: float = 0.0
        self._history: deque[dict[str, Any]] = deque(maxlen=40)

    @property
    def state(self) -> HandoffState:
        with self._lock:
            return self._state

    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason

    def is_acting(self) -> bool:
        with self._lock:
            return self._state == "agent_acting"

    def is_paused(self) -> bool:
        with self._lock:
            return self._state == "paused_human"

    def is_cancelled(self) -> bool:
        with self._lock:
            return self._state == "cancelled"

    def set_state_callback(self, cb: StateCallback | None) -> None:
        with self._lock:
            self._on_state_change = cb

    def _set_state(self, new_state: HandoffState, reason: str = "") -> None:
        cb: StateCallback | None = None
        with self._lock:
            changed = (self._state != new_state) or (self._reason != reason)
            self._state = new_state
            self._reason = reason
            if changed:
                self._history.append({"state": new_state, "reason": reason, "ts": time.time()})
                cb = self._on_state_change
        if cb is not None:
            try:
                cb(new_state, reason)
            except Exception:
                pass

    def begin_agent_control(self, goal: str = "") -> None:
        with self._lock:
            self._redirects.clear()
            self._expected_cursor = None
            self._last_agent_move_ts = time.monotonic()
            self._resume_event.set()
        self._set_state("agent_acting", goal[:100])

    def end_agent_control(self) -> None:
        with self._lock:
            self._expected_cursor = None
            self._resume_event.set()
        self._set_state("idle", "Completed")

    def enter_approval_wait(self, tool_name: str) -> None:
        self._set_state("waiting_approval", f"Waiting approval for {tool_name}")

    def exit_approval_wait(self) -> None:
        with self._lock:
            if self._state == "waiting_approval":
                self._state = "agent_acting"
                self._reason = "Resumed after approval"
                cb = self._on_state_change
            else:
                cb = None
        if cb is not None:
            try:
                cb("agent_acting", "Resumed after approval")
            except Exception:
                pass

    def human_takeover(self, reason: str = "User took control") -> bool:
        """Immediately pause agent execution and hand keyboard/mouse back to the user."""
        with self._lock:
            if self._state not in {"agent_acting", "waiting_approval"}:
                return False
            self._resume_event.clear()
        self._set_state("paused_human", reason)
        return True

    def resume_agent_control(self, instruction: str = "") -> bool:
        """Hand control back to Rivo (optionally with a continuation instruction)."""
        with self._lock:
            if self._state != "paused_human":
                return False
            if instruction.strip():
                self._redirects.append(instruction.strip())
            self._expected_cursor = None
            self._last_agent_move_ts = time.monotonic()
            self._resume_event.set()
        self._set_state("agent_acting", instruction.strip() or "Resumed by user")
        return True

    def cancel(self, reason: str = "Cancelled by user") -> None:
        with self._lock:
            self._redirects.clear()
            self._resume_event.set()
        self._set_state("cancelled", reason)

    def inject_redirect(self, instruction: str) -> bool:
        """Queue a live mid-action voice/text instruction for the active agent loop."""
        clean = instruction.strip()
        if not clean:
            return False
        with self._lock:
            if self._state not in {"agent_acting", "paused_human", "waiting_approval"}:
                return False
            self._redirects.append(clean)
            was_paused = self._state == "paused_human"
        # If paused and user gives a new live instruction, automatically resume with it
        if was_paused:
            self.resume_agent_control()
        return True

    def pop_redirects(self) -> list[str]:
        with self._lock:
            items = list(self._redirects)
            self._redirects.clear()
            return items

    def wait_if_paused(self, *, timeout_s: float = 300.0) -> bool:
        """Block worker cleanly while human has control. Returns False if cancelled/timed out."""
        deadline = time.monotonic() + timeout_s
        while True:
            with self._lock:
                if self._state == "cancelled":
                    return False
                if self._state != "paused_human":
                    return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.cancel("Paused handoff timed out.")
                return False
            self._resume_event.wait(timeout=min(0.15, remaining))

    def mark_agent_cursor_move(self, x: float, y: float) -> None:
        """Record an intentional cursor move by Rivo so takeover detection ignores it."""
        with self._lock:
            self._expected_cursor = (float(x), float(y))
            self._last_agent_move_ts = time.monotonic()

    def check_human_mouse_takeover(self, cur_x: float, cur_y: float) -> bool:
        """Detect physical human mouse movement while Rivo is actively controlling the screen."""
        with self._lock:
            if self._state != "agent_acting":
                return False
            now = time.monotonic()
            if (now - self._last_agent_move_ts) < self._agent_move_grace_s:
                self._expected_cursor = (float(cur_x), float(cur_y))
                return False
            if self._expected_cursor is None:
                self._expected_cursor = (float(cur_x), float(cur_y))
                return False
            dist = math.hypot(cur_x - self._expected_cursor[0], cur_y - self._expected_cursor[1])
            if dist >= self._mouse_takeover_px:
                self._expected_cursor = (float(cur_x), float(cur_y))
                triggered = True
            else:
                triggered = False
        if triggered:
            return self.human_takeover("Mouse moved by user — you have control")
        return False

    def history(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._history)
