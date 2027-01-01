"""Freefall-derived voice modules integrated into Rivo (MIT License, Copyright 2026 Freefall contributors).

Provides battle-tested, zero-dependency voice control primitives ported from
`references/freefall-main`:
- `EnergyVAD`, `VADEvent`, `rms_dbfs`: Adaptive noise-floor VAD with steady noise escape.
- `heard_speech`, `clean_transcript`, `is_stop`: Pre-ASR silence gating, non-speech tag stripping
  that preserves dictated parentheticals, and Unicode NFD multilingual stop detection.
- `EarlyTranscriber`, `EarlyStats`: Speculative local transcription during end-of-speech pause
  that cancels cleanly whenever the user resumes talking (even softly).
- `read_wav`, `write_wav`, `resample`, `wav_chunks`: Strict WAV I/O & fast pure-Python resampling.
- `LANGUAGES`, `normalize_language`, `language_name`: ISO 639-1 language normalization.
- `LocalWhisperClient`, `LocalWhisperServer`, `loopback_url`, `probe_local`: Loopback-only
  warm `whisper-server` HTTP client & manager (audio never leaves 127.0.0.1).
- `MicrophoneAudioWatch`: Silent CoreAudio microphone stall & recovery detector.
"""

from app.voice.freefall.audio_watch import MicrophoneAudioWatch
from app.voice.freefall.early import EarlyStats, EarlyTranscriber
from app.voice.freefall.languages import LANGUAGES, language_name, normalize_language
from app.voice.freefall.local_whisper import (
    LocalURLError,
    LocalWhisperClient,
    LocalWhisperServer,
    loopback_url,
    pcm_seconds,
    pcm_to_wav,
    probe_local,
    safe_url,
)
from app.voice.freefall.sources import (
    CHUNK_MS,
    read_wav,
    resample,
    wav_chunks,
    write_wav,
)
from app.voice.freefall.utterance import (
    SILENCE_DBFS,
    clean_transcript,
    heard_speech,
    is_stop,
)
from app.voice.freefall.vad import EnergyVAD, VADEvent, rms_dbfs

__all__ = [
    "CHUNK_MS",
    "LANGUAGES",
    "SILENCE_DBFS",
    "EarlyStats",
    "EarlyTranscriber",
    "EnergyVAD",
    "LocalURLError",
    "LocalWhisperClient",
    "LocalWhisperServer",
    "MicrophoneAudioWatch",
    "VADEvent",
    "clean_transcript",
    "heard_speech",
    "is_stop",
    "language_name",
    "loopback_url",
    "normalize_language",
    "pcm_seconds",
    "pcm_to_wav",
    "probe_local",
    "read_wav",
    "resample",
    "rms_dbfs",
    "safe_url",
    "wav_chunks",
    "write_wav",
]
