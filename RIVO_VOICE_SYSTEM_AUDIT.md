# RIVO — Voice System Technical Audit

**Audit Baseline Commit:** `d4bd61a` (Checkpoint tag: `pre-rivo-voice-overhaul`)  
**Host Platform:** macOS 27.2.1 (Build 26B131), MacBook Air M5, 16 GB Unified Memory, Python 3.14.10  
**Audio Hardware Detected:** `BuiltInMicrophoneDevice` (MacBook Air Microphone), Continuity `iPhone Microphone`  
**Installed Apple Speech Status:** `en-US` (`available=true`, `on_device=true`), `ar-EG` / `ar-SA` (`available=true`, `on_device=false`; `SpeechTranscriber` macOS 26+ has no Arabic locales)

---

## 1. End-to-End Voice Execution Path (Current Architecture)

```text
Microphone (System Default ONLY — no CoreAudio device binding)
  └─> app/voice/macos_speech.swift (compiled native Mach-O binary: rivo-speech)
        ├─ Mode 1: `listen` -> SpeechController (AVAudioEngine tap 1024 frames -> ensureMonoPCMBuffer -> SFSpeechAudioBufferRecognitionRequest)
        └─ Mode 2: `wake` / `live` -> WakeController (AVAudioEngine tap -> fixed RMS >= 0.012 gate -> 14-buf preRoll -> SFSpeechRecognizer)
              └─ Emits NDJSON over stdout: ready | level | partial | final | wake_ready | wake | utterance | error
                    └─> app/voice/stt.py (MacOSSpeechRecognizer) / app/voice/wake.py (WakeWordDaemon subprocess reader thread)
                          ├─ is_trivial_noise() + VoiceSpeaker.is_own_echo()
                          └─ extract_wake_command() (regex prefix/bare check)
                                └─> app/ui/window.py (WakeSignalBridge -> _on_live_utterance / _on_wake_word_triggered / _on_voice_final)
                                      └─> _route_spoken_command()
                                            ├─ Approval check: parse_voice_approval()
                                            ├─ Stop check: is_stop_command()  [<= 4 words only]
                                            ├─ Handoff check: detect_handoff_command() / inject_redirect()
                                            └─ Default: prompt_input.setText() -> _on_send_clicked()
                                                  ├─ app/voice/fast_path.py: try_instant_command() (time/date/handoff/single app launch)
                                                  └─ app/agent/orchestrator.py: Orchestrator.run() -> tools -> VoiceSpeaker.speak() (`say`)
                                                        └─ _on_speaking_changed(True) -> wake_daemon.pause()  [BLOCKS VOICE BARGE-IN]
```

---

## 2. Root Causes of Every Reported Voice Failure

### P0-1 — Aggressive Premature Truncation of Long Spoken Commands
| Root Cause | Exact File & Location | Mechanism & Measured Impact |
|---|---|---|
| **6-second hard cap after wake word** | `app/voice/macos_speech.swift:478` (`maxWakeCaptureSeconds = 6.0`) and `:764-770` (`tickWatchdog`) | As soon as `"Rivo"` / `"Hey Rivo"` is spotted, `wakeSpottedAt` is recorded and `tickWatchdog()` force-cuts the utterance at **6.0 seconds total** regardless of whether the user is still speaking. Multi-sentence commands (10–25 s) are ALWAYS truncated mid-sentence. |
| **0.75-second wake-command silence cutoff** | `app/voice/macos_speech.swift:477` (`wakeCommandPauseSeconds = 0.75`) | Any natural breath or thinking pause of 0.75 s between clauses immediately terminates and dispatches an incomplete command. |
| **1.05-second open-mic silence cutoff & 22 s cap** | `app/voice/macos_speech.swift:474-475` (`openMicSilenceSeconds = 1.05`, `openMicMaxUtteranceSeconds = 22.0`) | In always-on `live` mode, a brief 1.1 s thinking pause splits one multi-step instruction into two disconnected half-commands. |
| **No chunked/overlapping long-form continuation** | `app/voice/macos_speech.swift:476` (`maxSessionSeconds = 45.0`), `:771` | Apple `SFSpeechRecognizer` enforces an internal ~60 s single-request ceiling; `WakeController` simply cancels and discards at 45 s (`SpeechController` caps at 25 s) with zero audio chunking, overlap windows, or transcript stitching. |
| **Premature partial emission on watchdog/error** | `app/voice/macos_speech.swift:324-332`, `:715-727`, `:755-769` | On watchdog expiry or recognizer error, `latestTranscript` (an unfinalized partial) is emitted as a final `utterance` / `wake` without verifying endpoint stability or draining trailing audio. |

### P0-2 — No Distinction Between Addressed Commands and Background Conversations
| Root Cause | Exact File & Location | Mechanism & Measured Impact |
|---|---|---|
| **Ungated open-mic execution** | `app/voice/wake.py:345-360` (`WakeWordDaemon._run_loop`), `app/ui/window.py:1244-1290` (`_on_live_utterance`) | Default preference is `always_on_voice = True` (`mode = "open"`). Every spoken phrase picked up by the microphone that is ≥ 2 chars and not in `_NOISE_FILLERS` or `is_own_echo()` is immediately forwarded to `_on_send_clicked()` → `Orchestrator.run()`. Two people conversing nearby or YouTube/TV audio triggers unintended agent actions. |
| **No active conversational follow-up window** | `app/voice/wake.py`, `app/ui/window.py` | There is no middle ground between "always-on open mic that executes everything" and "wake-only mode that requires repeating `'Hey Rivo'` on every single turn." There is no decaying session window (`WAKE -> ACTIVE_SESSION -> IDLE`) with contextual turn-taking. |
| **Zero command-addressing classification** | `app/voice/wake.py`, `app/voice/commands.py` | No multi-signal addressing gate evaluating wake-word presence, active turn window, speaker continuity, directive/imperative intent vs third-person ambient narration, or fail-closed refusal on ambiguous speech. |
| **Zero speaker diarization or optional voiceprint verification** | Entire `app/voice/` package | No acoustic feature extraction (log-mel / spectral / pitch / energy profile), no multi-speaker change detection, and no opt-in owner speaker verification. Another person speaking during an active session is indistinguishable from the user. |

### P0-3 — Fixed Energy VAD, Missing Audio Buffering Guarantees & Dropped Frames
| Root Cause | Exact File & Location | Mechanism & Measured Impact |
|---|---|---|
| **Hardcoded RMS threshold (`0.012`)** | `app/voice/macos_speech.swift:249`, `:473` | Fixed `rms >= 0.012` fails in both directions: quiet speakers / soft trailing consonants drop below `0.012` (triggering premature silence), while steady AC/fan/TV noise above `0.012` keeps recognition running continuously and burns CPU. No adaptive noise floor or steady-noise escape. |
| **Unstructured ring buffer & missing post-roll** | `app/voice/macos_speech.swift:462-463`, `:586-604` | `preRoll` stores at most 14 arbitrary-length hardware buffers (~298 ms at 48 kHz / 1024 frames) with no sample-rate normalization, no monotonic timestamps, no sequence IDs, no post-roll padding after speech ends, and no PCM retention for downstream diarization/verification or secondary ASR. |
| **No microphone device selection or hot-swap recovery** | `app/voice/macos_speech.swift:239, 523`, `app/ui/settings_view.py:276-332` | Always binds blindly to `audioEngine.inputNode` (system default). Connecting/disconnecting AirPods or Continuity iPhone Microphone silently breaks or switches capture without notification or UI selection. |

### P0-4 — Broken English + Egyptian Arabic Code-Switching
| Root Cause | Exact File & Location | Mechanism & Measured Impact |
|---|---|---|
| **Single-locale `SFSpeechRecognizer` lock-in** | `app/voice/macos_speech.swift:804-805`, `app/voice/stt.py:92` | Only one locale (`en-US` by default) runs per recognition request. `en-US` mangles Egyptian Arabic words (`افتح الDownloads folder واعمل folders للصور والdocuments`) into nonsensical English phonemes. `ar-EG` is online-only (`on_device=false`), misses English technical nouns (`VS Code`, `Downloads`, `React`, `PDF`), and cannot run offline. |
| **Incomplete bilingual normalization & tech-term protection** | `app/voice/fast_path.py:11-20`, `app/voice/commands.py:11-94` | `_TRANSCRIPT_FIXUPS` covers only 8 English app names; does not preserve Egyptian Arabic + English code-switched terms (`افتح`, `الDownloads`, `الproject`, `VS Code`) or detect bilingual mixed commands cleanly. |

### P1-5 — Broken Voice Barge-In & Coarse Interruption Handling
| Root Cause | Exact File & Location | Mechanism & Measured Impact |
|---|---|---|
| **Mic completely paused during TTS playback** | `app/ui/window.py:1330-1337` (`_on_speaking_changed`) | Calling `self.wake_daemon.pause()` whenever `VoiceSpeaker` speaks makes Rivo completely deaf to spoken barge-in (`"Stop"`, `"Wait"`, `"استنى"`, `"Stop, change the plan"`) until TTS finishes or the user clicks Stop/Esc. |
| **4-word cap & substring bug in `detect_stop_command`** | `app/voice/commands.py:124-129` | Rejects `"Stop, change the plan"` (5 words) and `"No, do something else"` (4–5 words), fails to separate **pure cancellation** (`"Cancel that"`, `"خلاص وقف"`) from **interrupt-and-pivot corrections** (`"Stop, open Safari instead"`), and uses substring matching so `"stop the timer"` falsely matches `"stop"`. |
| **No pending queue drain on cancellation** | `app/ui/window.py:1257-1290`, `:1383-1398` | Utterances arriving concurrently while cancelling can race with `_worker` teardown or fire stale commands after cancellation. |

### P1-6 — Implicit State Management & Missing Concurrency Fencing
| Root Cause | Exact File & Location | Mechanism & Measured Impact |
|---|---|---|
| **Scattered boolean state flags** | `app/ui/window.py:217-259`, `:1212-1338` | Voice lifecycle is spread across `_wake_state`, `_voice_worker`, `_pending_approval`, `speaker.is_speaking`, and `handoff.state` with no canonical 11-state finite state machine (`IDLE` → `WAKE_WORD_DETECTED` → `LISTENING` → `SPEECH_DETECTED` → `TRANSCRIBING` → `FINALIZING` → `UNDERSTANDING` → `EXECUTING` → `SPEAKING` → `INTERRUPTED` → `ERROR`). |
| **No utterance generation / idempotency fencing** | `app/voice/wake.py`, `app/ui/window.py` | Rapid reconnects or late recognition callbacks lack Python-side monotonic turn tokens and duplicate-transcript guards. |

---

## 3. Current Dependencies & Performance Bottlenecks

- **Python runtime:** Python 3.14.10 (`.venv`), minimal dependency footprint (`PySide6`, `pydantic`, `requests`, `python-dotenv`, `Pygments`, `pytest`). Heavy Python ML packages (`numpy`, `scipy`, `onnxruntime`, `faster-whisper`, `pyannote.audio`) are **not** installed and `onnxruntime`/`ctranslate2` wheels lag Python 3.14.
- **Native macOS / Homebrew tools:** `swiftc`, `AVFoundation`, `CoreAudio`, `Accelerate` (`vDSP`), `Speech.framework`, `ffmpeg`, `say` (`Samantha`, `Majed` ar_001), Ollama (`qwen3.5:2b`, `4b`, `9b`, `rivo-personal`).
- **Key Bottlenecks:**
  1. Un-gated `SFSpeechRecognizer` activations in noisy rooms burn CPU needlessly; meanwhile `ar-EG` requires remote network round-trips.
  2. Single-pass Apple Speech cannot do offline Egyptian Arabic + English code-switching; a lightweight native local Whisper C++ (`whisper.cpp` on Apple Silicon Metal GPU, optional `ggml-small-q5_1` ~190 MB loaded on-demand only) or pluggable local ASR backend is required alongside Apple's instant `en-US` stream.
  3. Acoustic speaker diarization & optional verification can run with **zero heavy Python dependencies** using pure-Python/Swift FFT/log-mel MFCC spectral embeddings (`< 3 ms` per utterance, `< 2 MB` RAM), with optional upgrade path to ONNX embeddings when available.

---

## 4. Prioritized Remediation Roadmap

1. **P0 — Adaptive Audio Capture, VAD & Ring Buffer (`app/voice/audio_pipeline.py`, `macos_speech.swift`):** Adaptive noise floor, noise escape, configurable pre-roll/post-roll, adaptive clause-aware silence endpointing (no 0.75 s / 6.0 s cutoffs!), CoreAudio microphone selection, and PCM frame buffering with monotonic sequence numbers.
2. **P1 — Long-Form Chunked Transcription & Reconciliation (`app/voice/longform.py`, `app/voice/asr.py`):** Seamless 25 s overlapping audio windows (3.0 s overlap) with exact word-level overlap deduplication and chronological stitching across arbitrarily long commands (> 2 minutes).
3. **P2 — Wake-Word & Multi-Signal Command Addressing (`app/voice/addressing.py`, `app/voice/wake.py`):** Configurable wake word (`"Rivo"` / `"Hey Rivo"` / `"ريفو"` / `"يا ريفو"`), decaying conversational follow-up window, directive/ambient classifier, fail-closed rejection of background conversations/TV.
4. **P3 — Local Speaker Diarization & Opt-In Verification (`app/voice/speaker.py`):** Frame-level MFCC + pitch + spectral-flux acoustic speaker segmentation (diarization) cleanly decoupled from opt-in user-enrolled speaker verification (cosine voiceprint embeddings only — zero raw audio stored by default, never mandatory).
5. **P4 — English + Egyptian Arabic Code-Switching (`app/voice/bilingual.py`, `app/voice/asr.py`):** Native mixed-language recognition (local `whisper.cpp` Metal backend when present + dual-locale Apple Speech fallback), Arabic/English mixed-script preservation, technical vocabulary protection, and Egyptian dialect command/interruption parsing.
6. **P5 — Conversational Turn Management & Explicit 11-State FSM (`app/voice/state_machine.py`, `app/voice/session.py`):** Thread-safe explicit 11-state voice FSM with generation tokens, active session TTL, contextual follow-up resolution, and duplicate/stale-buffer prevention.
7. **P6 — End-to-End Barge-In & Interruption (`app/voice/commands.py`, `app/ui/window.py`):** Keep low-power barge-in listener armed with echo rejection during TTS; distinguish pure cancellation (`Stop`, `خلاص وقف`, `استنى`) from correction/pivot (`Stop, change the plan`); immediately stop TTS, cancel `Orchestrator`, flush queues, and apply replacements cleanly.
8. **P7–P9 — Desktop UI Integration & Real Benchmarks:** Expose all 11 states, mic selector, VAD/endpoint/language/speaker settings in `SettingsView`, `VoiceActivityBar`, and `FloatingVoiceHUD`, and validate with real automated audio benchmarks and all 7 acceptance tests.
