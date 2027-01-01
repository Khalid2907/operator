# RIVO — Reference Voice Architecture Analysis

**Scope:** Read-only source-code analysis of all three projects inside `references/` (all reference repositories kept strictly untouched).

| Repository | Path | License | Primary Language(s) | Voice Scope |
|---|---|---|---|---|
| **Freefall** | `references/freefall-main` | **MIT** | Python + Swift (macOS) + Rust | Full local VAD, adaptive noise escape, early speculative STT, multi-backend local ONNX/Whisper STT, multilingual stop-word & transcript cleaning, addressing decider |
| **OpenClaw** | `references/openclaw-main` | **MIT** | Swift (macOS/iOS) + TypeScript | Production macOS `AVAudioEngine` + CoreAudio device binding/hot-swap, generation-fenced `VoiceWakeRuntime` & `TalkModeRuntime`, `VoiceSessionCoordinator` idempotency, live speech & hotkey barge-in, 120 s capture ceiling |
| **OpenUltron** | `references/OpenUltron-main` | **Apache 2.0** | Python + Rust + TypeScript | Kaldi 80-band log-mel speaker verification (`voice_id.py` WeSpeaker ResNet34), Faster-Whisper local backend with hotwords, sentence-pipelined TTS with cancellation, bilingual TTS voice routing |

---

## 1. Deep Source-Code Findings per Project

### 1.1 Freefall (`references/freefall-main` — MIT)
- **Adaptive Energy VAD with Noise Escape** — `src/freefall/audio/vad.py` (`EnergyVAD`, `rms_dbfs`, `VADEvent`):
  - Pure Python (`array` + `math`, zero external dependencies).
  - Continuously adapts room noise floor in silence: `noise_db = 0.95 * noise_db + 0.05 * db`.
  - Requires `db > max(min_db=-45.0, noise_db + margin_db=12.0)` for `start_ms=90 ms` before opening an utterance, prepending a rolling 10-chunk pre-roll buffer (`self._pre`) so initial syllables are never lost.
  - **Noise Escape (`_steady`):** Solves the classic energy-VAD failure where steady fans/AC hum keep an utterance open forever. If post-speech energy stays ≥ `noise_escape_db` (10 dB) below utterance peak AND within `noise_steady_db` (6 dB) variance for `noise_escape_ms` (750 ms), it closes cleanly and lifts `noise_db = max(noise_db, _steady_hi)`.
  - *Weakness for Rivo:* Default `hangover_ms = 500 ms` and `max_utterance_s = 20.0 s` are tuned for short single-action commands — too short for Rivo's long multi-clause spoken instructions with thinking pauses.
- **Early Speculative Transcription** — `src/freefall/audio/early.py` (`EarlyTranscriber`):
  - Starts local STT after `pause_ms = 250 ms` of quiet; if the speaker resumes even softly (`after_margin_db = 6 dB` above floor), discards the speculative run (`stats.discarded += 1`) and transcribes the complete recording at end-of-speech.
- **Utterance Cleaning & Multilingual Stop Detection** — `src/freefall/audio/utterance.py` (`heard_speech`, `clean_transcript`, `is_stop`, `_norm`):
  - Strips ASR non-speech annotations (`[BLANK_AUDIO]`, `(coughing)`, `♪`) while preserving dictated parenthetical content containing digits or real words (e.g., `"search for (2024) revenue"`).
  - Normalizes via Unicode NFD stripping combining marks (`Mn`, including Arabic tashkeel/short vowels) and checks **whole-utterance** stop commands (including Arabic `توقف`, `وقف`, `إلغاء`, `الغاء`) so `"stop the timer"` is NOT falsely intercepted.
- **Fail-Closed Addressed-to-Agent Pipeline** — `src/freefall/audio/voice.py` (`VoicePipeline._addressed`, `_final`):
  - Evaluates `addressed_to_agent` (and `intent_complete` for partials) before executing; **fails closed** when uncertain (`p is None` → `ignored`), ensuring overheard background speech never launches unintended computer actions.
- **Local On-Device ASR Catalog** — `src/freefall/audio/local_speech.py` & `stt.py`:
  - Supports SHA-256-verified ONNX models (`parakeet:v3`, `whisper:small`, `whisper:turbo`) and loopback `whisper-local`. Explicitly notes Python 3.12–3.13 wheel constraint (`onnxruntime` lacks stable Python 3.14 wheels — directly relevant to Rivo's Python 3.14.10 environment).

### 1.2 OpenClaw (`references/openclaw-main` — MIT)
- **Long-Capture Wake Runtime & Stale-Callback Fencing** — `apps/macos/Sources/OpenClaw/VoiceWakeRuntime.swift`:
  - Eliminates Rivo's 6-second truncation bug by separating `triggerOnlySilenceWindow = 5.0 s` (user said `"Hey Rivo"` and paused before speaking) from `silenceWindow = 2.0 s` (post-command silence) and setting **`captureHardStop = 120.0 s`**!
  - Uses monotonic `recognitionGeneration &+= 1` before stopping/restarting `AVAudioEngine` / `SFSpeechRecognitionTask` so delayed Apple Speech callbacks from an old session are deterministically dropped.
  - Adaptive asymmetric noise floor (`noteAudioLevel`): tracks downward fast (`alpha = 0.08`) and upward slowly (`alpha = 0.01`), requiring `rms >= max(minSpeechRMS, noiseFloorRMS * 6.0)`.
  - Separates `committedTranscript` vs `volatileTranscript` for flicker-free UI display.
- **CoreAudio Microphone Selection & Hot-Swap Observer** — `apps/macos/Sources/OpenClaw/AudioInputDeviceObserver.swift` & `SpeechCaptureResources.swift`:
  - Queries live CoreAudio input devices (`kAudioHardwarePropertyDevices`, `kAudioDevicePropertyDeviceIsAlive`, `kAudioDevicePropertyStreamConfiguration`), binds a chosen mic via `AudioUnitSetProperty(kAudioOutputUnitProperty_CurrentDevice)`, preflights `hasUsableDefaultInputDevice()` to prevent `AVAudioEngine.inputNode` SIGABRT, and listens to `kAudioHardwarePropertyDefaultInputDevice` for clean hot-swap restarts.
- **Session Idempotency & Race Prevention** — `apps/macos/Sources/OpenClaw/VoiceSessionCoordinator.swift`:
  - Single active `Session(token: UUID, sendState: ready|sending|failed|accepted)` prevents duplicate dispatch from overlapping silence timers, manual send clicks, and final recognizer callbacks.
- **Live Speech & Key Barge-In During TTS** — `apps/macos/Sources/OpenClaw/TalkModeRuntime.swift` (`beginSpeaking`, `handleRecognition`, `stopSpeaking`) & `TalkSpeechInterruptMonitor.swift`:
  - Keeps speech recognition active during `.speaking` phase (`if self.phase == .speaking, interruptOnSpeech`), immediately cancelling playback on high-confidence speech barge-in (`stopSpeaking(reason: .speech)`) and recording `lastInterruptedAtSeconds` so the next prompt knows where playback was interrupted!

### 1.3 OpenUltron (`references/OpenUltron-main` — Apache 2.0)
- **Speaker Verification / Owner Voiceprint** — `src/ultron/voice_id.py` (`fbank`, `embed`, `enroll`, `score`, `is_owner`, `_speech_seconds`):
  - Computes 80-band Kaldi-style log-mel filterbanks (25 ms frame / 10 ms hop, pre-emphasis `0.97`, Povey window, CMN) and compares L2-normalized cosine similarity against an enrolled mean voiceprint (`threshold = 0.30`).
  - Critical safeguard: **`MIN_SECONDS = 0.8`** (`_speech_seconds` measures actual voiced frames > 15% of peak RMS) so short commands (`"yes"`, `"stop"`) are not falsely rejected due to insufficient acoustic duration; cleanly fails open when disabled or unenrolled; explicitly requires user enrollment (`LINES`) rather than silent enrollment.
  - *Dependency constraint for Rivo:* Requires `numpy` + `onnxruntime` (WeSpeaker ResNet34 ONNX ~25 MB). Rivo can implement the exact same Kaldi-style log-mel + MFCC + pitch + delta acoustic embedding pipeline in **pure Python / native Swift Accelerate (`vDSP`)** with zero external dependencies, while keeping an optional pluggable backend interface for ONNX speaker embeddings if installed later.
- **Local Whisper Backend with Hotwords** — `src/ultron/speech/faster_whisper.py` (`FasterWhisperBackend`):
  - Passes custom domain hotwords (`ULTRON_STT_HOTWORDS`) to bias recognition toward app names and technical vocabulary without breaking natural speech.
- **Pipelined Sentence TTS with Cancellable Prefetch** — `src/ultron/cli/_voice_chat.py` (`_play_pipelined`, `VoiceSession`), `src/ultron/ultron_voice.py` (`is_hindi`, `trim`):
  - Bounded 1-slot prefetch queue (`queue.Queue(maxsize=1)`) with `threading.Event` cancellation so interrupted replies stop immediately without synthesizing unused trailing sentences, plus script/word-based bilingual voice switching.
- **Legacy Fixed-Threshold Recorder (Anti-Pattern to Avoid)** — `src/ultron/speech/voice_io.py`:
  - Uses hardcoded `_SILENCE_THRESHOLD = 500`, `_SILENCE_SECONDS = 1.5`, `_MAX_RECORD_SECONDS = 30`, no pre-roll, no noise adaptation — confirms why fixed thresholds fail on long or noisy commands.

---

## 2. Capability Comparison Matrix

| Capability | Reference implementation | RIVO implementation (Current `d4bd61a`) | Proposed improvement for RIVO |
|---|---|---|---|
| **Long audio handling** | **OpenClaw** `VoiceWakeRuntime.swift` (`captureHardStop = 120 s`, `silenceWindow = 2.0 s`, `triggerOnlySilenceWindow = 5.0 s`); **Freefall** `vad.py` (`max_utterance_s = 20 s`) | `macos_speech.swift`: **`maxWakeCaptureSeconds = 6.0 s`**, `wakeCommandPauseSeconds = 0.75 s`, `openMicSilenceSeconds = 1.05 s`, `openMicMaxUtteranceSeconds = 22.0 s`; no chunk stitching | Adaptive clause-aware endpointing (configurable 1.8–2.5 s base + clause-continuation extension up to 3.5 s, 5.0 s trigger-only grace), 180 s+ support via **overlapping chunked windows (25 s chunks / 3 s overlap)** + deterministic boundary deduplication & transcript reconciliation |
| **VAD** | **Freefall** `EnergyVAD` (`vad.py`: adaptive `noise_db`, `margin_db = 12`, `start_ms = 90`, pre-roll, steady **noise escape**); **OpenClaw** asymmetric RMS floor (`alpha = 0.08 / 0.01`, 6× boost) | Fixed hardcoded `voiceThreshold = 0.012` RMS; no noise floor adaptation; no noise escape; no post-roll; no spectral speech vs noise discrimination | Adopt Freefall's **adaptive dBFS noise floor + steady noise escape** combined with spectral flatness / zero-crossing rate speech validation, configurable pre-roll (400 ms) & post-roll (300 ms), and timestamped sequence-tracked PCM ring buffer |
| **Streaming ASR** | **OpenClaw** `SpeechCaptureResources.swift` + `TalkModeRuntime.swift` (on-device `SFSpeechRecognizer`, generation fencing); **Freefall** `EarlyTranscriber` + `local_speech.py` (`whisper`/`parakeet`); **OpenUltron** `FasterWhisperBackend` with hotwords | Single-locale `SFSpeechRecognizer` (`en-US` on-device, `ar-EG` online-only); no bilingual code-switching; no generation token on Python side; partial sent as final on timeout | Dual-tier hybrid ASR: (1) instant on-device streaming partials (`SFSpeechRecognizer` with generation fencing & CoreAudio mic binding) + (2) **bilingual EN + Egyptian Arabic finalizer & long-form chunk transcriber** (pluggable `whisper.cpp` Metal GPU with technical/bilingual prompt + dual-locale Apple Speech fallback + clean transcript sanitizer) |
| **Speaker detection** | **OpenUltron** `voice_id.py` (80-band Kaldi log-mel + cosine similarity vs enrolled owner voiceprint, `MIN_SECONDS = 0.8` short-clip guard, fail-open when disabled) | **None** — no diarization, no acoustic speaker-change detection, no optional voiceprint verification | Build **two cleanly decoupled modules** in `app/voice/speaker.py`: (1) local acoustic **Speaker Diarizer** (MFCC + pitch + spectral centroid clustering to detect multi-speaker turns & speaker switches) and (2) **Optional Opt-In Speaker Verifier** (user-enrolled voiceprint embeddings only, zero raw audio stored by default, configurable threshold, short-clip guard) |
| **Wake word** | **OpenClaw** `VoiceWakeRuntime.swift` (energy-gated trigger + `triggerPauseWindow = 0.55 s` + `triggerOnlySilenceWindow = 5.0 s` + diacritic-insensitive trigger trimming) | `WakeWordDaemon` (`wake.py`): regex prefix/bare matching (`Hey Rivo`, `Rivo`, `يا ريفو`), immediately forces 6 s capture cap; no sensitivity control; no active follow-up window | Lightweight energy/VAD-gated wake detector with configurable sensitivity (`strict` / `balanced` / `sensitive`), fuzzy bilingual Arabic/English wake normalization (`Rivo`/`ريفو`/`يا ريفو`), 5 s trigger-only grace, and seamless handoff into a decaying **Conversational Follow-Up Session** |
| **Command recognition & addressing** | **Freefall** `VoicePipeline._addressed` (fail-closed `addressed_to_agent` gate) + `utterance.py` (`clean_transcript` preserving dictated parentheses, Unicode NFD whole-utterance `is_stop`) | Ungated `open` mode executes **every** overheard non-filler sentence in the room; no ambient conversation or TV rejection; `fast_path.py` covers 4 basic English intents | Multi-signal **Command Addressing Engine** (`app/voice/addressing.py`): evaluates wake word, push-to-talk, active session TTL, speaker continuity, bilingual command/question structure vs ambient third-person narration/media, and **fails closed** on ambiguous room speech |
| **Interruption** | **OpenClaw** `TalkModeRuntime.swift` (keeps recognizer live during `.speaking`, cancels playback on high-confidence speech barge-in, logs `lastInterruptedAtSeconds`) + `TalkSpeechInterruptMonitor.swift`; **Freefall** `utterance.py` whole-utterance multilingual `is_stop` | `_on_speaking_changed(True)` **pauses mic completely** during TTS (deaf to voice barge-in); `detect_stop_command` caps at 4 words and falsely matches `"stop the timer"`; cannot separate cancel vs pivot | Keep low-overhead barge-in listener active during TTS (protected by `is_own_echo()` + energy/confidence gate); full bilingual interruption classifier distinguishing **pure cancel** (`"Stop"`, `"Cancel that"`, `"خلاص وقف"`, `"استنى"`) from **interrupt-and-pivot correction** (`"Stop, change the plan"`, `"No, do something else"`), wired end-to-end to TTS + audio capture + `Orchestrator.cancel_current_task()` + queue flush |
| **Latency & Resource Efficiency** | **Freefall** `EarlyTranscriber` (speculative local transcription in 250 ms trailing pause); **OpenClaw** native Swift `AVAudioEngine` + cached `SFSpeechRecognizer`; **OpenUltron** background `warm_up()` + pipelined sentence TTS | Always-on `rivo-speech` opens `SFSpeechRecognizer` on any room noise > 0.012 RMS; pauses/restarts audio engine on every TTS reply (~350 ms overhead); zero idle/active tiering | Two-tier Apple Silicon pipeline: lightweight energy/spectral VAD ring buffer always on (~0.5% CPU, ~25 MB RAM); ASR, diarization, and bilingual finalization run strictly on detected speech segments; eliminates redundant `AVAudioEngine` stop/start churn between turns |

---

## 3. License & Reuse Policy

- **Reused engineering concepts (clean-room adapted for Rivo, zero verbatim repository copying):**
  - Adaptive dBFS noise-floor + steady noise-escape VAD algorithm, ASR tag-cleaning, and fail-closed addressing principle (inspired by **Freefall**, MIT).
  - CoreAudio input device enumeration/binding, generation-token callback fencing, separate trigger-only vs post-command silence windows, and single-owner session idempotency (inspired by **OpenClaw**, MIT).
  - Kaldi-style log-mel speaker verification design with `MIN_SECONDS` short-clip guard and opt-in enrollment (inspired by **OpenUltron**, Apache 2.0).
- All reference repositories under `references/` remain **100% unmodified**.
