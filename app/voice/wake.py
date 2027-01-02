"""Always-on wake-word, bilingual long-form ASR, speaker diarization/verification & addressing daemon.

Architecture:
- Tier 1 (`rivo-speech` Swift subprocess): adaptive dBFS VAD + pre-roll/post-roll + CoreAudio mic
  binding + live streaming partials + rolling 48 s session rotation + ephemeral 16 kHz WAV capture.
- Tier 2 (Python, strictly on-demand when an utterance ends):
  1. Optional `HybridASREngine` refinement (whisper.cpp Metal GPU for English + Egyptian Arabic
     code-switching & long-form overlap stitching, or Apple Speech fallback).
  2. `SpeakerDiarizer` ("who spoke when" — detects multi-speaker turns / speaker switches).
  3. Optional opt-in `SpeakerVerifier` (only when explicitly enabled & enrolled by user).
  4. `CommandAddressingEngine` + `VoiceConversationSession` (wake word, decaying follow-up window,
     ambient/TV/other-speaker rejection — fails CLOSED on ambiguous room speech).
  5. Immediately unlinks ephemeral WAV files (zero audio recordings retained on disk).
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app.voice.addressing import (
    AddressingDecision,
    CommandAddressingEngine,
    VoiceConversationSession,
    VoiceInteractionMode,
    WakeSensitivity,
)
from app.voice.asr import AppleSpeechFileBackend, HybridASREngine
from app.voice.audio_pipeline import read_wav_pcm16
from app.voice.bilingual import LanguageMode, normalize_bilingual_transcript
from app.voice.commands import classify_interruption, parse_voice_approval_intent
from app.voice.freefall.early import EarlyTranscriber
from app.voice.freefall.utterance import clean_transcript, heard_speech
from app.voice.speaker import (
    DiarizationResult,
    SpeakerDiarizer,
    SpeakerVerifier,
    VerificationResult,
)
from app.voice.state_machine import VoiceStateMachine
from app.voice.stt import MacOSSpeechRecognizer, parse_ndjson_event

VoiceListenMode = Literal["open", "wake", "barge_in"]

_NOISE_FILLERS: frozenset[str] = frozenset(
    {
        "uh", "um", "umm", "hm", "hmm", "mm", "mmm", "ah", "ahh", "oh", "eh", "huh",
        "آه", "ام", "مم", "هم",
    }
)


def is_trivial_noise(text: str) -> bool:
    """Reject tiny ambient mic blips or single filler noises."""
    cleaned = re.sub(r"[^A-Za-z0-9\u0621-\u064a\u0660-\u0669\s]", "", (text or "").strip().lower())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned or len(cleaned) < 2:
        return True
    return cleaned in _NOISE_FILLERS


DEFAULT_WAKE_PHRASES_CSV = (
    "hey rivo,ok rivo,okay rivo,yo rivo,hi rivo,rivo,"
    "hey revo,ok revo,revo,hey reevo,reevo,rivoo,hey ribo,hey vivo,hey river,ok river,"
    "يا ريفو,هاي ريفو,ريفو"
)

# Includes both Latin and Arabic punctuation (، U+060C, ؟ U+061F, ؛ U+061B)
_PUNCT_SEP = r"[\s,،.:;؛!?؟—\-]+"

# Prefixed wake patterns (also accept common Apple STT mishearings like "hey river" / "hey vivo")
_PREFIXED_WAKE_RE = re.compile(
    r"^\s*(?:(?:uh|um|so|well|please|ممكن|لو\s+سمحت)\s+)?"
    r"((?:hey|ok|okay|yo|hi|hello)\s+(?:rivo|revo|reevo|rivoo|ribo|river|vivo)"
    r"|(?:يا|هاي|أهلا\s+يا|اهلا\s+يا|ازيك\s+يا)\s+(?:ريفو|ريڤو))"
    rf"(?:{_PUNCT_SEP}(.*))?$",
    re.IGNORECASE,
)

# Bare name wake patterns (only exact/very-close Rivo forms — NEVER plain "river" or "vivo")
_BARE_WAKE_RE = re.compile(
    r"^\s*(?:(?:uh|um|so|well)\s+)?"
    r"(rivo|revo|reevo|rivoo|ريفو|ريڤو)"
    rf"(?:{_PUNCT_SEP}(.*))?$",
    re.IGNORECASE,
)

# Mid-sentence wake pattern (only used when wake_sensitivity == "sensitive")
_SENSITIVE_WAKE_RE = re.compile(
    r"(?:^|[\s,،.!?])((?:(?:hey|ok|okay|yo|hi)\s+)?(?:rivo|revo|reevo|rivoo)|(?:يا\s+)?(?:ريفو|ريڤو))"
    rf"(?:{_PUNCT_SEP}(.*))?$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class WakeMatch:
    matched_phrase: str
    command: str
    transcript: str


@dataclass(frozen=True)
class ProcessedVoiceTurn:
    transcript: str
    command: str
    decision: AddressingDecision
    diarization: DiarizationResult | None = None
    verification: VerificationResult | None = None
    wake_match: WakeMatch | None = None
    asr_backend: str = "apple-stream"


def extract_wake_command(
    text: str,
    *,
    require_prefix: bool = False,
    sensitivity: WakeSensitivity = "balanced",
    custom_wake_word: str = "",
) -> WakeMatch | None:
    """Detect a spoken Rivo wake phrase (English & Egyptian Arabic) and split any trailing command.

    Handles both Latin and Arabic punctuation (`Rivo، افتح الDownloads folder...`).
    """
    raw = (text or "").strip()
    if not raw:
        return None

    # Optional user-customized wake word (beyond default "Rivo")
    custom = (custom_wake_word or "").strip()
    if custom and custom.lower() != "rivo":
        esc = re.escape(custom)
        cm = re.match(
            rf"^\s*(?:(?:hey|ok|okay|يا)\s+)?({esc})(?:{_PUNCT_SEP}(.*))?$",
            raw,
            re.IGNORECASE,
        )
        if cm:
            phrase = cm.group(1).strip().lower()
            trailing = (cm.group(2) or "").strip().lstrip(",،.:;؛!?؟-— ").strip()
            cmd = normalize_bilingual_transcript(trailing) if trailing else ""
            return WakeMatch(matched_phrase=phrase, command=cmd, transcript=raw)

    strict = require_prefix or sensitivity == "strict"
    m = _PREFIXED_WAKE_RE.match(raw)
    if m is None and not strict:
        m = _BARE_WAKE_RE.match(raw)
    if m is None and sensitivity == "sensitive":
        m = _SENSITIVE_WAKE_RE.search(raw)
    if m is None:
        return None

    phrase = re.sub(r"\s+", " ", m.group(1).strip().lower())
    trailing = (m.group(2) or "").strip().lstrip(",،.:;؛!?؟-— ").strip()
    command = normalize_bilingual_transcript(trailing) if trailing else ""
    return WakeMatch(
        matched_phrase=phrase,
        command=command,
        transcript=raw,
    )


class WakeWordDaemon:
    """Always-on local voice daemon combining native Swift adaptive capture + Python voice intelligence."""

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
        on_barge_in: Callable[[str], None] | None = None,
        on_turn_processed: Callable[[ProcessedVoiceTurn], None] | None = None,
        echo_checker: Callable[[str], bool] | None = None,
        require_prefix: bool = False,
        wake_sensitivity: WakeSensitivity = "balanced",
        custom_wake_word: str = "Rivo",
        interaction_mode: VoiceInteractionMode = "wake_session",
        language_mode: LanguageMode = "bilingual",
        initial_mode: VoiceListenMode = "wake",
        phrases_csv: str = DEFAULT_WAKE_PHRASES_CSV,
        session: VoiceConversationSession | None = None,
        diarizer: SpeakerDiarizer | None = None,
        verifier: SpeakerVerifier | None = None,
        asr_engine: HybridASREngine | None = None,
        state_machine: VoiceStateMachine | None = None,
        trigger_only_silence_s: float = 4.5,
        chunk_seconds: float = 25.0,
        barge_in_enabled: bool = True,
    ) -> None:
        self.recognizer = recognizer
        self._on_wake = on_wake
        self._on_utterance = on_utterance
        self._on_partial = on_partial
        self._on_level = on_level
        self._on_state = on_state
        self._on_error = on_error
        self._on_barge_in = on_barge_in
        self._on_turn_processed = on_turn_processed
        self._echo_checker = echo_checker
        self.require_prefix = require_prefix
        self.wake_sensitivity: WakeSensitivity = wake_sensitivity
        self.custom_wake_word = custom_wake_word
        self.interaction_mode: VoiceInteractionMode = interaction_mode
        self.language_mode: LanguageMode = language_mode
        self.phrases_csv = phrases_csv
        self.trigger_only_silence_s = trigger_only_silence_s
        self.barge_in_enabled = barge_in_enabled

        self.session = session or VoiceConversationSession()
        self.addressing = CommandAddressingEngine(
            self.session,
            mode=interaction_mode,
            wake_sensitivity=wake_sensitivity,
        )
        self.diarizer = diarizer or SpeakerDiarizer()
        self.verifier = verifier
        self.asr_engine = asr_engine or HybridASREngine(
            apple=AppleSpeechFileBackend(self.recognizer._get_binary),
            chunk_seconds=chunk_seconds,
        )
        self.state_machine = state_machine or VoiceStateMachine()

        self._lock = threading.Lock()
        self._running = False
        self._paused = False
        self._mode: VoiceListenMode = initial_mode
        self._pre_barge_mode: VoiceListenMode = initial_mode
        self._pre_approval_mode: VoiceListenMode | None = None
        self._approval_pending: bool = False
        self._paused_ack = threading.Event()
        self._proc: subprocess.Popen[str] | None = None
        self._thread: threading.Thread | None = None
        self._temp_dir_obj: tempfile.TemporaryDirectory[str] | None = None

    @property
    def mode(self) -> VoiceListenMode:
        with self._lock:
            return self._mode

    def configure_intelligence(
        self,
        *,
        interaction_mode: VoiceInteractionMode | None = None,
        language_mode: LanguageMode | None = None,
        wake_sensitivity: WakeSensitivity | None = None,
        custom_wake_word: str | None = None,
        session_ttl_s: float | None = None,
        chunk_seconds: float | None = None,
        barge_in_enabled: bool | None = None,
    ) -> None:
        if interaction_mode is not None:
            self.interaction_mode = interaction_mode
            self.addressing.mode = interaction_mode
        if language_mode is not None:
            self.language_mode = language_mode
        if wake_sensitivity is not None:
            self.wake_sensitivity = wake_sensitivity
            self.addressing.wake_sensitivity = wake_sensitivity
        if custom_wake_word is not None:
            self.custom_wake_word = custom_wake_word.strip() or "Rivo"
            if self.custom_wake_word.lower() != "rivo":
                low = self.custom_wake_word.lower()
                if low not in self.phrases_csv.lower():
                    self.phrases_csv = f"{low},hey {low},{self.phrases_csv}"
        if session_ttl_s is not None:
            self.session.ttl_seconds = max(5.0, min(120.0, float(session_ttl_s)))
        if chunk_seconds is not None:
            self.asr_engine.chunk_seconds = max(10.0, min(45.0, float(chunk_seconds)))
        if barge_in_enabled is not None:
            self.barge_in_enabled = barge_in_enabled

    def set_mode(self, mode: VoiceListenMode) -> None:
        """Hot-switch between open, wake, and barge_in modes without restarting audio engine."""
        with self._lock:
            if self._mode == mode:
                return
            if mode != "barge_in":
                self._pre_barge_mode = mode
            self._mode = mode
            proc = self._proc
            running = self._running
            paused = self._paused
        if running and proc is not None:
            self._send_cmd(proc, f"mode {mode}")
            if not paused:
                self._notify_state("live" if mode == "open" else ("barge_in" if mode == "barge_in" else "listening"))

    def enter_barge_in_mode(self) -> None:
        """Keep lightweight barge-in listening armed during TTS playback instead of going deaf."""
        if not self.barge_in_enabled:
            self.pause()
            return
        with self._lock:
            if self._mode != "barge_in":
                self._pre_barge_mode = self._mode
        self.set_mode("barge_in")

    def set_approval_listening(self, active: bool) -> None:
        """Arm hands-free open listening during an on-screen approval prompt without requiring wake word."""
        restore: VoiceListenMode | None = None
        with self._lock:
            if active:
                if not self._approval_pending:
                    self._pre_approval_mode = self._mode if self._mode != "barge_in" else self._pre_barge_mode
                self._approval_pending = True
            else:
                self._approval_pending = False
                restore = self._pre_approval_mode
                self._pre_approval_mode = None
        if active:
            self.session.activate(user_command="approval prompt")
            self.set_mode("open")
            self.resume()
        elif restore is not None:
            self.set_mode(restore)

    def exit_barge_in_mode(self) -> None:
        if not self.barge_in_enabled:
            self.resume()
            return
        with self._lock:
            target: VoiceListenMode = "open" if (self.session.is_active() or self.interaction_mode == "always_on_addressed") else self._pre_barge_mode
            if target == "barge_in":
                target = "open" if self.interaction_mode == "always_on_addressed" else "wake"
        self.set_mode(target)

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
            if self._temp_dir_obj is None:
                self._temp_dir_obj = tempfile.TemporaryDirectory(prefix="rivo_utt_")
            self._thread = threading.Thread(
                target=self._run_loop,
                name="rivo-wake-daemon",
                daemon=True,
            )
            self._thread.start()

        # Warm local loopback whisper-server (127.0.0.1) asynchronously in live desktop mode
        if (
            os.getenv("QT_QPA_PLATFORM") != "offscreen"
            and os.getenv("RIVO_WARM_WHISPER_SERVER", "1") != "0"
            and self.asr_engine.whisper_server is not None
            and self.asr_engine.whisper_server.is_supported()
        ):
            threading.Thread(
                target=self.asr_engine.ensure_warm_server,
                kwargs={"wait_s": 12.0},
                name="rivo-whisper-warmup",
                daemon=True,
            ).start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._paused = False
            proc = self._proc
            self._proc = None
            td = self._temp_dir_obj
            self._temp_dir_obj = None
        self._terminate_proc(proc)
        self.asr_engine.stop_warm_server()
        if td is not None:
            try:
                td.cleanup()
            except Exception:
                pass
        self._notify_state("stopped")

    def create_early_transcriber(self, *, pause_ms: int = 300) -> EarlyTranscriber:
        """Create a Freefall speculative EarlyTranscriber backed by Rivo's local HybridASREngine."""

        def _sync_transcribe(pcm: bytes, rate: int) -> str:
            res = self.asr_engine.transcribe(pcm, rate, language_mode=self.language_mode)
            return res.text if res.status == "final" else ""

        return EarlyTranscriber(
            transcribe_sync=_sync_transcribe,
            rate=16000,
            pause_ms=pause_ms,
        )

    def restart(self) -> None:
        was_running = self.is_running
        self.stop()
        if was_running:
            time.sleep(0.15)
            self.start()

    def pause(self, *, wait_s: float = 0.35) -> None:
        """Temporarily release the microphone while explicit Talk/enrollment runs."""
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

    def process_captured_utterance(
        self,
        stream_text: str,
        *,
        audio_path: str = "",
        from_wake_event: bool = False,
        push_to_talk: bool = False,
    ) -> ProcessedVoiceTurn:
        """Run Tier-2 bilingual ASR refinement, diarization, optional verification & addressing.

        Always unlinks ephemeral `audio_path` after processing so zero raw audio is retained.
        """
        pcm16 = b""
        asr_backend = "apple-stream"
        final_text = normalize_bilingual_transcript(clean_transcript(stream_text))

        if audio_path:
            p = Path(audio_path)
            try:
                if p.is_file():
                    pcm16, sr = read_wav_pcm16(str(p))
                    # Pre-ASR silence gate (Freefall): skip Whisper on near-silent clips
                    has_voice = heard_speech(pcm16, sr)
                    whisper_ready = self.asr_engine.whisper.is_available() or self.asr_engine.whisper_server_running
                    need_whisper = (
                        whisper_ready
                        and has_voice
                        and (
                            self.language_mode in {"bilingual", "ar-EG"}
                            or len(pcm16) >= sr * 2 * 10
                            or not final_text
                        )
                    )
                    if need_whisper and len(pcm16) >= sr * 2 * 0.4:
                        res = self.asr_engine.transcribe(
                            pcm16,
                            sr,
                            language_mode=self.language_mode,
                            fallback_text=final_text,
                        )
                        if res.status == "final" and res.text:
                            final_text = res.text
                            asr_backend = res.backend
            except Exception:
                pass
            finally:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass

        diar: DiarizationResult | None = None
        verif: VerificationResult | None = None
        if pcm16:
            try:
                diar = self.diarizer.diarize(pcm16, persist_session=True)
            except Exception:
                diar = None
            if self.verifier is not None:
                try:
                    verif = self.verifier.verify(pcm16)
                except Exception:
                    verif = None

        wake_match = extract_wake_command(
            final_text,
            require_prefix=self.require_prefix,
            sensitivity=self.wake_sensitivity,
            custom_wake_word=self.custom_wake_word,
        )
        wake_matched = wake_match is not None or from_wake_event
        wake_cmd = wake_match.command if wake_match is not None else final_text

        other_speaker = bool(diar and diar.multi_speaker_detected and not wake_matched)
        emb = diar.dominant_embedding if (diar and diar.dominant_embedding) else None

        decision = self.addressing.evaluate(
            final_text,
            wake_matched=wake_matched,
            wake_command=wake_cmd,
            push_to_talk=push_to_talk,
            approval_pending=self._approval_pending,
            other_speaker_detected=other_speaker,
            speaker_embedding=emb,
            verification=verif,
        )

        # In wake_session mode, temporarily keep listening open while session is active so follow-ups work seamlessly
        if decision.addressed and self.interaction_mode == "wake_session" and self.mode == "wake":
            self.set_mode("open")

        turn = ProcessedVoiceTurn(
            transcript=final_text,
            command=decision.cleaned_command,
            decision=decision,
            diarization=diar,
            verification=verif,
            wake_match=wake_match,
            asr_backend=asr_backend,
        )
        if self._on_turn_processed is not None:
            try:
                self._on_turn_processed(turn)
            except Exception:
                pass
        return turn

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
            save_dir = self._temp_dir_obj.name if self._temp_dir_obj is not None else ""
            cmd = [
                str(binary),
                "live" if cur_mode == "open" else "wake",
                "--locale",
                self.recognizer.locale,
                "--phrases",
                self.phrases_csv,
                "--silence",
                str(self.recognizer.silence_seconds),
                "--trigger-silence",
                str(self.trigger_only_silence_s),
                "--max-seconds",
                str(self.recognizer.max_seconds),
                "--min-db",
                str(self.recognizer.vad_min_db),
            ]
            if self.recognizer.mic_uid.strip():
                cmd.extend(["--mic-uid", self.recognizer.mic_uid.strip()])
            if save_dir:
                cmd.extend(["--save-utterance-dir", save_dir])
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
                    elif ev.type == "mic_stalled":
                        self.state_machine.transition("error", ev.message or "Microphone audio stalled")
                        self._notify_state("mic_stalled")
                        if ev.message:
                            self._notify_error(ev.message)
                    elif ev.type == "mic_recovered":
                        consecutive_failures = 0
                        m_now = self.mode
                        self.state_machine.transition("listening", "Microphone audio recovered")
                        self._notify_state("paused" if self.is_paused else ("live" if m_now == "open" else "listening"))
                    elif ev.type == "speech_start":
                        if not self.is_paused:
                            self.state_machine.transition("speech_detected", "VAD speech onset")
                    elif ev.type == "wake_detected":
                        if not self.is_paused:
                            self.state_machine.transition("wake_word_detected", ev.text or "Wake word heard")
                    elif ev.type == "level":
                        if not self.is_paused and self._on_level is not None:
                            self._on_level(ev.rms)
                    elif ev.type == "partial":
                        if not self.is_paused and ev.text and self._on_partial is not None:
                            self.state_machine.transition("transcribing", ev.text[:80])
                            self._on_partial(ev.text)
                    elif ev.type == "barge_in":
                        if self.is_paused or is_trivial_noise(ev.text):
                            continue
                        if self._echo_checker is not None and self._echo_checker(ev.text):
                            continue
                        intr = classify_interruption(ev.text)
                        approval_hit = parse_voice_approval_intent(ev.text) != "unknown"
                        wake_hit = extract_wake_command(
                            ev.text,
                            require_prefix=False,
                            sensitivity=self.wake_sensitivity,
                            custom_wake_word=self.custom_wake_word,
                        )
                        if (
                            intr.kind != "none"
                            or wake_hit is not None
                            or approval_hit
                        ) and self._on_barge_in is not None:
                            self._on_barge_in(ev.text)
                    elif ev.type in {"utterance", "wake"}:
                        if self.is_paused:
                            if ev.audio_path:
                                Path(ev.audio_path).unlink(missing_ok=True)
                            continue
                        if is_trivial_noise(ev.text) and not ev.audio_path:
                            continue
                        if ev.text and self._echo_checker is not None and self._echo_checker(ev.text):
                            if ev.audio_path:
                                Path(ev.audio_path).unlink(missing_ok=True)
                            continue

                        self.state_machine.transition("finalizing", "Finalizing transcript & addressing")
                        turn = self.process_captured_utterance(
                            ev.text,
                            audio_path=ev.audio_path,
                            from_wake_event=(ev.type == "wake"),
                        )

                        # Expire back to wake-only mode once active session times out in wake_session mode
                        if (
                            not turn.decision.addressed
                            and self.interaction_mode == "wake_session"
                            and not self.session.is_active()
                            and self.mode == "open"
                        ):
                            self.set_mode("wake")

                        if not turn.decision.addressed:
                            self.state_machine.transition("listening", f"Ignored: {turn.decision.reason}")
                            continue

                        if turn.wake_match is not None and not turn.command or ev.type == "wake" and turn.wake_match is not None:
                            self._on_wake(turn.wake_match)
                        elif self._on_utterance is not None and turn.command and not is_trivial_noise(turn.command):
                            self._on_utterance(turn.command)
                    elif ev.type == "error":
                        self.state_machine.transition("error", ev.message or "Voice error")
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
                    "Background voice listener stopped after repeated audio restarts. "
                    "Check Microphone & Speech Recognition permissions in macOS Settings."
                )
                break
            time.sleep(min(4.0, 1.0 * consecutive_failures))

        with self._lock:
            self._running = False
        self._notify_state("stopped")
