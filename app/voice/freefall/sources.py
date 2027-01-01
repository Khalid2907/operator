"""Strict PCM16 WAV I/O, fast pure-Python resampling, and paced WAV chunk replay.

Ported from Freefall (`src/freefall/audio/sources.py`, MIT License, Copyright 2026 Freefall contributors).
"""

from __future__ import annotations

import array
import asyncio
import os
import wave
from collections.abc import AsyncIterator
from pathlib import Path
from time import monotonic

CHUNK_MS = 30


def read_wav(path: str | Path) -> tuple[bytes, int]:
    """Return (mono PCM16LE bytes, sample_rate). Reject incomplete/truncated frames before ASR."""
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError("only 16-bit PCM WAV is supported")
        rate = w.getframerate()
        if rate <= 0:
            raise ValueError("WAV sample rate must be positive")
        ch = w.getnchannels()
        frames = w.getnframes()
        data = w.readframes(frames)
        if len(data) != frames * ch * 2:
            raise ValueError("truncated PCM WAV: audio ends before the declared frame count")
        if w.readframes(1):
            raise ValueError("truncated PCM WAV: incomplete final frame")
    if ch == 1:
        return data, rate
    samples = array.array("h")
    samples.frombytes(data)
    mono = array.array("h", (sum(samples[i : i + ch]) // ch for i in range(0, len(samples), ch)))
    return mono.tobytes(), rate


def write_wav(path: str | Path, pcm: bytes, rate: int) -> None:
    if rate <= 0:
        raise ValueError("WAV sample rate must be positive")
    if len(pcm) % 2:
        raise ValueError("PCM16 audio must contain whole samples")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


def resample(pcm: bytes, src: int, dst: int) -> bytes:
    """Fast pure-Python resampling of mono PCM16 (exact decimation for 48k->16k and 24k->16k)."""
    if src == dst or not pcm:
        return pcm
    s = array.array("h")
    s.frombytes(pcm[: len(pcm) // 2 * 2])
    n = int(len(s) * dst / src)
    if n <= 0:
        return b""
    if src > dst > 0 and src % dst == 0:
        step = src // dst
        return s[: n * step : step].tobytes()
    out = array.array("h", [0]) * n
    if 2 * src == 3 * dst:
        # Fast exact 24 kHz -> 16 kHz path
        out[::2] = s[:-1:3]
        for i, a, b in zip(range(1, n, 2), s[1::3], s[2::3]):
            out[i] = int((a + b) / 2)
        return out.tobytes()
    for i in range(n):
        pos = i * src / dst
        j = int(pos)
        frac = pos - j
        a = s[j] if j < len(s) else 0
        b = s[j + 1] if j + 1 < len(s) else a
        out[i] = int(a + (b - a) * frac)
    return out.tobytes()


async def wav_chunks(
    path: str | Path, realtime: bool = True, chunk_ms: int = CHUNK_MS
) -> AsyncIterator[tuple[bytes, int]]:
    """Yield (pcm16_bytes, sample_rate) chunks from a WAV file, optionally paced at real-time."""
    source = Path(path).expanduser() if str(path).startswith(("~/", "~" + os.sep)) else path
    pcm, rate = read_wav(source)
    step = max(1, rate * chunk_ms // 1000) * 2
    started = monotonic() if realtime else 0.0
    for i in range(0, len(pcm), step):
        if realtime:
            deadline = started + min(i + step, len(pcm)) / (2 * rate)
            await asyncio.sleep(max(0.0, deadline - monotonic()))
        yield pcm[i : i + step], rate
