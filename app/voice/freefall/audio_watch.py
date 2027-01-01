"""Clock-injected silent microphone stall detector.

Ported from Freefall (`app/Sources/FreefallClient/Audio.swift` `MicrophoneAudioWatch`,
MIT License, Copyright 2026 Freefall contributors).
Detects when macOS CoreAudio stops delivering PCM callbacks (e.g., after wake-from-sleep
or Bluetooth headset handoff) so Rivo can automatically recover the audio stream.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class MicrophoneAudioWatch:
    """Tracks whether audio frames are still arriving while capture is active."""

    timeout: float = 2.5
    _started_at: float | None = None
    _last_pcm: float | None = None
    _warned: bool = False

    @property
    def is_active(self) -> bool:
        return self._started_at is not None

    def start(self, now: float) -> None:
        self._started_at = now
        self._last_pcm = None
        self._warned = False

    def stop(self) -> None:
        self._started_at = None
        self._last_pcm = None
        self._warned = False

    def pcm(self, now: float) -> bool:
        """Record an incoming audio callback. Returns True once when recovering from a warned stall."""
        if self._started_at is None:
            return False
        self._last_pcm = now
        recovered = self._warned
        self._warned = False
        return recovered

    def stalled_for(self, now: float) -> float | None:
        if self._started_at is None or not self._warned:
            return None
        ref = self._last_pcm if self._last_pcm is not None else self._started_at
        return now - ref

    def check(self, now: float) -> bool:
        """Return True once per stall when no PCM arrived for `timeout` seconds."""
        if self._started_at is None or self._warned:
            return False
        ref = self._last_pcm if self._last_pcm is not None else self._started_at
        if (now - ref) < self.timeout:
            return False
        self._warned = True
        return True
