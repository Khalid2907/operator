"""Loopback-only Local Whisper HTTP client & managed whisper-server runner.

Ported from Freefall (`src/freefall/audio/stt.py`, MIT License, Copyright 2026 Freefall contributors)
and adapted to Rivo's built-in `requests` client (zero extra dependencies).

Security guarantees preserved from Freefall:
- Only literal IPv4/IPv6 loopback addresses (`127.0.0.0/8`, `::1`) are permitted; hostnames
  like `localhost` are rejected so `/etc/hosts` cannot redirect mic audio off the Mac.
- Environment HTTP proxies are bypassed (`trust_env = False`) and redirects are refused
  (`allow_redirects = False`) so audio never leaves this machine.
"""

from __future__ import annotations

import io
import ipaddress
import os
import shutil
import subprocess
import threading
import time
import wave
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from app.voice.bilingual import (
    BILINGUAL_WHISPER_PROMPT,
    LanguageMode,
    detect_language_profile,
    normalize_bilingual_transcript,
)
from app.voice.freefall.languages import normalize_language
from app.voice.freefall.sources import resample
from app.voice.freefall.utterance import clean_transcript, heard_speech

LOCAL_RATE = 16000
DEFAULT_WHISPER_SERVER_PORT = 8178


class LocalURLError(ValueError):
    """The local speech-to-text URL is not a literal loopback address."""


def loopback_url(url: str) -> str:
    """Validate that `url` points strictly to this Mac's loopback interface (127.0.0.0/8 or ::1)."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise LocalURLError(f"local speech-to-text URL must be http://127.0.0.1:PORT, got {url!r}")
    if parsed.username or parsed.password:
        raise LocalURLError("local speech-to-text URL must not contain credentials")
    try:
        is_lb = ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        is_lb = False
    if not is_lb:
        raise LocalURLError(f"local speech-to-text must bind to 127.0.0.1 or ::1, got {parsed.hostname!r}")
    return url.strip().rstrip("/")


def safe_url(url: str) -> str:
    """Strip any userinfo/query/fragment from a URL for safe logging."""
    try:
        p = urlparse(url)
        if not p.hostname:
            return "(URL hidden)"
        host = f"[{p.hostname}]" if ":" in p.hostname else p.hostname
        port = f":{p.port}" if p.port else ""
        return f"{p.scheme}://{host}{port}{p.path.rstrip('/')}"
    except Exception:
        return "(URL hidden)"


def pcm_seconds(pcm: bytes, rate: int) -> float:
    return len(pcm) / (2 * rate) if rate > 0 else 0.0


def pcm_to_wav(pcm: bytes, rate: int = LOCAL_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def find_whisper_server_bin() -> Path | None:
    env_bin = os.getenv("RIVO_WHISPER_SERVER_BIN", "").strip()
    if env_bin and Path(env_bin).is_file():
        return Path(env_bin)
    for cand in (
        shutil.which("whisper-server"),
        "/opt/homebrew/bin/whisper-server",
        "/usr/local/bin/whisper-server",
    ):
        if cand and Path(cand).is_file():
            return Path(cand)
    return None


def probe_local(base_url: str, *, timeout_s: float = 0.8) -> tuple[bool, str]:
    """Check whether a loopback Whisper server responds without sending audio."""
    try:
        base = loopback_url(base_url)
    except LocalURLError as exc:
        return False, f"REFUSED: {exc}"

    sess = requests.Session()
    sess.trust_env = False
    try:
        for url in (f"{base}/health", f"{base}/", f"{base}/v1/models"):
            try:
                resp = sess.get(url, timeout=timeout_s, allow_redirects=False)
            except requests.RequestException:
                return False, f"not running ({safe_url(base)})"
            if 300 <= resp.status_code < 400:
                return False, f"REFUSED: {safe_url(url)} redirected"
            if resp.status_code < 500:
                return True, f"ready at {safe_url(base)}"
        return False, f"unhealthy ({safe_url(base)})"
    finally:
        sess.close()


class LocalWhisperClient:
    """Warm loopback HTTP client for whisper.cpp `whisper-server` (audio never leaves 127.0.0.1)."""

    name = "whisper-server"

    def __init__(
        self,
        base_url: str = f"http://127.0.0.1:{DEFAULT_WHISPER_SERVER_PORT}",
        *,
        inference_path: str = "/inference",
        timeout_s: float = 25.0,
    ) -> None:
        self.base_url = loopback_url(base_url)
        self.inference_path = inference_path if inference_path.startswith("/") else f"/{inference_path}"
        self.timeout_s = max(3.0, float(timeout_s))
        self.last_ms: float = 0.0

    def is_available(self) -> bool:
        ok, _ = probe_local(self.base_url, timeout_s=0.35)
        return ok

    def transcribe_pcm(
        self,
        pcm16: bytes,
        sample_rate: int = LOCAL_RATE,
        *,
        language_mode: LanguageMode = "bilingual",
        prompt: str = "",
    ) -> tuple[str, str]:
        if not heard_speech(pcm16, sample_rate):
            return "", "en"

        wav_bytes = pcm_to_wav(resample(pcm16, sample_rate, LOCAL_RATE), LOCAL_RATE)
        lang_code = normalize_language(language_mode) or "auto"
        data: dict[str, str] = {
            "response_format": "json",
            "temperature": "0.0",
            "language": lang_code,
        }
        use_prompt = (prompt or BILINGUAL_WHISPER_PROMPT).strip()
        if use_prompt:
            data["prompt"] = use_prompt

        url = f"{self.base_url}{self.inference_path}"
        t0 = time.perf_counter()
        sess = requests.Session()
        sess.trust_env = False
        try:
            resp = sess.post(
                url,
                data=data,
                files={"file": ("audio.wav", wav_bytes, "audio/wav")},
                timeout=(2.0, self.timeout_s),
                allow_redirects=False,
            )
        finally:
            sess.close()
        self.last_ms = (time.perf_counter() - t0) * 1000.0

        if 300 <= resp.status_code < 400:
            raise RuntimeError(f"Local Whisper server redirected (HTTP {resp.status_code}); refused.")
        if resp.status_code >= 400:
            raise RuntimeError(f"Local Whisper server error (HTTP {resp.status_code}).")

        payload: dict[str, Any] = resp.json()
        raw_text = str(payload.get("text") or "").strip()
        cleaned = normalize_bilingual_transcript(clean_transcript(raw_text))
        detected = str(payload.get("language") or "").strip() or detect_language_profile(cleaned)
        return cleaned, detected


class LocalWhisperServer:
    """Manages an optional local `whisper-server` on 127.0.0.1 for warm ~150 ms Metal GPU ASR."""

    def __init__(
        self,
        model_path: Path | None,
        *,
        port: int = DEFAULT_WHISPER_SERVER_PORT,
        threads: int = 4,
        server_bin: Path | None = None,
    ) -> None:
        self.model_path = model_path
        self.port = int(port)
        self.threads = max(1, min(8, int(threads)))
        self._server_bin = server_bin
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def server_bin(self) -> Path | None:
        return self._server_bin or find_whisper_server_bin()

    def is_supported(self) -> bool:
        return self.server_bin is not None and self.model_path is not None and self.model_path.is_file()

    def is_running(self) -> bool:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return True
        ok, _ = probe_local(self.base_url, timeout_s=0.3)
        return ok

    def start(self, *, wait_s: float = 8.0) -> bool:
        if not self.is_supported():
            return False
        if self.is_running():
            return True
        binary = self.server_bin
        model = self.model_path
        assert binary is not None and model is not None
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return True
            cmd = [
                str(binary),
                "-m", str(model),
                "--host", "127.0.0.1",
                "--port", str(self.port),
                "-t", str(self.threads),
                "-l", "auto",
                "--prompt", BILINGUAL_WHISPER_PROMPT,
                "--carry-initial-prompt",
                "-fa",
                "-sns",
            ]
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            if probe_local(self.base_url, timeout_s=0.35)[0]:
                return True
            with self._lock:
                if self._proc is None or self._proc.poll() is not None:
                    return False
            time.sleep(0.2)
        return probe_local(self.base_url, timeout_s=0.35)[0]

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
