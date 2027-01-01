"""Speculative early transcription during trailing end-of-speech pause.

Ported from Freefall (`src/freefall/audio/early.py`, MIT License, Copyright 2026 Freefall contributors)
and adapted to work with both sync (ThreadPool) and async local Rivo ASR backends.

How it eliminates ~500 ms perceived latency without risking truncation:
- Once speech pauses for `pause_ms` (default 300 ms) during Rivo's 2.0 s endpoint wait,
  local transcription starts speculatively in the background.
- If the speaker stays quiet until endpoint, the transcript is already ready (~0 ms wait!).
- If the speaker continues talking — even softly (`after_margin_db = 6.0 dB` above noise floor) —
  the early transcript is cleanly discarded and the complete utterance is transcribed in full.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any

from app.voice.freefall.utterance import SILENCE_DBFS
from app.voice.freefall.vad import rms_dbfs

WINDOW_MS = 30

SyncTranscribeFn = Callable[[bytes, int], str]
AsyncTranscribeFn = Callable[[bytes, int], Coroutine[Any, Any, str]]


@dataclass
class EarlyStats:
    started: int = 0
    used: int = 0
    discarded: int = 0
    wait_ms: float = 0.0


@dataclass
class EarlyTranscriber:
    """Watches one active recording as audio arrives and speculatively transcribes during trailing pause."""

    transcribe_sync: SyncTranscribeFn | None = None
    transcribe_async: AsyncTranscribeFn | None = None
    rate: int = 16000
    pause_ms: int = 300
    margin_db: float = 12.0
    min_db: float = -45.0
    after_margin_db: float = 6.0
    after_min_db: float = SILENCE_DBFS + 3.0
    noise_db: float = -60.0
    stats: EarlyStats = field(default_factory=EarlyStats)
    _heard: bool = False
    _silent: int = 0
    _snap_noise_db: float | None = None
    _valid: bool = False
    _async_task: asyncio.Task[str] | None = None
    _future: concurrent.futures.Future[str] | None = None
    _executor: concurrent.futures.ThreadPoolExecutor | None = None
    _rest: bytes = b""

    @property
    def _window_bytes(self) -> int:
        return max(2, int(self.rate * WINDOW_MS / 1000) * 2)

    def _level(self, window: bytes) -> str:
        db = rms_dbfs(window)
        if db > max(self.min_db, self.noise_db + self.margin_db):
            return "voice"
        sound = db > max(self.after_min_db, self.noise_db + self.after_margin_db)
        if not self._heard or not sound:
            self.noise_db = 0.95 * self.noise_db + 0.05 * db
            if self._snap_noise_db is not None:
                self.noise_db = min(self.noise_db, self._snap_noise_db)
        return "sound" if sound else "quiet"

    def feed(self, chunk: bytes, audio: bytes | bytearray | Callable[[], bytes]) -> None:
        """Inspect arriving PCM chunk; kick off speculative transcription on quiet pause, discard if resumed."""
        data = self._rest + chunk
        step = self._window_bytes
        whole = len(data) - len(data) % step
        self._rest = data[whole:]
        for i in range(0, whole, step):
            level = self._level(data[i : i + step])
            if level == "quiet" or (level == "sound" and not self._heard):
                self._silent += step // 2
                continue
            if level == "voice":
                self._heard = True
            self._silent = 0
            if self._valid:
                self._valid = False
                self.stats.discarded += 1

        in_flight = (
            (self._async_task is not None and not self._async_task.done())
            or (self._future is not None and not self._future.done())
        )
        if (
            self._heard
            and self._silent * 1000 >= self.pause_ms * self.rate
            and not self._valid
            and not in_flight
        ):
            snap = audio() if callable(audio) else bytes(audio)
            self._start(snap)

    def _start(self, pcm: bytes) -> None:
        if self.transcribe_async is not None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            self._snap_noise_db = self.noise_db
            self._valid = True
            self.stats.started += 1
            self._async_task = loop.create_task(self.transcribe_async(pcm, self.rate))
            self._rest = b""
            return

        if self.transcribe_sync is not None:
            if self._executor is None:
                self._executor = concurrent.futures.ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="rivo-early-asr"
                )
            self._snap_noise_db = self.noise_db
            self._valid = True
            self.stats.started += 1
            self._future = self._executor.submit(self.transcribe_sync, pcm, self.rate)
            self._rest = b""

    def take_sync(self, *, timeout_s: float = 15.0) -> str | None:
        """Return speculative transcript synchronously if still valid, else None."""
        fut, valid = self._future, self._valid
        self._future, self._valid, self._snap_noise_db = None, False, None
        if fut is None:
            return None
        if not valid:
            fut.cancel()
            return None
        if self._rest and self._level(self._rest) != "quiet":
            fut.cancel()
            self.stats.discarded += 1
            return None
        t0 = time.perf_counter()
        try:
            text = fut.result(timeout=timeout_s)
        except Exception:
            return None
        if not (text or "").strip():
            return None
        self.stats.used += 1
        self.stats.wait_ms = (time.perf_counter() - t0) * 1000.0
        return text

    async def take(self) -> str | None:
        """Return speculative transcript asynchronously if still valid, else None."""
        task, valid = self._async_task, self._valid
        self._async_task, self._valid, self._snap_noise_db = None, False, None
        if task is None:
            return None
        if not valid:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            return None
        if self._rest and self._level(self._rest) != "quiet":
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.stats.discarded += 1
            return None
        t0 = time.perf_counter()
        try:
            text = await task
        except asyncio.CancelledError:
            raise
        except Exception:
            return None
        if not (text or "").strip():
            return None
        self.stats.used += 1
        self.stats.wait_ms = (time.perf_counter() - t0) * 1000.0
        return text

    def cancel(self) -> None:
        if self._async_task is not None:
            if not self._async_task.done():
                self._async_task.cancel()
            self._async_task = None
        if self._future is not None:
            self._future.cancel()
            self._future = None
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None
        self._valid = False
        self._snap_noise_db = None
