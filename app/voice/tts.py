import queue
import re
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from app.voice.bilingual import detect_language_profile

_ECHO_WORD_RE = re.compile(r"[\w\u0600-\u06ff]+", re.UNICODE)

_CODE_BLOCK_RE = re.compile(r"```[\s\S]*?```")
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_HEADER_RE = re.compile(r"(?m)^#{1,6}\s+")
_BULLET_RE = re.compile(r"(?m)^\s*[-*•]\s+")
_TABLE_SEP_RE = re.compile(r"(?m)^\s*\|?[\s:-]+\|[\s|:-]*$")
_SENTENCE_BREAK_RE = re.compile(r"(?<=[.!?؟…])\s+")
_SAFE_VOICE_RE = re.compile(r"^[A-Za-z0-9 ()_.-]{1,60}$")

MIN_SPEECH_CHUNK_CHARS = 24
MAX_SPOKEN_CHARS = 1200

SaySpawner = Callable[[list[str]], subprocess.Popen[bytes]]


def strip_markdown_for_speech(text: str) -> str:
    """Convert Markdown replies (including tables & code blocks) into natural spoken text."""
    cleaned = text.replace("\r\n", "\n")
    cleaned = _CODE_BLOCK_RE.sub(" I included a code snippet on screen. ", cleaned)

    # Condense Markdown tables so TTS does not read vertical bars or raw cells
    lines = cleaned.split("\n")
    non_table_lines: list[str] = []
    in_table = False
    table_rows = 0
    for line in lines:
        stripped = line.strip()
        if "|" in stripped and stripped.count("|") >= 2:
            if not _TABLE_SEP_RE.match(stripped):
                table_rows += 1
            in_table = True
            continue
        if in_table:
            if table_rows > 1:
                non_table_lines.append(
                    f"I displayed a table with {table_rows - 1} rows on screen."
                )
            in_table = False
            table_rows = 0
        non_table_lines.append(line)
    if in_table and table_rows > 1:
        non_table_lines.append(
            f"I displayed a table with {table_rows - 1} rows on screen."
        )

    cleaned = "\n".join(non_table_lines)
    cleaned = _LINK_RE.sub(r"\1", cleaned)
    cleaned = _INLINE_CODE_RE.sub(r"\1", cleaned)
    cleaned = _HEADER_RE.sub("", cleaned)
    cleaned = _BULLET_RE.sub("", cleaned)
    cleaned = cleaned.replace("**", "").replace("__", "").replace("*", "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    if len(cleaned) > MAX_SPOKEN_CHARS:
        cleaned = cleaned[:MAX_SPOKEN_CHARS].rsplit(" ", 1)[0] + "."
    return cleaned


def split_sentences(text: str) -> list[str]:
    """Split text into sentence chunks, merging tiny fragments for smoother playback."""
    cleaned = strip_markdown_for_speech(text)
    if not cleaned:
        return []

    raw_parts = [p.strip() for p in _SENTENCE_BREAK_RE.split(cleaned) if p.strip()]
    merged: list[str] = []
    buf = ""
    for part in raw_parts:
        candidate = f"{buf} {part}".strip() if buf else part
        if len(candidate) < MIN_SPEECH_CHUNK_CHARS:
            buf = candidate
        else:
            merged.append(candidate)
            buf = ""
    if buf:
        if merged:
            merged[-1] = f"{merged[-1]} {buf}"
        else:
            merged.append(buf)
    return merged


def list_available_voices() -> list[str]:
    """Return installed macOS `say` voice names (sorted)."""
    try:
        proc = subprocess.run(
            ["say", "-v", "?"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode != 0:
            return ["Samantha", "Daniel", "Alex"]
        voices: list[str] = []
        for line in proc.stdout.splitlines():
            parts = line.split()
            if parts:
                voices.append(parts[0])
        return sorted(set(voices)) or ["Samantha"]
    except Exception:
        return ["Samantha"]


def _default_spawner(cmd: list[str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


class VoiceSpeaker:
    """Sentence-queued macOS TTS engine with instant barge-in / stop support."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        voice: str = "Samantha",
        arabic_voice: str = "Majed",
        rate_wpm: int = 195,
        spawner: SaySpawner = _default_spawner,
        on_state_change: Callable[[bool], None] | None = None,
    ) -> None:
        self.enabled = enabled
        self.voice = voice
        self.arabic_voice = arabic_voice
        self.rate_wpm = max(120, min(320, rate_wpm))
        self._spawner = spawner
        self._on_state_change = on_state_change

        self._queue: queue.Queue[str | None] = queue.Queue()
        self._lock = threading.Lock()
        self._current_proc: subprocess.Popen[bytes] | None = None
        self._speaking = False
        self._closed = False
        self._recent_spoken: deque[tuple[float, list[str]]] = deque(maxlen=24)
        self._worker = threading.Thread(
            target=self._run_loop, name="rivo-tts", daemon=True
        )
        self._worker.start()

    @staticmethod
    def _echo_tokens(text: str) -> list[str]:
        return [tok.lower() for tok in _ECHO_WORD_RE.findall(text or "") if tok]

    def remember_said(self, text: str) -> None:
        """Record recently spoken text so MacBook speaker bleed is rejected as self-echo."""
        tokens = self._echo_tokens(text)
        if not tokens:
            return
        with self._lock:
            self._recent_spoken.append((time.monotonic(), tokens))

    def is_own_echo(self, heard: str, *, window_s: float = 20.0) -> bool:
        """Return True if `heard` looks like Rivo's own recent TTS output picked up by the mic.

        Uses sequence-aware 3-gram overlap (or high word overlap for short 2-4 word phrases)
        over the last `window_s` seconds (adapted from OpenUltron's echo rejection).
        """
        heard_tokens = self._echo_tokens(heard)
        if len(heard_tokens) < 2:
            return False

        now = time.monotonic()
        with self._lock:
            recent = [toks for ts, toks in self._recent_spoken if (now - ts) <= window_s]
        if not recent:
            return False

        # Combine recent utterances in window
        spoken_pool: list[str] = []
        for toks in recent:
            spoken_pool.extend(toks)
        if len(spoken_pool) < 2:
            return False

        # Check contiguous 3-word phrase match (high precision, handles partial bleed)
        if len(heard_tokens) >= 3 and len(spoken_pool) >= 3:
            spoken_trigrams = {
                (spoken_pool[i], spoken_pool[i + 1], spoken_pool[i + 2])
                for i in range(len(spoken_pool) - 2)
            }
            heard_trigrams = [
                (heard_tokens[i], heard_tokens[i + 1], heard_tokens[i + 2])
                for i in range(len(heard_tokens) - 2)
            ]
            if any(tg in spoken_trigrams for tg in heard_trigrams):
                return True

        # Short utterance (2-5 words): require >= 75% word overlap with recently spoken words
        if len(heard_tokens) <= 5:
            spoken_set = set(spoken_pool)
            hits = sum(1 for tok in heard_tokens if tok in spoken_set)
            if (hits / len(heard_tokens)) >= 0.75:
                return True

        return False

    @property
    def is_speaking(self) -> bool:
        with self._lock:
            return self._speaking

    def configure(
        self,
        *,
        enabled: bool | None = None,
        voice: str | None = None,
        arabic_voice: str | None = None,
        rate_wpm: int | None = None,
    ) -> None:
        if enabled is not None:
            self.enabled = enabled
            if not enabled:
                self.stop()
        if voice is not None and _SAFE_VOICE_RE.match(voice.strip()):
            self.voice = voice.strip()
        if arabic_voice is not None and _SAFE_VOICE_RE.match(arabic_voice.strip()):
            self.arabic_voice = arabic_voice.strip()
        if rate_wpm is not None:
            self.rate_wpm = max(120, min(320, int(rate_wpm)))

    def speak(self, text: str) -> list[str]:
        """Queue Markdown or plain text to be spoken sentence by sentence."""
        if not self.enabled or self._closed:
            return []
        chunks = split_sentences(text)
        for chunk in chunks:
            self.remember_said(chunk)
            self._queue.put(chunk)
        return chunks

    def stop(self) -> None:
        """Immediately silence active speech and drop all queued sentences (barge-in)."""
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break

        with self._lock:
            proc = self._current_proc
            self._current_proc = None
            was_speaking = self._speaking
            self._speaking = False

        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=0.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

        if was_speaking and self._on_state_change is not None:
            self._on_state_change(False)

    def close(self) -> None:
        self._closed = True
        self.stop()
        self._queue.put(None)

    def _set_speaking(self, active: bool) -> None:
        changed = False
        with self._lock:
            if self._speaking != active:
                self._speaking = active
                changed = True
        if changed and self._on_state_change is not None:
            self._on_state_change(active)

    def _build_cmd(self, text: str) -> list[str]:
        cmd = ["say", "-r", str(self.rate_wpm)]
        chosen_voice = self.arabic_voice if detect_language_profile(text) == "ar-EG" and self.arabic_voice else self.voice
        if chosen_voice and _SAFE_VOICE_RE.match(chosen_voice):
            cmd.extend(["-v", chosen_voice])
        cmd.append(text)
        return cmd

    def _run_loop(self) -> None:
        while not self._closed:
            item = self._queue.get()
            if item is None:
                break
            if not self.enabled:
                continue

            self._set_speaking(True)
            proc: Any = None
            try:
                proc = self._spawner(self._build_cmd(item))
                with self._lock:
                    self._current_proc = proc
                proc.wait()
            except Exception:
                pass
            finally:
                with self._lock:
                    if self._current_proc is proc:
                        self._current_proc = None
                if self._queue.empty():
                    self._set_speaking(False)
