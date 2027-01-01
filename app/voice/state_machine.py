"""Explicit 11-state thread-safe Voice State Machine & Transcription Lifecycle.

Prevents simultaneous microphone sessions, duplicate command dispatches,
stale callback races, stuck listening/speaking states, and stale audio buffers.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

VoiceState = Literal[
    "idle",
    "wake_word_detected",
    "listening",
    "speech_detected",
    "transcribing",
    "finalizing",
    "understanding",
    "executing",
    "speaking",
    "interrupted",
    "error",
]

TranscriptionPhase = Literal[
    "listening",
    "speech_detected",
    "transcribing",
    "more_audio",
    "endpoint_detected",
    "finalizing",
    "transcript_complete",
    "incomplete",
    "failed",
]

ALL_VOICE_STATES: tuple[VoiceState, ...] = (
    "idle",
    "wake_word_detected",
    "listening",
    "speech_detected",
    "transcribing",
    "finalizing",
    "understanding",
    "executing",
    "speaking",
    "interrupted",
    "error",
)

# Permissive but explicit transition guard preventing nonsensical jumps (e.g. executing -> transcribing
# without going through listening/wake/interrupted/idle, while always allowing interrupted/error/idle recovery).
_ALLOWED_TRANSITIONS: dict[VoiceState, frozenset[VoiceState]] = {
    "idle": frozenset(
        {"idle", "wake_word_detected", "listening", "speech_detected", "understanding", "executing", "speaking", "interrupted", "error"}
    ),
    "wake_word_detected": frozenset(
        {"wake_word_detected", "listening", "speech_detected", "transcribing", "finalizing", "understanding", "idle", "interrupted", "error"}
    ),
    "listening": frozenset(
        {"listening", "wake_word_detected", "speech_detected", "transcribing", "finalizing", "understanding", "executing", "speaking", "idle", "interrupted", "error"}
    ),
    "speech_detected": frozenset(
        {"speech_detected", "transcribing", "finalizing", "listening", "idle", "interrupted", "error"}
    ),
    "transcribing": frozenset(
        {"transcribing", "speech_detected", "finalizing", "listening", "understanding", "idle", "interrupted", "error"}
    ),
    "finalizing": frozenset(
        {"finalizing", "understanding", "listening", "idle", "interrupted", "error"}
    ),
    "understanding": frozenset(
        {"understanding", "executing", "speaking", "listening", "idle", "interrupted", "error"}
    ),
    "executing": frozenset(
        {"executing", "understanding", "speaking", "listening", "idle", "interrupted", "error"}
    ),
    "speaking": frozenset(
        {"speaking", "listening", "wake_word_detected", "speech_detected", "transcribing", "idle", "interrupted", "error"}
    ),
    "interrupted": frozenset(
        {"interrupted", "idle", "listening", "wake_word_detected", "understanding", "executing", "error"}
    ),
    "error": frozenset(
        {"error", "idle", "listening", "wake_word_detected", "interrupted"}
    ),
}


@dataclass(frozen=True)
class VoiceStateTransition:
    prev_state: VoiceState
    new_state: VoiceState
    reason: str
    generation: int
    timestamp: float
    metadata: dict[str, Any] = field(default_factory=dict)


TransitionListener = Callable[[VoiceStateTransition], None]


class VoiceStateMachine:
    """Thread-safe 11-state Voice FSM with generation fencing and mic ownership lock."""

    def __init__(self, initial_state: VoiceState = "idle") -> None:
        self._lock = threading.RLock()
        self._state: VoiceState = initial_state
        self._generation: int = 0
        self._mic_owner: str | None = None
        self._transcription_phase: TranscriptionPhase = "listening"
        self._listeners: list[TransitionListener] = []
        self._history: deque[VoiceStateTransition] = deque(maxlen=120)
        self._recent_finals: deque[tuple[float, str]] = deque(maxlen=16)
        self._pending_flush_generation: int = 0

    @property
    def state(self) -> VoiceState:
        with self._lock:
            return self._state

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    @property
    def mic_owner(self) -> str | None:
        with self._lock:
            return self._mic_owner

    @property
    def transcription_phase(self) -> TranscriptionPhase:
        with self._lock:
            return self._transcription_phase

    def subscribe(self, listener: TransitionListener) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def unsubscribe(self, listener: TransitionListener) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def next_generation(self, *, reason: str = "") -> int:
        """Advance monotonic generation counter so stale async callbacks are rejected."""
        with self._lock:
            self._generation += 1
            if reason:
                self._pending_flush_generation = self._generation
            return self._generation

    def is_current(self, generation: int) -> bool:
        with self._lock:
            return generation == self._generation

    def claim_mic(self, owner: str) -> bool:
        """Atomically acquire single-owner microphone control to prevent dual mic sessions."""
        with self._lock:
            if self._mic_owner is not None and self._mic_owner != owner:
                return False
            self._mic_owner = owner
            return True

    def force_claim_mic(self, owner: str) -> int:
        """Preempt existing mic owner (e.g. PTT overriding wake) and bump generation."""
        with self._lock:
            self._mic_owner = owner
            self._generation += 1
            return self._generation

    def release_mic(self, owner: str) -> bool:
        with self._lock:
            if self._mic_owner == owner:
                self._mic_owner = None
                return True
            return False

    def set_transcription_phase(self, phase: TranscriptionPhase) -> None:
        with self._lock:
            self._transcription_phase = phase

    def transition(
        self,
        new_state: VoiceState,
        reason: str = "",
        *,
        expected_generation: int | None = None,
        metadata: dict[str, Any] | None = None,
        force: bool = False,
    ) -> VoiceStateTransition | None:
        """Execute an observable, validated state transition.

        Returns None if `expected_generation` is stale or transition is rejected.
        """
        listeners_snapshot: list[TransitionListener] = []
        with self._lock:
            if expected_generation is not None and expected_generation != self._generation:
                return None
            prev = self._state
            if not force and new_state not in _ALLOWED_TRANSITIONS.get(prev, frozenset()):
                return None

            self._state = new_state
            if new_state == "interrupted":
                self._generation += 1
                self._pending_flush_generation = self._generation
                self._transcription_phase = "incomplete"
            elif new_state == "listening":
                self._transcription_phase = "listening"
            elif new_state == "speech_detected":
                self._transcription_phase = "speech_detected"
            elif new_state == "transcribing":
                self._transcription_phase = "transcribing"
            elif new_state == "finalizing":
                self._transcription_phase = "finalizing"
            elif new_state == "error":
                self._transcription_phase = "failed"

            ev = VoiceStateTransition(
                prev_state=prev,
                new_state=new_state,
                reason=reason,
                generation=self._generation,
                timestamp=time.monotonic(),
                metadata=dict(metadata or {}),
            )
            self._history.append(ev)
            listeners_snapshot = list(self._listeners)

        for cb in listeners_snapshot:
            try:
                cb(ev)
            except Exception:
                pass
        return ev

    def interrupt(self, reason: str = "User interrupted") -> VoiceStateTransition:
        """Immediately transition to INTERRUPTED, bump generation, and invalidate queued commands."""
        ev = self.transition("interrupted", reason, force=True)
        assert ev is not None
        return ev

    def should_accept_final(self, transcript: str, *, dedupe_window_s: float = 2.5) -> bool:
        """Idempotency guard preventing duplicate dispatch of identical rapid final transcripts."""
        cleaned = " ".join((transcript or "").strip().lower().split())
        if not cleaned:
            return False
        digest = hashlib.sha1(cleaned.encode("utf-8")).hexdigest()[:16]
        now = time.monotonic()
        with self._lock:
            # Drop expired entries
            while self._recent_finals and (now - self._recent_finals[0][0]) > dedupe_window_s:
                self._recent_finals.popleft()
            for _, prev_digest in self._recent_finals:
                if prev_digest == digest:
                    return False
            self._recent_finals.append((now, digest))
            return True

    def clear_dedupe_cache(self) -> None:
        with self._lock:
            self._recent_finals.clear()

    def history(self, limit: int = 30) -> list[VoiceStateTransition]:
        with self._lock:
            return list(self._history)[-max(1, limit) :]
