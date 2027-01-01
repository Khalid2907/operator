# RIVO — Voice Intelligence Overhaul Implementation Log

**Checkpoint Tag:** `pre-rivo-voice-overhaul` (`d4bd61a`)  
**Release Version:** Rivo v2.2 Voice Intelligence Overhaul  
**Verification:** `pyright` = 0 errors, 0 warnings · `pytest` = **111/111 passed** · `privacy_guard.py` = 0 leaks · `/Applications/Rivo.app` rebuilt & signed with persistent local identity (`F8D7D4B2AE4E...`)

---

## Phase-by-Phase Execution Summary

### Phase 1 & Phase 2 — Audit, Reference Analysis & Baseline
- Audited the entire Rivo voice stack (`app/voice/*`, `app/ui/window.py`, `app/ui/voice_hud.py`, `app/ui/settings_view.py`, `app/computer/handoff.py`) and documented all P0/P1 root causes in [RIVO_VOICE_SYSTEM_AUDIT.md](RIVO_VOICE_SYSTEM_AUDIT.md).
- Conducted source-code-level analysis of `references/freefall-main` (MIT), `references/openclaw-main` (MIT), and `references/OpenUltron-main` (Apache 2.0) in [RIVO_VOICE_REFERENCE_ANALYSIS.md](RIVO_VOICE_REFERENCE_ANALYSIS.md) without modifying any reference repo.
- Created Git checkpoint tag `pre-rivo-voice-overhaul` and recorded real unmodified baseline metrics in `docs/benchmarks/voice_baseline.json` (showing 57.1% wake truncation, 100% open-mic ambient false activation, 75% wake direct recall due to Arabic comma `،`, 0% follow-up recall, and 70% interruption accuracy).

### Phase 3 (P0 & P1) — Adaptive VAD, Timestamped Ring Buffer & Long-Form ASR
- Created [app/voice/audio_pipeline.py](app/voice/audio_pipeline.py):
  - `AudioFrame` + `AudioRingBuffer` (pre-roll, post-roll, sequence-gap tracking, bounded backpressure).
  - `AdaptiveVAD` + `VADConfig`: asymmetric adaptive dBFS noise floor, steady noise escape (fan/AC hum), clause-continuation silence extension (`+1.2 s`), and overlapping streaming chunk emission.
- Created [app/voice/longform.py](app/voice/longform.py):
  - `split_pcm_overlapping_windows()`, `reconcile_overlap()` (fuzzy/exact word-level boundary deduplication preserving Arabic & English script), `merge_chunk_transcripts()`, and `LongFormTranscriber` with full lifecycle phases (`transcribing → more_audio → finalizing → transcript_complete | incomplete | failed`) and cancellation support.
- Upgraded [app/voice/macos_speech.swift](app/voice/macos_speech.swift) and [app/voice/stt.py](app/voice/stt.py):
  - Removed `maxWakeCaptureSeconds = 6.0` and `wakeCommandPauseSeconds = 0.75` truncation bugs; replaced with configurable `--silence` (default `2.0 s` + `+1.2 s` mid-clause grace), `--trigger-silence` (`4.5 s`), and `--max-seconds` (`180 s`) with seamless 48 s rolling Apple Speech session rotation.
  - Added CoreAudio microphone enumeration (`rivo-speech devices`), explicit mic binding (`--mic-uid`), offline file transcription (`rivo-speech transcribe`), enrollment clip capture (`rivo-speech record`), and ephemeral 16 kHz mono PCM16 WAV capture (`--save-utterance-dir`) for Tier-2 Python bilingual ASR & speaker analysis.
  - Updated [scripts/install_macos_app.sh](scripts/install_macos_app.sh) to link `-framework AudioToolbox -framework CoreAudio`.

### Phase 4 & Phase 5 (P2, P3, P4) — Wake Word, Command Addressing, Speaker Diarization/Verification & Bilingual Code-Switching
- Created [app/voice/bilingual.py](app/voice/bilingual.py):
  - `BILINGUAL_WHISPER_PROMPT`, `clean_asr_transcript()`, `normalize_bilingual_transcript()` (preserves original Arabic & English script without forced translation), `detect_language_profile()`, and bilingual `is_incomplete_clause()`.
- Created [app/voice/asr.py](app/voice/asr.py):
  - `WhisperCppBackend` (installed Homebrew `whisper-cpp` 1.9.6 Metal + 181 MB `ggml-small-q5_1.bin` in `~/.rivo-private/models/whisper/`), `AppleSpeechFileBackend`, and `HybridASREngine`.
- Created [app/voice/speaker.py](app/voice/speaker.py):
  - Pure-Python radix-2 FFT + 20-band Mel/12-MFCC + autocorrelation F0 pitch + spectral embedding engine.
  - `SpeakerDiarizer` ("who spoke when" — tuned to `window_s=1.8`, `hop_s=0.9`, `same_speaker_threshold=0.62`, `frame_stride=4` after benchmark revealed over-splitting on initial `0.74` threshold; achieved exact 1→1 and 2→2 speaker counts at 419.8 ms).
  - Strictly optional, opt-in `SpeakerVerifier` (disabled by default, never stores raw audio, `MIN_VOICED_SECONDS=0.75` guard, `0o600` private vector storage).
- Created [app/voice/addressing.py](app/voice/addressing.py) and upgraded [app/voice/wake.py](app/voice/wake.py):
  - Fixed Unicode Arabic punctuation (`،` U+060C, `؟` U+061F) in wake regexes and tokenization across `bilingual.py`, `commands.py`, `longform.py`, and `wake.py` (switched `\u0600-\u06ff` to `\u0621-\u064a\u0660-\u0669` so Arabic commas never glue onto words).
  - Built `VoiceConversationSession` (20 s decaying follow-up window + primary speaker continuity) and `CommandAddressingEngine` (`wake_session` [default], `always_on_addressed`, `push_to_talk`, fail-closed on ambient conversation/TV/other speakers).

### Phase 6, Phase 7 & Phase 9 (P5, P6) — 11-State FSM & Bilingual Real-Time Barge-In
- Created [app/voice/state_machine.py](app/voice/state_machine.py): explicit 11-state `VoiceStateMachine` with single-owner mic locking, monotonic generation fencing, and duplicate-transcript idempotency cache.
- Upgraded [app/voice/commands.py](app/voice/commands.py): structured `classify_interruption()` separating `cancel`, `pause`, `correction` (extracting `replacement_command`), and `none` (protecting `"Stop the timer"`, `"Wait for the download"`).
- Upgraded [app/voice/tts.py](app/voice/tts.py): bilingual voice switching (`Majed` for Arabic, `Samantha` for English).
- Added live `mode barge_in` in `macos_speech.swift` + `WakeWordDaemon.enter_barge_in_mode()` so spoken `"Stop"`, `"Wait"`, `"استنى"`, and `"Stop, change the plan"` interrupt active TTS & tasks immediately instead of pausing the mic.

### Phase 10 & Phase 11 (P8, P9) — Desktop UI Integration, Tests & Benchmarks
- Upgraded [app/voice/background.py](app/voice/background.py), [app/ui/theme.py](app/ui/theme.py), [app/ui/voice_hud.py](app/ui/voice_hud.py), [app/ui/components.py](app/ui/components.py), [app/ui/settings_view.py](app/ui/settings_view.py), and [app/ui/window.py](app/ui/window.py):
  - Exposed all 11 voice states, speaker/session indicator pill, real CoreAudio mic picker, interaction mode, bilingual language mode, wake word & sensitivity, VAD dBFS threshold, silence endpoint, max command duration, chunk size, follow-up TTL, live barge-in toggle, local ASR status, and optional Speaker Verification enrollment/delete controls.
- Created [tests/test_voice_overhaul.py](tests/test_voice_overhaul.py) covering all 7 acceptance tests, reliability/edge cases, real `whisper.cpp` Metal decoding, and offscreen PySide6 UI validation.
- Documented real BEFORE vs. AFTER results in [RIVO_VOICE_BENCHMARK_REPORT.md](RIVO_VOICE_BENCHMARK_REPORT.md) and `docs/benchmarks/voice_after.json`.
