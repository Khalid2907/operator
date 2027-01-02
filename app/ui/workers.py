"""Qt worker threads and thread-safe signal bridges for Rivo's desktop shell."""

from __future__ import annotations

import json
import tempfile
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QObject, QThread, Signal

from app.security.permissions import PermissionChecker
from app.voice.stt import MacOSSpeechRecognizer, VoiceEvent
from app.voice.wake import WakeWordDaemon


class ApprovalBridge(QObject):
    """Thread-safe bridge from worker-thread PermissionChecker to Qt main thread."""

    approval_requested = Signal(str, str)

    def __init__(self) -> None:
        super().__init__()
        self._event = threading.Event()
        self._decision = False
        self.permissions: PermissionChecker | None = None
        self.last_request: dict[str, Any] = {}

    def request_from_worker(self, tool_name: str, arguments: dict[str, Any]) -> bool:
        self._event.clear()
        self._decision = False
        req: dict[str, Any] = {}
        if self.permissions is not None:
            try:
                req = self.permissions.active_approval_request()
            except Exception:
                req = {}
        self.last_request = req
        args_json = json.dumps(arguments, indent=2, ensure_ascii=False)
        self.approval_requested.emit(tool_name, args_json)
        self._event.wait()
        return self._decision

    def resolve(self, approved: bool) -> None:
        self._decision = approved
        self._event.set()


class AgentWorker(QThread):
    """Runs Orchestrator.run(goal) off the UI thread and streams structured events."""

    event_emitted = Signal(dict)
    finished_answer = Signal(str)
    failed = Signal(str)

    def __init__(self, agent: Any, goal: str, *, voice_origin: bool = False) -> None:
        super().__init__()
        self.agent = agent
        self.goal = goal
        self.voice_origin = voice_origin

    def run(self) -> None:
        try:
            if self.voice_origin:
                try:
                    answer = self.agent.run(self.goal, voice_origin=True)
                except TypeError:
                    answer = self.agent.run(self.goal)
            else:
                answer = self.agent.run(self.goal)
            self.finished_answer.emit(answer)
        except Exception as exc:
            self.failed.emit(str(exc))


class VoiceListenerWorker(QThread):
    """Streams live RMS audio levels, partial transcripts, and ephemeral WAV capture off the UI thread."""

    ready = Signal(str, bool)
    level_updated = Signal(float)
    partial_transcript = Signal(str)
    final_transcript = Signal(str)
    voice_error = Signal(str)

    def __init__(
        self,
        recognizer: MacOSSpeechRecognizer,
        *,
        hands_free: bool = True,
        wake_daemon: WakeWordDaemon | None = None,
    ) -> None:
        super().__init__()
        self.recognizer = recognizer
        self.hands_free = hands_free
        self._wake_daemon = wake_daemon

    def run(self) -> None:
        error_seen = False
        captured_audio_path = ""

        def _on_event(ev: VoiceEvent) -> None:
            nonlocal error_seen, captured_audio_path
            if ev.type == "ready":
                on_device = bool((ev.raw or {}).get("on_device", False))
                locale = str((ev.raw or {}).get("locale", self.recognizer.locale))
                self.ready.emit(locale, on_device)
            elif ev.type == "level":
                self.level_updated.emit(ev.rms)
            elif ev.type == "partial":
                self.partial_transcript.emit(ev.text)
            elif ev.type == "final" and ev.audio_path:
                captured_audio_path = ev.audio_path
            elif ev.type == "error":
                error_seen = True
                self.voice_error.emit(ev.message or "Speech recognition error.")

        try:
            with tempfile.TemporaryDirectory(prefix="rivo_ptt_") as td:
                raw_text = self.recognizer.listen(
                    on_event=_on_event,
                    hands_free=self.hands_free,
                    save_utterance_dir=Path(td),
                )
                text = raw_text if isinstance(raw_text, str) else raw_text[0]
                if not error_seen and self._wake_daemon is not None and captured_audio_path:
                    turn = self._wake_daemon.process_captured_utterance(
                        text,
                        audio_path=captured_audio_path,
                        push_to_talk=True,
                    )
                    if not turn.decision.addressed:
                        self.voice_error.emit(f"Voice rejected: {turn.decision.reason}")
                        return
                    text = turn.command or turn.transcript
            if not error_seen:
                self.final_transcript.emit(text)
        except Exception as exc:
            self.voice_error.emit(str(exc))

    def stop_gracefully(self) -> None:
        self.recognizer.stop()

    def cancel_immediately(self) -> None:
        self.recognizer.cancel()


class SpeakerSignalBridge(QObject):
    speaking_changed = Signal(bool)


class HandoffSignalBridge(QObject):
    state_changed = Signal(str, str)


class WakeSignalBridge(QObject):
    wake_detected = Signal(str, str, str)
    utterance_detected = Signal(str)
    barge_in_received = Signal(str)
    partial_received = Signal(str)
    level_received = Signal(float)
    state_changed = Signal(str)
    fsm_state_changed = Signal(str, str)
    speaker_badge_changed = Signal(str, str)
    wake_error = Signal(str)


class AppQuitFilter(QObject):
    """Distinguish macOS Cmd+Q / AppleEvent Quit from clicking the window red X button."""

    def __init__(self, window: Any) -> None:
        super().__init__(window)
        self._window = window

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Quit:
            self._window._force_quit = True
        return False
