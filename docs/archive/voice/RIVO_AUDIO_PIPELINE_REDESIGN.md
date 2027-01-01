# RIVO — Audio Pipeline, Long-Form ASR & Voice State Machine Redesign

**Design Goal:** Eliminate premature command truncation, dropped audio frames, noisy-room runaway captures, and voice race conditions on Apple Silicon (MacBook Air M5, 16 GB unified memory, macOS 27, Python 3.14).

---

## 1. Two-Tier Low-Latency Architecture (Apple Silicon M5 Budget)

| Tier | Always Running? | Components | Measured/Target Footprint |
|---|---|---|---|
| **Tier 1 — Lightweight Capture & Gate** | Yes (when mic enabled) | CoreAudio mic selector + `AVAudioEngine` 16 kHz mono float/PCM16 tap + **Adaptive Energy/Spectral VAD** + timestamped pre-roll ring buffer | ~0.5–1.5% CPU, ~20–30 MB RAM |
| **Tier 2 — On-Demand Speech Intelligence** | Only during active speech / finalization | Streaming `SFSpeechRecognizer` partials + **Long-Form Chunked Finalizer** (`whisper.cpp` Metal GPU for bilingual EN+ar-EG, or Apple Speech chunk stitching fallback) + Acoustic Diarization & Optional Voiceprint + Command Addressing + Bilingual Interruption | 0% CPU idle; ~350 MB transient peak RAM during Metal Whisper decode (~0.4–1.0 s for 10 s clip), 0 MB idle when unloaded |

No heavyweight PyTorch / `pyannote` / `onnxruntime` daemons run continuously alongside Ollama (`qwen3.5:4b` ~4.0 GB).

---

## 2. Audio Capture & Timestamped Ring Buffer (`app/voice/audio_pipeline.py` & `macos_speech.swift`)

### 2.1 CoreAudio Device Selection & Hot-Swap (`macos_speech.swift`)
- Enumerate all alive CoreAudio input devices (`kAudioHardwarePropertyDevices` + `kAudioDevicePropertyDeviceIsAlive` + `kAudioDevicePropertyStreamConfiguration`) via `rivo-speech devices`.
- Support explicit `--mic-uid <uid>` binding via `AudioUnitSetProperty(kAudioOutputUnitProperty_CurrentDevice)` (adapted from OpenClaw's `AudioInputDeviceObserver`), preflighting usable default input before accessing `AVAudioEngine.inputNode` to avoid CoreAudio `SIGABRT`.
- Listen to `kAudioHardwarePropertyDevices` / `kAudioHardwarePropertyDefaultInputDevice` notifications to emit `{"type":"device_changed",...}` and seamlessly recover if AirPods/iPhone Mic disconnect mid-session.

### 2.2 Timestamped Sequence-Tracked Audio Buffering (`AudioFrame` & `AudioRingBuffer`)
Every hardware buffer is converted to **16 kHz, 16-bit signed mono PCM** and wrapped in an immutable `AudioFrame`:
- `seq: int` (strictly monotonic frame sequence ID — detects dropped/out-of-order chunks)
- `timestamp_s: float` (monotonic stream clock)
- `sample_rate: int` (canonical `16000`)
- `channels: int` (canonical `1`)
- `pcm16: bytes` (exact 2 bytes/sample)

`AudioRingBuffer` enforces:
- **Pre-roll buffer** (configurable, default `400 ms` = 20 frames at 20 ms): preserves the attack transient of the first syllable (`"Rivo..."`, `"افتح..."`) before VAD confirms speech onset.
- **Post-roll buffer** (configurable, default `300 ms`): retains trailing soft consonants/endings after speech energy drops.
- **Bounded backpressure** (`max_command_seconds`, default `180 s`, configurable `30–300 s`): never silently drops frames inside an active command; if an extreme utterance exceeds the safety cap, it emits an explicit `chunk_boundary` flush and rolls smoothly into the next overlapping window rather than losing audio.

---

## 3. Adaptive Voice Activity Detection & Clause-Aware Endpointing (`AdaptiveVAD`)

Replaces Rivo's fixed `voiceThreshold = 0.012` RMS and rigid `0.75 s` / `1.05 s` / `6.0 s` hard cutoffs:

1. **Asymmetric Adaptive Noise Floor (`noise_db`):**
   - Tracks room noise in dBFS during non-speech: fast downward decay (`alpha_down = 0.08`), slow upward drift (`alpha_up = 0.02`), clamped to `[-75 dBFS, -25 dBFS]`.
   - Speech threshold: `db > max(min_speech_db, noise_db + speech_margin_db)` (defaults: `min_speech_db = -42.0`, `speech_margin_db = 10.0`).
2. **Speech vs. Steady Noise Discrimination:**
   - Computes zero-crossing rate (ZCR) and frame-to-frame energy modulation alongside dBFS.
   - **Steady Noise Escape** (adapted from Freefall `vad.py`): if sound stays ≥ `noise_escape_db` (`10 dB`) below utterance peak AND within `noise_steady_db` (`6 dB`) variance for `noise_escape_ms` (`900 ms`), treats it as steady fan/AC hum, lifts `noise_db`, and closes cleanly instead of hanging open.
3. **Adaptive Endpointing (Solves P0 Long-Command Truncation!):**
   - **Minimum speech duration** (`min_speech_ms = 180 ms`): ignores keyboard taps / desk knocks.
   - **Trigger-only wait window** (`trigger_only_silence_s = 4.5 s`): if user says `"Rivo"` and pauses to think before starting the command, wait patiently up to 4.5 s.
   - **Base silence endpoint** (`silence_endpoint_s = 2.0 s`, configurable `1.0–4.0 s`): natural breathing pauses (`0.5–1.6 s`) NEVER cut off the user!
   - **Clause-continuation extension (`+1.2 s`, up to `3.2 s` total):** when the live partial transcript ends on an incomplete conjunction, preposition, filler, or trailing comma (`and`, `then`, `after that`, `also`, `or`, `for`, `to`, `into`, `actually`, `wait`, `و`, `بعدين`, `عشان`, `يعني`, `على`, `في`, `لل`), endpointing automatically extends the silence allowance so thinking mid-sentence does not split or truncate the command.
   - **No 6-second wake cap:** `max_command_seconds` defaults to **180 seconds** (3 full minutes) in both wake and active-session modes!

---

## 4. Long-Form Chunked Transcription & Overlap Reconciliation (`app/voice/longform.py`)

For long commands exceeding a single ASR window (e.g., > 25 s for Whisper 30 s context or approaching Apple Speech's ~55 s soft rotation ceiling):

```text
Audio stream:   [====== Window 1: 0s..25s ======]
                                          [====== Window 2: 22s..47s ======]
                                                                    [====== Window 3: 44s..63s ======]
Overlap zones:                            |<3.0s>|                  |<3.0s>|
```

- **Sliding overlapping windows:** `chunk_seconds = 25.0`, `overlap_seconds = 3.0` (both configurable).
- **Word-level longest suffix–prefix alignment (`reconcile_overlap`):**
  - Normalizes words (case-folded, punctuation & Arabic diacritics stripped) in the tail of Chunk `N` (last 18 words) and head of Chunk `N+1` (first 18 words).
  - Finds exact or fuzzy (Levenshtein ≤ 1 / normalized token match) longest overlapping span (`k >= 1` words) and stitches Chunk `N` + non-overlapping suffix of Chunk `N+1`, preserving exact original casing, punctuation, and Arabic/English script!
  - Preserves strict chronological ordering via `ChunkTranscript(seq, start_s, end_s, text, is_final)`.
- **Explicit Transcription Lifecycle:**
  `LISTENING → SPEECH_DETECTED → TRANSCRIBING → MORE_AUDIO → ENDPOINT_DETECTED → FINALIZING → TRANSCRIPT_COMPLETE`
  - Every result is tagged `status: Literal["partial", "final", "incomplete", "failed"]`.
  - Commands are **never** executed from `partial` or `incomplete` transcripts unless explicit live-command execution is enabled (disabled by default for safety).

---

## 5. Explicit 11-State Voice State Machine (`app/voice/state_machine.py`)

```text
IDLE
  ├─(wake heard)──────────────► WAKE_WORD_DETECTED ──► LISTENING
  ├─(push-to-talk / session)──► LISTENING
LISTENING
  ├─(VAD speech onset)────────► SPEECH_DETECTED ─────► TRANSCRIBING
TRANSCRIBING
  ├─(more speech)─────────────► TRANSCRIBING (stays active, resets endpoint timer)
  ├─(adaptive endpoint)───────► FINALIZING
FINALIZING
  ├─(addressed & complete)────► UNDERSTANDING ───────► EXECUTING ──► SPEAKING ──► LISTENING (active session) / IDLE
  ├─(ambient / ignored)───────► LISTENING / IDLE
  ├─(barge-in / stop)─────────► INTERRUPTED ─────────► LISTENING / IDLE
ANY ACTIVE STATE
  ├─(user stop / cancel)──────► INTERRUPTED ─────────► IDLE
  └─(mic / ASR fatal error)───► ERROR ───────────────► IDLE (after recovery)
```

**Concurrency & Race-Condition Guarantees:**
1. **Single-owner microphone mutex + monotonic `session_generation: int`:** Every start/stop/restart increments `session_generation`; late callbacks from superseded recognizers are dropped immediately.
2. **Utterance idempotency guard (`_recent_final_hashes`):** Prevents duplicate execution if both recognizer `isFinal` and watchdog fire on the same segment.
3. **Stale buffer flush:** Transitions into `INTERRUPTED`, `ERROR`, or `IDLE` deterministically clear pending audio frames, partial transcripts, and queued dispatches.
4. **Observable events:** Every transition emits a structured `VoiceStateTransition(prev_state, new_state, reason, generation, timestamp, metadata)` directly to the desktop UI (`VoiceActivityBar`, `FloatingVoiceHUD`, and `SettingsView`).
