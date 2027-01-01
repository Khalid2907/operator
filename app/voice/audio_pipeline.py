"""Audio framing, timestamped ring buffering, and Adaptive VAD with clause-aware endpointing.

Solves P0 long-command truncation and noisy-room runaway capture with zero external
ML dependencies (pure Python `array` + `math`, matching Apple Silicon M5 efficiency).
"""

from __future__ import annotations

import array
import io
import math
import wave
from collections import deque
from dataclasses import dataclass
from typing import Any, Literal

from app.voice.bilingual import is_incomplete_clause
from app.voice.freefall.sources import resample as _freefall_resample
from app.voice.freefall.utterance import heard_speech

__all__ = [
    "CANONICAL_CHANNELS",
    "CANONICAL_SAMPLE_RATE",
    "SAMPLE_WIDTH_BYTES",
    "AdaptiveVAD",
    "AudioFrame",
    "AudioRingBuffer",
    "PipelineEvent",
    "PipelineEventKind",
    "VADConfig",
    "heard_speech",
    "normalized_rms",
    "pcm16_to_wav",
    "read_wav_pcm16",
    "resample_pcm16_mono",
    "rms_dbfs",
    "zero_crossing_rate",
]

CANONICAL_SAMPLE_RATE = 16_000
CANONICAL_CHANNELS = 1
SAMPLE_WIDTH_BYTES = 2


def rms_dbfs(pcm16: bytes) -> float:
    """Compute RMS level in dBFS (-120.0 .. 0.0) from little-endian 16-bit signed PCM."""
    usable = len(pcm16) - (len(pcm16) % 2)
    if usable <= 0:
        return -120.0
    samples = array.array("h")
    samples.frombytes(pcm16[:usable])
    if not samples:
        return -120.0
    mean_sq = sum(s * s for s in samples) / len(samples)
    if mean_sq <= 0.0:
        return -120.0
    return 20.0 * math.log10(math.sqrt(mean_sq) / 32768.0)


def normalized_rms(pcm16: bytes) -> float:
    """Return linear RMS amplitude in [0.0, 1.0]."""
    db = rms_dbfs(pcm16)
    if db <= -100.0:
        return 0.0
    return min(1.0, 10.0 ** (db / 20.0))


def zero_crossing_rate(pcm16: bytes) -> float:
    """Return frame zero-crossing rate in [0.0, 1.0] (helps distinguish speech vs pure tone/hum)."""
    usable = len(pcm16) - (len(pcm16) % 2)
    if usable < 4:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm16[:usable])
    if len(samples) < 2:
        return 0.0
    crossings = 0
    prev_pos = samples[0] >= 0
    for s in samples[1:]:
        cur_pos = s >= 0
        if cur_pos != prev_pos:
            crossings += 1
            prev_pos = cur_pos
    return crossings / (len(samples) - 1)


def resample_pcm16_mono(
    pcm16: bytes,
    src_rate: int,
    dst_rate: int = CANONICAL_SAMPLE_RATE,
    src_channels: int = 1,
) -> bytes:
    """Convert arbitrary mono/multi-channel PCM16 to canonical 16 kHz mono PCM16."""
    if not pcm16 or src_rate <= 0 or dst_rate <= 0:
        return b""
    usable = len(pcm16) - (len(pcm16) % (2 * max(1, src_channels)))
    if usable <= 0:
        return b""
    raw = array.array("h")
    raw.frombytes(pcm16[:usable])

    if src_channels > 1:
        frame_count = len(raw) // src_channels
        mono = array.array("h", [0] * frame_count)
        for i in range(frame_count):
            base = i * src_channels
            acc = 0
            for ch in range(src_channels):
                acc += raw[base + ch]
            mono[i] = int(acc / src_channels)
    else:
        mono = raw

    if src_rate == dst_rate or len(mono) < 2:
        return mono.tobytes()

    return _freefall_resample(mono.tobytes(), src_rate, dst_rate)


def pcm16_to_wav(pcm16: bytes, sample_rate: int = CANONICAL_SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(CANONICAL_CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH_BYTES)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16)
    return buf.getvalue()


def read_wav_pcm16(path_or_bytes: bytes | str) -> tuple[bytes, int]:
    """Read WAV bytes or file path into canonical 16 kHz mono PCM16 + sample rate."""
    if isinstance(path_or_bytes, bytes):
        stream: Any = io.BytesIO(path_or_bytes)
    else:
        stream = path_or_bytes
    with wave.open(stream, "rb") as wf:
        channels = wf.getnchannels()
        width = wf.getsampwidth()
        rate = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    if width != 2:
        raise ValueError(f"Unsupported WAV sample width: {width} bytes (expected 16-bit PCM)")
    mono_16k = resample_pcm16_mono(raw, rate, CANONICAL_SAMPLE_RATE, src_channels=channels)
    return mono_16k, CANONICAL_SAMPLE_RATE


@dataclass(frozen=True)
class AudioFrame:
    """Single timestamped, sequence-tracked canonical PCM16 audio chunk."""

    seq: int
    timestamp_s: float
    pcm16: bytes
    sample_rate: int = CANONICAL_SAMPLE_RATE
    channels: int = CANONICAL_CHANNELS

    @property
    def num_samples(self) -> int:
        return len(self.pcm16) // (SAMPLE_WIDTH_BYTES * max(1, self.channels))

    @property
    def duration_s(self) -> float:
        return self.num_samples / max(1, self.sample_rate)


@dataclass
class VADConfig:
    """Configurable Adaptive VAD & long-command endpointing parameters."""

    sample_rate: int = CANONICAL_SAMPLE_RATE
    min_speech_db: float = -42.0
    speech_margin_db: float = 10.0
    min_speech_ms: int = 180
    silence_endpoint_s: float = 2.0
    clause_extension_s: float = 1.2
    trigger_only_silence_s: float = 4.5
    max_command_seconds: float = 180.0
    pre_roll_ms: int = 400
    post_roll_ms: int = 300
    noise_escape_ms: int = 900
    noise_escape_db: float = 10.0
    noise_steady_db: float = 6.0
    chunk_seconds: float = 25.0
    overlap_seconds: float = 3.0
    initial_noise_db: float = -58.0

    def clamped(self) -> VADConfig:
        return VADConfig(
            sample_rate=max(8000, int(self.sample_rate)),
            min_speech_db=max(-65.0, min(-20.0, float(self.min_speech_db))),
            speech_margin_db=max(4.0, min(24.0, float(self.speech_margin_db))),
            min_speech_ms=max(60, min(1000, int(self.min_speech_ms))),
            silence_endpoint_s=max(0.8, min(5.0, float(self.silence_endpoint_s))),
            clause_extension_s=max(0.0, min(2.5, float(self.clause_extension_s))),
            trigger_only_silence_s=max(2.0, min(10.0, float(self.trigger_only_silence_s))),
            max_command_seconds=max(15.0, min(600.0, float(self.max_command_seconds))),
            pre_roll_ms=max(100, min(1500, int(self.pre_roll_ms))),
            post_roll_ms=max(0, min(1000, int(self.post_roll_ms))),
            noise_escape_ms=max(0, min(3000, int(self.noise_escape_ms))),
            noise_escape_db=max(4.0, min(24.0, float(self.noise_escape_db))),
            noise_steady_db=max(2.0, min(14.0, float(self.noise_steady_db))),
            chunk_seconds=max(10.0, min(45.0, float(self.chunk_seconds))),
            overlap_seconds=max(1.0, min(8.0, float(self.overlap_seconds))),
            initial_noise_db=max(-75.0, min(-30.0, float(self.initial_noise_db))),
        )


class AudioRingBuffer:
    """Bounded, sequence-tracked audio ring buffer with pre-roll and overflow observability."""

    def __init__(self, *, max_seconds: float = 180.0, pre_roll_ms: int = 400, sample_rate: int = CANONICAL_SAMPLE_RATE) -> None:
        self.sample_rate = sample_rate
        self.max_bytes = int(max_seconds * sample_rate * SAMPLE_WIDTH_BYTES)
        self.pre_roll_bytes = int((pre_roll_ms / 1000.0) * sample_rate * SAMPLE_WIDTH_BYTES)
        self._pre_roll: deque[AudioFrame] = deque()
        self._pre_roll_size = 0
        self._active_frames: deque[AudioFrame] = deque()
        self._active_bytes = 0
        self._last_seq: int = -1
        self.sequence_gaps: int = 0
        self.overflow_evictions: int = 0

    def push_pre_roll(self, frame: AudioFrame) -> None:
        self._check_seq(frame.seq)
        self._pre_roll.append(frame)
        self._pre_roll_size += len(frame.pcm16)
        while self._pre_roll and self._pre_roll_size > self.pre_roll_bytes:
            old = self._pre_roll.popleft()
            self._pre_roll_size -= len(old.pcm16)

    def activate_with_pre_roll(self) -> None:
        """Seed active command buffer with preserved pre-roll frames so first syllables aren't clipped."""
        self._active_frames.clear()
        self._active_bytes = 0
        while self._pre_roll:
            fr = self._pre_roll.popleft()
            self._active_frames.append(fr)
            self._active_bytes += len(fr.pcm16)
        self._pre_roll_size = 0

    def push_active(self, frame: AudioFrame) -> bool:
        """Append frame to active command buffer. Returns True if backpressure eviction occurred."""
        self._check_seq(frame.seq)
        self._active_frames.append(frame)
        self._active_bytes += len(frame.pcm16)
        evicted = False
        while self._active_frames and self._active_bytes > self.max_bytes:
            old = self._active_frames.popleft()
            self._active_bytes -= len(old.pcm16)
            self.overflow_evictions += 1
            evicted = True
        return evicted

    def _check_seq(self, seq: int) -> None:
        if self._last_seq >= 0 and seq > self._last_seq + 1:
            self.sequence_gaps += seq - self._last_seq - 1
        self._last_seq = max(self._last_seq, seq)

    @property
    def active_duration_s(self) -> float:
        return self._active_bytes / (SAMPLE_WIDTH_BYTES * max(1, self.sample_rate))

    def snapshot_pcm(self) -> bytes:
        return b"".join(f.pcm16 for f in self._active_frames)

    def snapshot_window(self, start_byte: int, end_byte: int | None = None) -> bytes:
        full = self.snapshot_pcm()
        if end_byte is None:
            return full[start_byte:]
        return full[start_byte:end_byte]

    def clear_active(self) -> None:
        self._active_frames.clear()
        self._active_bytes = 0

    def reset(self) -> None:
        self._pre_roll.clear()
        self._pre_roll_size = 0
        self._active_frames.clear()
        self._active_bytes = 0
        self._last_seq = -1


PipelineEventKind = Literal[
    "speech_start",
    "speech_active",
    "chunk_ready",
    "endpoint_detected",
    "speech_end",
    "noise_escaped",
]


@dataclass
class PipelineEvent:
    kind: PipelineEventKind
    timestamp_s: float
    pcm16: bytes = b""
    chunk_seq: int = 0
    chunk_start_s: float = 0.0
    chunk_end_s: float = 0.0
    db: float = -120.0
    noise_db: float = -60.0
    reason: str = ""


class AdaptiveVAD:
    """Adaptive dBFS noise-floor VAD with steady noise escape, clause-aware endpointing & chunking."""

    def __init__(self, config: VADConfig | None = None) -> None:
        self.cfg = (config or VADConfig()).clamped()
        self.noise_db: float = self.cfg.initial_noise_db
        self.buffer = AudioRingBuffer(
            max_seconds=self.cfg.max_command_seconds,
            pre_roll_ms=self.cfg.pre_roll_ms,
            sample_rate=self.cfg.sample_rate,
        )
        self._seq: int = 0
        self._total_samples: int = 0
        self._active: bool = False
        self._voiced_onset_samples: int = 0
        self._silent_samples: int = 0
        self._post_roll_remaining: int = 0
        self._awaiting_post_roll: bool = False
        self._end_reason: str = ""

        # Steady noise escape tracking (inspired by Freefall vad.py)
        self._peak_db: float = -120.0
        self._steady_samples: int = 0
        self._steady_lo: float = 0.0
        self._steady_hi: float = 0.0

        # Long-form streaming chunk tracking
        self._utterance_start_s: float = 0.0
        self._last_chunk_emitted_byte: int = 0
        self._chunk_seq: int = 0
        self._trigger_only: bool = False
        self._partial_text: str = ""

    @property
    def is_active(self) -> bool:
        return self._active

    @property
    def speech_threshold_db(self) -> float:
        return max(self.cfg.min_speech_db, self.noise_db + self.cfg.speech_margin_db)

    def set_context_hints(self, *, partial_text: str = "", trigger_only: bool = False) -> None:
        """Supply live partial transcript / wake-only state for adaptive endpoint extension."""
        self._partial_text = partial_text
        self._trigger_only = trigger_only

    def effective_silence_window_s(self) -> float:
        if self._trigger_only:
            return self.cfg.trigger_only_silence_s
        if is_incomplete_clause(self._partial_text):
            return self.cfg.silence_endpoint_s + self.cfg.clause_extension_s
        return self.cfg.silence_endpoint_s

    def feed(self, pcm16: bytes, *, timestamp_s: float | None = None) -> list[PipelineEvent]:
        """Ingest one canonical 16 kHz mono PCM16 chunk and return lifecycle events."""
        if not pcm16:
            return []
        usable = len(pcm16) - (len(pcm16) % 2)
        if usable <= 0:
            return []
        chunk = pcm16[:usable]
        num_samples = usable // 2
        self._total_samples += num_samples
        ts = timestamp_s if timestamp_s is not None else (self._total_samples / self.cfg.sample_rate)

        frame = AudioFrame(
            seq=self._seq,
            timestamp_s=ts,
            pcm16=chunk,
            sample_rate=self.cfg.sample_rate,
        )
        self._seq += 1

        db = rms_dbfs(chunk)
        threshold = self.speech_threshold_db
        voiced = db > threshold

        # Asymmetric adaptive noise floor update when non-speech
        if not self._active and not voiced:
            alpha = 0.08 if db < self.noise_db else 0.02
            self.noise_db = max(-75.0, min(-25.0, self.noise_db + (db - self.noise_db) * alpha))

        events: list[PipelineEvent] = []

        if not self._active:
            self.buffer.push_pre_roll(frame)
            if voiced:
                self._voiced_onset_samples += num_samples
                self._peak_db = max(self._peak_db, db)
            else:
                self._voiced_onset_samples = 0
                self._peak_db = -120.0

            if self._voiced_onset_samples * 1000 >= self.cfg.min_speech_ms * self.cfg.sample_rate:
                self._active = True
                self._silent_samples = 0
                self._steady_samples = 0
                self._awaiting_post_roll = False
                self._post_roll_remaining = 0
                self._utterance_start_s = max(0.0, ts - (self.cfg.pre_roll_ms / 1000.0))
                self._last_chunk_emitted_byte = 0
                self._chunk_seq = 0
                self.buffer.activate_with_pre_roll()
                events.append(
                    PipelineEvent(
                        kind="speech_start",
                        timestamp_s=ts,
                        db=db,
                        noise_db=self.noise_db,
                        reason="vad_onset",
                    )
                )
            return events

        # Active utterance path
        self.buffer.push_active(frame)

        # If we were draining post-roll and the speaker resumed talking, cancel endpoint!
        if self._awaiting_post_roll:
            if voiced:
                self._awaiting_post_roll = False
                self._silent_samples = 0
                self._steady_samples = 0
                self._peak_db = max(self._peak_db, db)
            else:
                self._post_roll_remaining -= num_samples
                if self._post_roll_remaining <= 0:
                    events.append(self._finalize_utterance(ts, db, self._end_reason))
                return events

        if voiced:
            self._peak_db = max(self._peak_db, db)
            self._silent_samples = 0
        else:
            self._silent_samples += num_samples

        self._update_steady_noise(db, voiced, num_samples)

        # Emit overlapping long-form chunks while the user keeps talking past chunk_seconds
        chunk_bytes = int(self.cfg.chunk_seconds * self.cfg.sample_rate * SAMPLE_WIDTH_BYTES)
        overlap_bytes = int(self.cfg.overlap_seconds * self.cfg.sample_rate * SAMPLE_WIDTH_BYTES)
        step_bytes = max(SAMPLE_WIDTH_BYTES, chunk_bytes - overlap_bytes)
        cur_bytes = self.buffer._active_bytes
        if cur_bytes - self._last_chunk_emitted_byte >= chunk_bytes:
            win_start = self._last_chunk_emitted_byte
            win_end = win_start + chunk_bytes
            win_pcm = self.buffer.snapshot_window(win_start, win_end)
            c_start_s = self._utterance_start_s + (win_start / (SAMPLE_WIDTH_BYTES * self.cfg.sample_rate))
            c_end_s = self._utterance_start_s + (win_end / (SAMPLE_WIDTH_BYTES * self.cfg.sample_rate))
            events.append(
                PipelineEvent(
                    kind="chunk_ready",
                    timestamp_s=ts,
                    pcm16=win_pcm,
                    chunk_seq=self._chunk_seq,
                    chunk_start_s=c_start_s,
                    chunk_end_s=c_end_s,
                    db=db,
                    noise_db=self.noise_db,
                    reason="longform_window",
                )
            )
            self._chunk_seq += 1
            self._last_chunk_emitted_byte += step_bytes

        # Check endpoint conditions
        escaped = (
            self.cfg.noise_escape_ms > 0
            and self._steady_samples * 1000 >= self.cfg.noise_escape_ms * self.cfg.sample_rate
        )
        silence_s = self._silent_samples / self.cfg.sample_rate
        effective_silence = self.effective_silence_window_s()
        max_reached = self.buffer.active_duration_s >= self.cfg.max_command_seconds

        if escaped or silence_s >= effective_silence or max_reached:
            if escaped:
                self.noise_db = min(-25.0, max(self.noise_db, self._steady_hi))
                reason = "noise_escape"
                events.append(
                    PipelineEvent(
                        kind="noise_escaped",
                        timestamp_s=ts,
                        db=db,
                        noise_db=self.noise_db,
                        reason=reason,
                    )
                )
            elif max_reached:
                reason = "max_command_duration"
            else:
                reason = f"silence>={effective_silence:.2f}s"

            events.append(
                PipelineEvent(
                    kind="endpoint_detected",
                    timestamp_s=ts,
                    db=db,
                    noise_db=self.noise_db,
                    reason=reason,
                )
            )

            post_samples = int((self.cfg.post_roll_ms / 1000.0) * self.cfg.sample_rate)
            if post_samples > 0 and not max_reached and not escaped:
                self._awaiting_post_roll = True
                self._post_roll_remaining = post_samples
                self._end_reason = reason
            else:
                events.append(self._finalize_utterance(ts, db, reason))
        else:
            events.append(
                PipelineEvent(
                    kind="speech_active",
                    timestamp_s=ts,
                    db=db,
                    noise_db=self.noise_db,
                )
            )

        return events

    def flush(self, *, reason: str = "stream_end") -> list[PipelineEvent]:
        """Force-close any open utterance cleanly on stream EOF or PTT release."""
        if not self._active:
            return []
        ts = self._total_samples / max(1, self.cfg.sample_rate)
        return [self._finalize_utterance(ts, self.noise_db, reason)]

    def reset(self) -> None:
        self._active = False
        self._voiced_onset_samples = 0
        self._silent_samples = 0
        self._steady_samples = 0
        self._awaiting_post_roll = False
        self._post_roll_remaining = 0
        self._peak_db = -120.0
        self._last_chunk_emitted_byte = 0
        self._chunk_seq = 0
        self._partial_text = ""
        self._trigger_only = False
        self.buffer.clear_active()

    def _finalize_utterance(self, ts: float, db: float, reason: str) -> PipelineEvent:
        pcm = self.buffer.snapshot_pcm()
        start_s = self._utterance_start_s
        self.reset()
        return PipelineEvent(
            kind="speech_end",
            timestamp_s=ts,
            pcm16=pcm,
            chunk_seq=self._chunk_seq,
            chunk_start_s=start_s,
            chunk_end_s=ts,
            db=db,
            noise_db=self.noise_db,
            reason=reason,
        )

    def _update_steady_noise(self, db: float, voiced: bool, samples: int) -> None:
        if not voiced:
            return
        if db > self._peak_db - self.cfg.noise_escape_db:
            self._steady_samples = 0
            return
        lo = min(self._steady_lo, db) if self._steady_samples else db
        hi = max(self._steady_hi, db) if self._steady_samples else db
        if self._steady_samples and (hi - lo) <= self.cfg.noise_steady_db:
            self._steady_lo, self._steady_hi = lo, hi
            self._steady_samples += samples
        else:
            self._steady_lo = self._steady_hi = db
            self._steady_samples = samples
