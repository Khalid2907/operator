"""Pluggable local Hybrid ASR engine (whisper.cpp Metal GPU + Apple Speech native fallback).

Runs on-demand only when speech ends or a long-form chunk boundary triggers,
keeping idle RAM usage at ~0 MB while supporting true offline English + Egyptian
Arabic code-switching on Apple Silicon M5.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.voice.audio_pipeline import CANONICAL_SAMPLE_RATE, pcm16_to_wav
from app.voice.bilingual import (
    BILINGUAL_WHISPER_PROMPT,
    LanguageMode,
    detect_language_profile,
    normalize_bilingual_transcript,
)
from app.voice.freefall.local_whisper import LocalWhisperClient, LocalWhisperServer
from app.voice.freefall.utterance import clean_transcript, heard_speech
from app.voice.longform import ASRTranscriber, LongFormTranscriber, TranscriptResult

DEFAULT_WHISPER_MODEL_PATHS: tuple[Path, ...] = (
    Path.home() / ".rivo-private" / "models" / "whisper" / "ggml-small-q5_1.bin",
    Path.home() / ".rivo-private" / "models" / "whisper" / "ggml-small.bin",
    Path.home() / ".rivo-private" / "models" / "whisper" / "ggml-base-q5_1.bin",
    Path.home() / ".rivo-private" / "models" / "whisper" / "ggml-base.bin",
    Path.home() / ".rivo-private" / "models" / "whisper" / "ggml-large-v3-turbo-q5_0.bin",
)


def find_whisper_cli() -> Path | None:
    """Locate Homebrew or PATH `whisper-cli` (whisper.cpp)."""
    env_bin = os.getenv("RIVO_WHISPER_CLI", "").strip()
    if env_bin and Path(env_bin).is_file():
        return Path(env_bin)
    for candidate in (
        shutil.which("whisper-cli"),
        "/opt/homebrew/bin/whisper-cli",
        "/usr/local/bin/whisper-cli",
    ):
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    return None


def find_whisper_model() -> Path | None:
    """Locate an installed local GGML Whisper model."""
    env_model = os.getenv("RIVO_WHISPER_MODEL", "").strip()
    if env_model and Path(env_model).is_file():
        return Path(env_model)
    for path in DEFAULT_WHISPER_MODEL_PATHS:
        if path.is_file() and path.stat().st_size > 1_000_000:
            return path
    return None


class WhisperCppBackend:
    """Apple Silicon Metal-accelerated local whisper.cpp ASR supporting EN + ar-EG code-switching."""

    name = "whisper.cpp"

    def __init__(
        self,
        *,
        cli_path: Path | None = None,
        model_path: Path | None = None,
        threads: int = 4,
        timeout_s: float = 35.0,
    ) -> None:
        self._cli_path = cli_path
        self._model_path = model_path
        self.threads = max(1, min(8, int(threads)))
        self.timeout_s = max(5.0, float(timeout_s))

    @property
    def cli_path(self) -> Path | None:
        return self._cli_path or find_whisper_cli()

    @property
    def model_path(self) -> Path | None:
        return self._model_path or find_whisper_model()

    def is_available(self) -> bool:
        return self.cli_path is not None and self.model_path is not None

    def transcribe_pcm(
        self,
        pcm16: bytes,
        sample_rate: int = CANONICAL_SAMPLE_RATE,
        *,
        language_mode: LanguageMode = "bilingual",
        prompt: str = "",
    ) -> tuple[str, str]:
        cli = self.cli_path
        model = self.model_path
        if cli is None or model is None:
            raise RuntimeError("whisper-cli or GGML model is not installed.")
        if not heard_speech(pcm16, sample_rate):
            return "", "en"

        wav_bytes = pcm16_to_wav(pcm16, sample_rate)
        lang_flag = "auto"
        if language_mode == "en-US":
            lang_flag = "en"
        elif language_mode == "ar-EG":
            lang_flag = "ar"

        use_prompt = (prompt or BILINGUAL_WHISPER_PROMPT).strip()

        with tempfile.TemporaryDirectory(prefix="rivo_asr_") as td:
            wav_path = Path(td) / "chunk.wav"
            out_prefix = Path(td) / "out"
            wav_path.write_bytes(wav_bytes)

            cmd = [
                str(cli),
                "-m",
                str(model),
                "-f",
                str(wav_path),
                "-l",
                lang_flag,
                "-t",
                str(self.threads),
                "-oj",
                "-of",
                str(out_prefix),
                "--no-prints",
            ]
            if use_prompt:
                cmd.extend(["--prompt", use_prompt])

            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=self.timeout_s,
                check=False,
            )
            json_path = Path(f"{out_prefix}.json")
            if proc.returncode != 0 and not json_path.exists():
                raise RuntimeError(
                    f"whisper-cli failed (exit {proc.returncode}): {(proc.stderr or proc.stdout).strip()[:200]}"
                )

            if json_path.exists():
                payload = json.loads(json_path.read_text(encoding="utf-8", errors="replace"))
                segments = payload.get("transcription") or []
                text = " ".join(str(seg.get("text", "")).strip() for seg in segments).strip()
                detected_lang = str((payload.get("result") or {}).get("language", "")).strip()
                cleaned = normalize_bilingual_transcript(clean_transcript(text))
                return cleaned, detected_lang or detect_language_profile(cleaned)

            cleaned = normalize_bilingual_transcript(clean_transcript(proc.stdout))
            return cleaned, detect_language_profile(cleaned)


class AppleSpeechFileBackend:
    """Native macOS SFSpeechURLRecognitionRequest fallback via `rivo-speech transcribe`."""

    name = "apple-speech"

    def __init__(self, binary_resolver: Callable[[], Path], *, timeout_s: float = 25.0) -> None:
        self._resolve_binary = binary_resolver
        self.timeout_s = max(5.0, float(timeout_s))

    def is_available(self) -> bool:
        try:
            return self._resolve_binary().exists()
        except Exception:
            return False

    def transcribe_pcm(
        self,
        pcm16: bytes,
        sample_rate: int = CANONICAL_SAMPLE_RATE,
        *,
        language_mode: LanguageMode = "bilingual",
        prompt: str = "",
    ) -> tuple[str, str]:
        _ = prompt
        if not heard_speech(pcm16, sample_rate):
            return "", "en"
        binary = self._resolve_binary()
        wav_bytes = pcm16_to_wav(pcm16, sample_rate)
        locale = "ar-EG" if language_mode == "ar-EG" else "en-US"

        with tempfile.TemporaryDirectory(prefix="rivo_apple_asr_") as td:
            wav_path = Path(td) / "chunk.wav"
            wav_path.write_bytes(wav_bytes)
            proc = subprocess.run(
                [str(binary), "transcribe", str(wav_path), "--locale", locale],
                capture_output=True,
                text=True,
                timeout=self.timeout_s,
                check=False,
            )
            best = ""
            err_msg = ""
            for line in proc.stdout.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if ev.get("type") == "final":
                    best = str(ev.get("text", "")).strip()
                elif ev.get("type") == "error":
                    err_msg = str(ev.get("message", ""))
            if err_msg and not best:
                raise RuntimeError(err_msg)
            cleaned = normalize_bilingual_transcript(clean_transcript(best))
            return cleaned, detect_language_profile(cleaned)


class HybridASREngine:
    """Selects optimal local ASR backend (warm whisper-server -> whisper.cpp CLI -> Apple Speech)."""

    def __init__(
        self,
        *,
        whisper: WhisperCppBackend | None = None,
        apple: AppleSpeechFileBackend | None = None,
        whisper_server: LocalWhisperServer | None = None,
        whisper_client: LocalWhisperClient | None = None,
        chunk_seconds: float = 25.0,
        overlap_seconds: float = 3.0,
        on_phase: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.whisper = whisper or WhisperCppBackend()
        self.apple = apple
        self.whisper_server: LocalWhisperServer | None = whisper_server or (
            LocalWhisperServer(self.whisper.model_path) if self.whisper.model_path is not None else None
        )
        self.whisper_client: LocalWhisperClient | None = whisper_client or (
            LocalWhisperClient(self.whisper_server.base_url) if self.whisper_server is not None else None
        )
        self.chunk_seconds = chunk_seconds
        self.overlap_seconds = overlap_seconds
        self._on_phase = on_phase

    @property
    def whisper_server_running(self) -> bool:
        return bool(self.whisper_server is not None and self.whisper_server.is_running())

    def ensure_warm_server(self, *, wait_s: float = 8.0) -> bool:
        """Start the local loopback whisper-server (127.0.0.1) for ~150 ms warm Metal GPU ASR."""
        if self.whisper_server is None or not self.whisper_server.is_supported():
            return False
        return self.whisper_server.start(wait_s=wait_s)

    def stop_warm_server(self) -> None:
        if self.whisper_server is not None:
            self.whisper_server.stop()

    def status(self) -> dict[str, Any]:
        return {
            "whisper_available": self.whisper.is_available(),
            "whisper_cli": str(self.whisper.cli_path) if self.whisper.cli_path else None,
            "whisper_model": str(self.whisper.model_path) if self.whisper.model_path else None,
            "whisper_server_supported": bool(self.whisper_server and self.whisper_server.is_supported()),
            "whisper_server_running": self.whisper_server_running,
            "whisper_server_url": self.whisper_client.base_url if self.whisper_client else None,
            "apple_file_available": bool(self.apple and self.apple.is_available()),
        }

    def transcribe(
        self,
        pcm16: bytes,
        sample_rate: int = CANONICAL_SAMPLE_RATE,
        *,
        language_mode: LanguageMode = "bilingual",
        prompt: str = "",
        prefer_whisper: bool = True,
        fallback_text: str = "",
        is_cancelled: Callable[[], bool] | None = None,
    ) -> TranscriptResult:
        """Transcribe short or multi-minute PCM audio with silence gating, warm server & fallback."""
        cleaned_fallback = normalize_bilingual_transcript(clean_transcript(fallback_text))
        if not heard_speech(pcm16, sample_rate):
            if cleaned_fallback:
                return TranscriptResult(
                    text=cleaned_fallback,
                    status="final",
                    language=detect_language_profile(cleaned_fallback),
                    backend="apple-stream-fallback",
                )
            return TranscriptResult(
                text="",
                status="incomplete",
                language="en",
                backend="silence-gate",
            )

        warm_ready = self.whisper_client is not None and self.whisper_client.is_available()
        whisper_ready = warm_ready or self.whisper.is_available()
        use_whisper = whisper_ready and (prefer_whisper or language_mode in {"bilingual", "ar-EG"})

        backends: list[ASRTranscriber] = []
        if use_whisper:
            if warm_ready and self.whisper_client is not None:
                backends.append(self.whisper_client)
            if self.whisper.is_available():
                backends.append(self.whisper)
        if self.apple is not None and self.apple.is_available():
            backends.append(self.apple)
        if not use_whisper:
            if warm_ready and self.whisper_client is not None:
                backends.append(self.whisper_client)
            if self.whisper.is_available():
                backends.append(self.whisper)

        last_result: TranscriptResult | None = None
        for backend in backends:
            lf = LongFormTranscriber(
                backend,
                chunk_seconds=self.chunk_seconds,
                overlap_seconds=self.overlap_seconds,
                on_phase=self._on_phase,
            )
            res = lf.transcribe(
                pcm16,
                sample_rate,
                language_mode=language_mode,
                prompt=prompt or BILINGUAL_WHISPER_PROMPT,
                is_cancelled=is_cancelled,
            )
            last_result = res
            if res.status == "final" and res.text:
                return res
            if is_cancelled is not None and is_cancelled():
                return res

        # Graceful fallback to streamed Apple Speech partial if local file decode couldn't run
        if cleaned_fallback:
            return TranscriptResult(
                text=cleaned_fallback,
                status="final",
                language=detect_language_profile(cleaned_fallback),
                backend="apple-stream-fallback",
            )
        if last_result is not None:
            return last_result
        return TranscriptResult(text="", status="failed", error="No local ASR backend available.")
