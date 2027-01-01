"""Long-form overlapping audio windowing, boundary deduplication & transcript reconciliation.

Supports spoken commands arbitrarily longer than a single ASR model window (e.g., 30s Whisper
context or Apple Speech's ~60s ceiling) without losing words at chunk boundaries or duplicating
overlapping phrases.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from app.voice.audio_pipeline import CANONICAL_SAMPLE_RATE, SAMPLE_WIDTH_BYTES
from app.voice.bilingual import (
    LanguageMode,
    detect_language_profile,
    normalize_bilingual_transcript,
    strip_diacritics_and_normalize,
)

TranscriptStatus = Literal["partial", "final", "incomplete", "failed"]


@dataclass(frozen=True)
class AudioWindow:
    seq: int
    start_s: float
    end_s: float
    pcm16: bytes
    sample_rate: int = CANONICAL_SAMPLE_RATE


@dataclass(frozen=True)
class ChunkTranscript:
    seq: int
    start_s: float
    end_s: float
    text: str
    status: TranscriptStatus = "final"
    language: str = "en"
    latency_ms: float = 0.0
    error: str = ""


@dataclass(frozen=True)
class TranscriptResult:
    text: str
    status: TranscriptStatus
    chunks: list[ChunkTranscript] = field(default_factory=list)
    language: str = "en"
    duration_s: float = 0.0
    backend: str = ""
    latency_ms: float = 0.0
    error: str = ""


class ASRTranscriber(Protocol):
    name: str

    def transcribe_pcm(
        self,
        pcm16: bytes,
        sample_rate: int = CANONICAL_SAMPLE_RATE,
        *,
        language_mode: LanguageMode = "bilingual",
        prompt: str = "",
    ) -> tuple[str, str]: ...


def split_pcm_overlapping_windows(
    pcm16: bytes,
    sample_rate: int = CANONICAL_SAMPLE_RATE,
    *,
    chunk_seconds: float = 25.0,
    overlap_seconds: float = 3.0,
) -> list[AudioWindow]:
    """Slice canonical 16-bit mono PCM into chronological overlapping windows."""
    usable = len(pcm16) - (len(pcm16) % SAMPLE_WIDTH_BYTES)
    if usable <= 0:
        return []
    data = pcm16[:usable]
    bps = sample_rate * SAMPLE_WIDTH_BYTES
    total_s = usable / bps

    chunk_bytes = max(SAMPLE_WIDTH_BYTES * sample_rate, int(chunk_seconds * bps))
    chunk_bytes -= chunk_bytes % SAMPLE_WIDTH_BYTES
    overlap_bytes = max(0, min(chunk_bytes // 2, int(overlap_seconds * bps)))
    overlap_bytes -= overlap_bytes % SAMPLE_WIDTH_BYTES
    step_bytes = max(SAMPLE_WIDTH_BYTES * sample_rate, chunk_bytes - overlap_bytes)

    if usable <= chunk_bytes:
        return [AudioWindow(seq=0, start_s=0.0, end_s=total_s, pcm16=data, sample_rate=sample_rate)]

    windows: list[AudioWindow] = []
    offset = 0
    seq = 0
    while offset < usable:
        end = min(usable, offset + chunk_bytes)
        windows.append(
            AudioWindow(
                seq=seq,
                start_s=offset / bps,
                end_s=end / bps,
                pcm16=data[offset:end],
                sample_rate=sample_rate,
            )
        )
        if end >= usable:
            break
        offset += step_bytes
        seq += 1
    return windows


def _norm_token(word: str) -> str:
    s = strip_diacritics_and_normalize(word)
    return re.sub(r"[^A-Za-z0-9\u0621-\u064a\u0660-\u0669]+", "", s)


def _tokens_similar(a: str, b: str) -> bool:
    if a == b:
        return True
    if not a or not b:
        return False
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) <= 2 or len(b) <= 2:
        return False
    # Fast Levenshtein <= 1 check for slight ASR boundary variations ("folder" vs "folders")
    i = j = edits = 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
        else:
            edits += 1
            if edits > 1:
                return False
            if len(a) > len(b):
                i += 1
            elif len(b) > len(a):
                j += 1
            else:
                i += 1
                j += 1
    return (edits + (len(a) - i) + (len(b) - j)) <= 1


def reconcile_overlap(left_text: str, right_text: str, *, max_window_words: int = 24) -> str:
    """Merge two overlapping chunk transcripts without losing words or duplicating the seam."""
    left = (left_text or "").strip()
    right = (right_text or "").strip()
    if not left:
        return right
    if not right:
        return left

    left_words = left.split()
    right_words = right.split()
    left_norm = [_norm_token(w) for w in left_words]
    right_norm = [_norm_token(w) for w in right_words]

    # Try exact/fuzzy suffix of left matching prefix of right (also tolerate 1 dropped edge word)
    max_k = min(max_window_words, len(left_words), len(right_words))
    best_overlap = 0
    best_right_skip = 0

    # Primary pass: exact suffix of left == prefix of right
    for k in range(max_k, 0, -1):
        matches = 0
        for idx in range(k):
            if _tokens_similar(left_norm[len(left_words) - k + idx], right_norm[idx]):
                matches += 1
        # Require 100% match for 1-2 words, >= 80% for 3+ words
        required = k if k <= 2 else max(2, int(round(k * 0.8)))
        if matches >= required:
            best_overlap = k
            best_right_skip = k
            break

    # Secondary pass: allow 1 trailing clipped word at end of left chunk or 1 leading clipped word in right
    if best_overlap == 0 and len(left_words) >= 3 and len(right_words) >= 3:
        tail_start = max(0, len(left_words) - max_window_words)
        head_limit = min(len(right_words), max_window_words)
        for li in range(tail_start, len(left_words) - 1):
            for ri in range(0, min(4, head_limit - 1)):
                span = 0
                while (
                    li + span < len(left_words)
                    and ri + span < head_limit
                    and _tokens_similar(left_norm[li + span], right_norm[ri + span])
                ):
                    span += 1
                if span >= 2 and (li + span) >= len(left_words) - 1:
                    best_overlap = span
                    best_right_skip = ri + span
                    # Trim any dangling single partial token after the seam on left
                    left_words = left_words[: li + span]
                    break
            if best_overlap >= 2:
                break

    merged = left_words + right_words[best_right_skip:]
    return " ".join(merged).strip()


def merge_chunk_transcripts(chunks: list[ChunkTranscript]) -> str:
    """Chronologically stitch chunk transcripts with overlap deduplication."""
    ordered = sorted(chunks, key=lambda c: (c.seq, c.start_s))
    combined = ""
    for ch in ordered:
        text = ch.text.strip()
        if not text:
            continue
        combined = reconcile_overlap(combined, text)
    return normalize_bilingual_transcript(combined)


class LongFormTranscriber:
    """Transcribe short or multi-minute PCM audio via overlapping windows & reconciliation."""

    def __init__(
        self,
        backend: ASRTranscriber,
        *,
        chunk_seconds: float = 25.0,
        overlap_seconds: float = 3.0,
        on_phase: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.backend = backend
        self.chunk_seconds = chunk_seconds
        self.overlap_seconds = overlap_seconds
        self._on_phase = on_phase

    def _emit_phase(self, phase: str, data: dict[str, Any] | None = None) -> None:
        if self._on_phase is not None:
            try:
                self._on_phase(phase, data or {})
            except Exception:
                pass

    def transcribe(
        self,
        pcm16: bytes,
        sample_rate: int = CANONICAL_SAMPLE_RATE,
        *,
        language_mode: LanguageMode = "bilingual",
        prompt: str = "",
        is_cancelled: Callable[[], bool] | None = None,
    ) -> TranscriptResult:
        t0 = time.perf_counter()
        usable = len(pcm16) - (len(pcm16) % SAMPLE_WIDTH_BYTES)
        duration_s = usable / max(1, sample_rate * SAMPLE_WIDTH_BYTES)
        if usable <= 0:
            return TranscriptResult(
                text="",
                status="incomplete",
                duration_s=0.0,
                backend=self.backend.name,
            )

        windows = split_pcm_overlapping_windows(
            pcm16[:usable],
            sample_rate,
            chunk_seconds=self.chunk_seconds,
            overlap_seconds=self.overlap_seconds,
        )
        self._emit_phase("transcribing", {"windows": len(windows), "duration_s": round(duration_s, 2)})

        chunk_results: list[ChunkTranscript] = []
        rolling_prompt = prompt
        failed_chunks = 0

        for win in windows:
            if is_cancelled is not None and is_cancelled():
                return TranscriptResult(
                    text=merge_chunk_transcripts(chunk_results),
                    status="incomplete",
                    chunks=chunk_results,
                    duration_s=duration_s,
                    backend=self.backend.name,
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    error="cancelled",
                )
            if win.seq > 0:
                self._emit_phase("more_audio", {"chunk_seq": win.seq, "start_s": win.start_s})

            ct0 = time.perf_counter()
            try:
                raw_text, lang = self.backend.transcribe_pcm(
                    win.pcm16,
                    win.sample_rate,
                    language_mode=language_mode,
                    prompt=rolling_prompt,
                )
                cleaned = normalize_bilingual_transcript(raw_text)
                chunk_results.append(
                    ChunkTranscript(
                        seq=win.seq,
                        start_s=win.start_s,
                        end_s=win.end_s,
                        text=cleaned,
                        status="final",
                        language=lang or detect_language_profile(cleaned),
                        latency_ms=(time.perf_counter() - ct0) * 1000.0,
                    )
                )
                # Feed tail context into next chunk prompt for consistent technical vocabulary
                if cleaned:
                    tail = " ".join(cleaned.split()[-14:])
                    rolling_prompt = f"{prompt} {tail}".strip()[-260:]
            except Exception as exc:
                failed_chunks += 1
                chunk_results.append(
                    ChunkTranscript(
                        seq=win.seq,
                        start_s=win.start_s,
                        end_s=win.end_s,
                        text="",
                        status="failed",
                        latency_ms=(time.perf_counter() - ct0) * 1000.0,
                        error=str(exc),
                    )
                )

        self._emit_phase("finalizing", {"chunks": len(chunk_results)})
        merged = merge_chunk_transcripts(chunk_results)
        total_ms = (time.perf_counter() - t0) * 1000.0

        if failed_chunks == len(windows):
            err = "; ".join(c.error for c in chunk_results if c.error)[:240]
            self._emit_phase("failed", {"error": err})
            return TranscriptResult(
                text="",
                status="failed",
                chunks=chunk_results,
                duration_s=duration_s,
                backend=self.backend.name,
                latency_ms=total_ms,
                error=err or "All transcription chunks failed.",
            )

        status: TranscriptStatus = "incomplete" if (failed_chunks > 0 or not merged) else "final"
        self._emit_phase("transcript_complete" if status == "final" else "incomplete", {"chars": len(merged)})
        return TranscriptResult(
            text=merged,
            status=status,
            chunks=chunk_results,
            language=detect_language_profile(merged),
            duration_s=duration_s,
            backend=self.backend.name,
            latency_ms=total_ms,
        )
