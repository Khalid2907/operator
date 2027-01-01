import json
import os
import subprocess
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.voice.audio_pipeline import read_wav_pcm16

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
SWIFT_SOURCE = _PROJECT_ROOT / "native" / "macos" / "macos_speech.swift"
DEFAULT_BINARY = _PROJECT_ROOT / "data" / "bin" / "rivo-speech"


@dataclass(frozen=True)
class VoiceEvent:
    type: str
    text: str = ""
    rms: float = 0.0
    code: str = ""
    message: str = ""
    audio_path: str = ""
    raw: dict[str, Any] | None = None


def ensure_speech_helper(
    *,
    source: Path = SWIFT_SOURCE,
    binary: Path = DEFAULT_BINARY,
) -> Path:
    """Compile the native macOS Swift speech helper if missing or older than source."""
    if not source.exists():
        raise FileNotFoundError(f"Swift speech helper source missing: {source}")

    binary.parent.mkdir(parents=True, exist_ok=True)
    needs_build = (
        not binary.exists()
        or binary.stat().st_mtime < source.stat().st_mtime
    )
    if needs_build:
        proc = subprocess.run(
            [
                "swiftc",
                "-O",
                str(source),
                "-o",
                str(binary),
                "-framework",
                "AVFoundation",
                "-framework",
                "AudioToolbox",
                "-framework",
                "CoreAudio",
                "-framework",
                "Speech",
                "-framework",
                "Foundation",
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"Failed to compile macOS speech helper: {proc.stderr.strip()}"
            )
    return binary


def parse_ndjson_event(line: str) -> VoiceEvent | None:
    """Parse one NDJSON line emitted by rivo-speech."""
    stripped = line.strip()
    if not stripped:
        return None
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    etype = str(payload.get("type", ""))
    return VoiceEvent(
        type=etype,
        text=str(payload.get("text", "")),
        rms=float(payload.get("rms", 0.0) or 0.0),
        code=str(payload.get("code", "")),
        message=str(payload.get("message", "")),
        audio_path=str(payload.get("audio_path", "")),
        raw=payload,
    )


class MacOSSpeechRecognizer:
    """Streams live mic RMS levels, partial transcripts, and long-form PCM audio via native Swift."""

    def __init__(
        self,
        *,
        locale: str = "en-US",
        silence_seconds: float = 2.0,
        max_seconds: float = 180.0,
        vad_min_db: float = -42.0,
        mic_uid: str = "",
        on_device_only: bool = False,
        binary_path: Path | None = None,
    ) -> None:
        self.locale = locale
        self.silence_seconds = silence_seconds
        self.max_seconds = max_seconds
        self.vad_min_db = vad_min_db
        self.mic_uid = mic_uid
        self.on_device_only = on_device_only
        self._binary_path = binary_path
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None

    def _get_binary(self) -> Path:
        if self._binary_path is not None:
            return self._binary_path
        env_bin = (
            os.getenv("RIVO_SPEECH_BIN", "").strip()
            or os.getenv("OPERATOR_SPEECH_BIN", "").strip()
        )
        if env_bin and Path(env_bin).exists():
            return Path(env_bin)
        return ensure_speech_helper()

    def check_status(self) -> dict[str, Any]:
        """Query macOS microphone, Speech Recognition auth, on-device support & input devices."""
        try:
            binary = self._get_binary()
            proc = subprocess.run(
                [str(binary), "status", "--locale", self.locale],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            for line in proc.stdout.splitlines():
                ev = parse_ndjson_event(line)
                if ev is not None and ev.raw is not None:
                    return ev.raw
            return {
                "type": "status",
                "error": proc.stderr.strip() or "No status output from speech helper.",
            }
        except Exception as exc:
            return {"type": "status", "error": str(exc)}

    def list_input_devices(self) -> list[dict[str, Any]]:
        """Enumerate live macOS CoreAudio input microphones."""
        try:
            binary = self._get_binary()
            proc = subprocess.run(
                [str(binary), "devices"],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            for line in proc.stdout.splitlines():
                ev = parse_ndjson_event(line)
                if ev is not None and ev.type == "devices" and ev.raw is not None:
                    devs = ev.raw.get("devices")
                    if isinstance(devs, list):
                        return [d for d in devs if isinstance(d, dict)]
        except Exception:
            pass
        return []

    def record_clip_pcm(self, *, seconds: float = 4.5) -> bytes:
        """Record one short ephemeral PCM16 mono clip (used only during opt-in voiceprint enrollment)."""
        binary = self._get_binary()
        with tempfile.TemporaryDirectory(prefix="rivo_enroll_") as td:
            out_wav = Path(td) / "clip.wav"
            cmd = [str(binary), "record", str(out_wav), "--seconds", str(seconds)]
            if self.mic_uid.strip():
                cmd.extend(["--mic-uid", self.mic_uid.strip()])
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=max(10.0, seconds + 8.0),
                check=False,
            )
            if proc.returncode != 0 or not out_wav.exists():
                raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or "Failed to capture audio sample.")
            pcm16, _sr = read_wav_pcm16(str(out_wav))
            return pcm16

    def listen(
        self,
        *,
        on_event: Callable[[VoiceEvent], None],
        hands_free: bool = True,
        save_utterance_dir: Path | None = None,
    ) -> str:
        """Start listening and stream events until adaptive silence or stop() is called.

        Returns the finalized transcript string (maintaining backwards compatibility).
        The final `VoiceEvent` passed to `on_event` also carries `audio_path` when `save_utterance_dir` is set.
        """
        binary = self._get_binary()
        silence = self.silence_seconds if hands_free else 0.0
        cmd = [
            str(binary),
            "listen",
            "--locale",
            self.locale,
            "--silence",
            str(silence),
            "--max-seconds",
            str(self.max_seconds),
            "--min-db",
            str(self.vad_min_db),
        ]
        if self.mic_uid.strip():
            cmd.extend(["--mic-uid", self.mic_uid.strip()])
        if save_utterance_dir is not None:
            cmd.extend(["--save-utterance-dir", str(save_utterance_dir)])
        if self.on_device_only:
            cmd.append("--on-device-only")

        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        with self._lock:
            self._proc = proc

        final_text = ""
        last_partial = ""
        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                ev = parse_ndjson_event(raw_line)
                if ev is None:
                    continue
                if ev.type == "partial" and ev.text:
                    last_partial = ev.text
                elif ev.type == "final":
                    final_text = ev.text
                on_event(ev)
            proc.wait(timeout=5)
        finally:
            with self._lock:
                if self._proc is proc:
                    self._proc = None

        return (final_text or last_partial).strip()

    def stop(self) -> None:
        """Gracefully finalize recording (Push-to-Talk release)."""
        with self._lock:
            proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.write("stop\n")
                    proc.stdin.flush()
            except Exception:
                pass

    def cancel(self) -> None:
        """Immediately abort recording without emitting a final transcript."""
        with self._lock:
            proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.write("cancel\n")
                    proc.stdin.flush()
            except Exception:
                pass
            try:
                proc.terminate()
            except Exception:
                pass
