import re
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app.voice.fast_path import normalize_voice_transcript
from app.voice.stt import MacOSSpeechRecognizer, parse_ndjson_event

VoiceListenMode = Literal["open", "wake"]

_NOISE_FILLERS: frozenset[str] = frozenset(
    {
        "uh", "um", "umm", "hm", "hmm", "mm", "mmm", "ah", "ahh", "oh", "eh", "huh",
        "آه", "ام", "مم", "هم",
    }
)


def is_trivial_noise(text: str) -> bool:
    """Reject tiny ambient mic blips or single filler noises in always-on open-mic mode."""
    cleaned = re.sub(r"[^\w\u0600-\u06ff\s]", "", (text or "").strip().lower())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned or len(cleaned) < 2:
        return True
    if cleaned in _NOISE_FILLERS:
        return True
    return False

DEFAULT_WAKE_PHRASES_CSV = (
    "hey rivo,ok rivo,okay rivo,yo rivo,hi rivo,rivo,"
    "hey revo,ok revo,revo,hey reevo,reevo,rivoo,hey ribo,hey vivo,hey river,ok river,"
    "يا ريفو,هاي ريفو,ريفو"
)

# Prefixed wake patterns (also accept common Apple STT mishearings like "hey river" / "hey vivo")
_PREFIXED_WAKE_RE = re.compile(
    r"^\s*(?:(?:uh|um|so|well|please)\s+)?"
    r"((?:hey|ok|okay|yo|hi|hello)\s+(?:rivo|revo|reevo|rivoo|ribo|river|vivo)"
    r"|(?:يا|هاي|أهلا\s+يا|اهلا\s+يا|ازيك\s+يا)\s+ريفو)"
    r"(?:[\s,.:;!?؟-]+(.*))?$",
    re.IGNORECASE,
)

# Bare name wake patterns (only exact/very-close Rivo forms — NEVER plain "river" or "vivo")
_BARE_WAKE_RE = re.compile(
    r"^\s*(?:(?:uh|um|so|well)\s+)?"
    r"(rivo|revo|reevo|rivoo|ريفو)"
    r"(?:[\s,.:;!?؟-]+(.*))?$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class WakeMatch:
    matched_phrase: str
    command: str
    transcript: str


def extract_wake_command(
    text: str,
    *,
    require_prefix: bool = False,
) -> WakeMatch | None:
    """Detect a spoken Rivo wake phrase and split any trailing one-shot command.

    Examples:
    - "Hey Rivo" -> WakeMatch("hey rivo", "", "Hey Rivo")
    - "Hey Rivo, open Calculator" -> WakeMatch("hey rivo", "open Calculator", ...)
    - "Rivo what time is it?" -> WakeMatch("rivo", "what time is it?", ...)
    - "يا ريفو افتح سفاري" -> WakeMatch("يا ريفو", "افتح سفاري", ...)
    - "The river is wide" -> None
    """
    raw = (text or "").strip()
    if not raw:
        return None

    m = _PREFIXED_WAKE_RE.match(raw)
    if m is None and not require_prefix:
        m = _BARE_WAKE_RE.match(raw)
    if m is None:
        return None

    phrase = re.sub(r"\s+", " ", m.group(1).strip().lower())
    trailing = (m.group(2) or "").strip()
    trailing = trailing.lstrip(",.:;!?؟- ").strip()
    command = normalize_voice_transcript(trailing) if trailing else ""
    return WakeMatch(
        matched_phrase=phrase,
        command=command,
        transcript=raw,
    )


class WakeWordDaemon:
    """Always-on local Apple Speech wake-word listener ('Hey Rivo' / 'Rivo' / 'يا ريفو').

    Runs `rivo-speech wake` in a lightweight energy-gated background subprocess:
    - Zero cloud APIs, zero extra model downloads.
    - Clean `pause()` / `resume()` releases the mic while active dictation or TTS runs.
    - Integrates with `VoiceSpeaker.is_own_echo()` so speaker output never self-triggers.
    """

    def __init__(
        self,
        recognizer: MacOSSpeechRecognizer,
        *,
        on_wake: Callable[[WakeMatch], None],
        on_utterance: Callable[[str], None] | None = None,
        on_partial: Callable[[str], None] | None = None,
        on_level: Callable[[float], None] | None = None,
        on_state: Callable[[str], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        echo_checker: Callable[[str], bool] | None = None,
        require_prefix: bool = False,
        initial_mode: VoiceListenMode = "open",
        phrases_csv: str = DEFAULT_WAKE_PHRASES_CSV,
    ) -> None:
        self.recognizer = recognizer
        self._on_wake = on_wake
        self._on_utterance = on_utterance
        self._on_partial = on_partial
        self._on_level = on_level
        self._on_state = on_state
        self._on_error = on_error
        self._echo_checker = echo_checker
        self.require_prefix = require_prefix
        self.phrases_csv = phrases_csv

        self._lock = threading.Lock()
        self._running = False
        self._paused = False
        self._mode: VoiceListenMode = initial_mode
        self._paused_ack = threading.Event()
        self._proc: subprocess.Popen[str] | None = None
        self._thread: threading.Thread | None = None

    @property
    def mode(self) -> VoiceListenMode:
        with self._lock:
            return self._mode

    def set_mode(self, mode: VoiceListenMode) -> None:
        """Hot-switch between always-on open mic ('open') and 'Hey Rivo' wake-only ('wake') with zero restart."""
        with self._lock:
            if self._mode == mode:
                return
            self._mode = mode
            proc = self._proc
            running = self._running
            paused = self._paused
        if running and proc is not None:
            self._send_cmd(proc, f"mode {mode}")
            if not paused:
                self._notify_state("live" if mode == "open" else "listening")

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    def _notify_state(self, state: str) -> None:
        if self._on_state is not None:
            try:
                self._on_state(state)
            except Exception:
                pass

    def _notify_error(self, message: str) -> None:
        if self._on_error is not None:
            try:
                self._on_error(message)
            except Exception:
                pass

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            self._paused = False
            self._thread = threading.Thread(
                target=self._run_loop,
                name="rivo-wake-daemon",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._paused = False
            proc = self._proc
            self._proc = None
        self._terminate_proc(proc)
        self._notify_state("stopped")

    def restart(self) -> None:
        was_running = self.is_running
        self.stop()
        if was_running:
            time.sleep(0.15)
            self.start()

    def pause(self, *, wait_s: float = 0.35) -> None:
        """Temporarily release the microphone while Talk or TTS is active (waits for ack)."""
        with self._lock:
            if not self._running or self._paused:
                return
            self._paused = True
            self._paused_ack.clear()
            proc = self._proc
        self._send_cmd(proc, "pause")
        if proc is not None and wait_s > 0:
            self._paused_ack.wait(timeout=wait_s)
        self._notify_state("paused")

    def resume(self) -> None:
        """Re-arm continuous voice listening after Talk or TTS completes."""
        with self._lock:
            if not self._running or not self._paused:
                return
            self._paused = False
            proc = self._proc
            cur_mode = self._mode
        self._send_cmd(proc, "resume")
        self._notify_state("live" if cur_mode == "open" else "listening")

    @staticmethod
    def _send_cmd(proc: subprocess.Popen[str] | None, cmd: str) -> None:
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return
        try:
            proc.stdin.write(f"{cmd}\n")
            proc.stdin.flush()
        except Exception:
            pass

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen[str] | None) -> None:
        if proc is None or proc.poll() is not None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.write("stop\n")
                proc.stdin.flush()
        except Exception:
            pass
        try:
            proc.wait(timeout=0.8)
        except Exception:
            try:
                proc.terminate()
                proc.wait(timeout=0.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _resolve_binary(self) -> Path:
        return self.recognizer._get_binary()

    def _run_loop(self) -> None:
        fatal_codes = {"mic_denied", "speech_denied", "recognizer_unavailable", "not_on_device"}
        consecutive_failures = 0

        while self.is_running:
            try:
                binary = self._resolve_binary()
            except Exception as exc:
                self._notify_error(f"Wake listener unavailable: {exc}")
                break

            cur_mode = self.mode
            cmd = [
                str(binary),
                "live" if cur_mode == "open" else "wake",
                "--locale",
                self.recognizer.locale,
                "--phrases",
                self.phrases_csv,
            ]
            if self.recognizer.on_device_only:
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
                if not self._running:
                    self._terminate_proc(proc)
                    break
                self._proc = proc
                should_start_paused = self._paused

            if should_start_paused:
                self._send_cmd(proc, "pause")

            fatal_error = False
            try:
                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    if not self.is_running:
                        break
                    ev = parse_ndjson_event(raw_line)
                    if ev is None:
                        continue
                    if ev.type == "wake_ready":
                        consecutive_failures = 0
                        m_now = self.mode
                        self._notify_state("paused" if self.is_paused else ("live" if m_now == "open" else "listening"))
                    elif ev.type == "wake_paused":
                        self._paused_ack.set()
                    elif ev.type == "level":
                        if not self.is_paused and self._on_level is not None:
                            self._on_level(ev.rms)
                    elif ev.type == "partial":
                        if not self.is_paused and ev.text and self._on_partial is not None:
                            self._on_partial(ev.text)
                    elif ev.type == "utterance":
                        if self.is_paused:
                            continue
                        if is_trivial_noise(ev.text):
                            continue
                        if self._echo_checker is not None and self._echo_checker(ev.text):
                            continue
                        # Strip optional leading "Hey Rivo" gracefully in open-mic mode too!
                        wake_strip = extract_wake_command(ev.text, require_prefix=False)
                        final_cmd = wake_strip.command if (wake_strip is not None and wake_strip.command) else ev.text
                        if wake_strip is not None and not wake_strip.command:
                            # User just said "Hey Rivo" while open mic was already active -> acknowledge cleanly
                            self._on_wake(wake_strip)
                        elif self._on_utterance is not None and not is_trivial_noise(final_cmd):
                            self._on_utterance(final_cmd)
                    elif ev.type == "wake":
                        if self.is_paused:
                            continue
                        if self._echo_checker is not None and self._echo_checker(ev.text):
                            continue
                        match = extract_wake_command(
                            ev.text,
                            require_prefix=self.require_prefix,
                        )
                        if match is not None:
                            self._on_wake(match)
                    elif ev.type == "error":
                        self._notify_error(ev.message or "Background wake-word error.")
                        if ev.code in fatal_codes:
                            fatal_error = True
                            break
                proc.wait(timeout=2)
            except Exception as exc:
                if self.is_running:
                    self._notify_error(f"Wake listener error: {exc}")
            finally:
                with self._lock:
                    if self._proc is proc:
                        self._proc = None
                self._terminate_proc(proc)

            if fatal_error or not self.is_running:
                break

            consecutive_failures += 1
            if consecutive_failures >= 5:
                self._notify_error(
                    "Background wake listener stopped after repeated audio restarts. "
                    "Check Microphone & Speech Recognition permissions in macOS Settings."
                )
                break
            time.sleep(min(4.0, 1.0 * consecutive_failures))

        with self._lock:
            self._running = False
        self._notify_state("stopped")
