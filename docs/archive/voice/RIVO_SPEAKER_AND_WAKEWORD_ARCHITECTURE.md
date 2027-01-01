# RIVO — Wake-Word, Command Addressing, Speaker Intelligence & Bilingual Architecture

**Design Goal:** Ensure Rivo reliably distinguishes commands directed at Rivo from nearby human conversations, TV/media, and other speakers — while natively supporting English, Egyptian Arabic, code-switching, multi-turn follow-ups, and instant real-time barge-in interruptions.

---

## 1. Local Wake-Word Detection (`app/voice/wake.py` & `macos_speech.swift`)

- **Default Wake Word:** `"Rivo"` (configurable trigger list, supporting `"Rivo"`, `"Hey Rivo"`, `"OK Rivo"`, `"ريفو"`, `"يا ريفو"`, `"هاي ريفو"`).
- **Unicode & Bilingual Punctuation Fix:** Explicitly splits on both Latin punctuation (`, . : ; ! ? -`) and Arabic punctuation (`،` U+060C, `؟` U+061F, `؛` U+061B) — fixing the measured baseline bug where `"Rivo، افتح..."` missed wake detection.
- **Configurable Sensitivity (`strict` | `balanced` | `sensitive`):**
  - `strict`: requires explicit prefix (`"Hey Rivo"`, `"OK Rivo"`, `"يا ريفو"`) or exact `"Rivo"` followed by an imperative verb.
  - `balanced` (default): matches `"Rivo"` / `"Hey Rivo"` / `"ريفو"` / `"يا ريفو"` plus safe phonetic variants (`revo`, `reevo`, `rivoo`) ONLY when prefixed or sentence-initial; never matches ordinary English words like `"river"` unless directly preceded by `"hey"`/`"ok"`.
  - `sensitive`: permits mid-sentence invocation (e.g., `"Hey, Rivo, open Chrome"` or `"ممكن يا ريفو تفتح..."`).
- **Low-Power Gating:** Full ASR runs only after Tier-1 adaptive VAD confirms speech energy; when hidden in the menu bar or idle outside an active session, ambient silence costs ~0% ASR CPU.

---

## 2. Multi-Signal Command Addressing Engine (`app/voice/addressing.py`)

Replaces Rivo's ungated `open` mode (which suffered a **100% false activation rate** on ambient room speech in baseline testing).

Every finalized utterance passes through `CommandAddressingEngine.evaluate(...)` which produces a transparent `AddressingDecision(addressed: bool, confidence: float, reason: str, cleaned_command: str, mode_used: str)`:

| Signal | Weight / Rule | Behavior |
|---|---|---|
| **1. Explicit Activation** (Push-to-Talk / Talk button / explicit wake match) | Deterministic `addressed = True` (`conf >= 0.95`) | Always executes (after extracting command after wake word, or opening a 4.5 s command capture window if wake-only). |
| **2. Active Conversational Session Window** (`ConversationSessionManager`, default TTL `20 s`, extendable while Rivo is executing/speaking) | Enables follow-ups WITHOUT repeating `"Rivo"` | Example: `"Rivo, open Chrome"` → Rivo responds → user says `"Search for React courses"` → `"Open the second result"`. |
| **3. Speaker Continuity & Optional Identity Gate** | Evaluated inside active session | If diarization detects a **speaker switch** during an active session (another person starts talking near the mic) OR opt-in speaker verification rejects the voice, the follow-up is **NOT** automatically treated as an authorized user command (requires wake word / authorized voice). |
| **4. Linguistic Addressing & Ambient Speech Classifier** | Scored when in `active_session` or `always_on_addressed` mode | Boosts imperatives, desktop/browser/file verbs (English + Egyptian Arabic: `open`, `search`, `click`, `organize`, `create`, `scroll`, `افتح`, `دور`, `اعمل`, `رتب`, `اقفل`, `شوف`), second-person assistant queries (`can you`, `what is`, `ممكن`), and contextual anaphora (`open the first result`, `now do that`, `كمل`, `اعمل ده`). Penalizes third-person social/media chatter (`breaking news`, `did you watch`, `he said`, `she told me`, `let's eat`, `pass me the`). |
| **5. Fail-Closed Ambiguity Policy** | Below threshold (`< 0.55` in active session, `< 0.78` outside wake) | Returns `addressed = False` (`reason = "ambient_or_ambiguous"`) — **silently ignored**, zero unintended actions, zero noisy spoken interruptions. |

### Three Clear User-Selectable Voice Interaction Modes
1. **`Wake + Follow-Up Session` (Recommended Default):** Requires `"Rivo"` / `"Hey Rivo"` / `"يا ريفو"` to start a conversation, then automatically stays attentive for natural follow-ups (`20 s` rolling window) without repeating `"Rivo"`, dropping back to wake-word mode when the conversation goes quiet or another speaker talks.
2. **`Always-On Addressed`:** Continuously listens without requiring `"Rivo"`, **still gated** by the Command Addressing Engine, speaker continuity/verification, echo rejection, and ambient-speech filter (never blindly executes room conversations).
3. **`Push-to-Talk Only`:** Microphone activates exclusively on `Ctrl+Space` or clicking **Talk**.

---

## 3. Decoupled Speaker Diarization & Optional Speaker Verification (`app/voice/speaker.py`)

Strictly separates two distinct concepts:
- **Speaker Diarization ("who spoke when")** — detects multiple speakers and speaker turns; **never** grants authorization by itself.
- **Speaker Verification ("is this the enrolled user?")** — **strictly optional**, **disabled by default**, never mandatory, never silently enrolls new voices, and **never stores raw audio recordings by default** (stores only compact L2-normalized numeric voiceprint vectors in `~/.rivo-private/voiceprints.json` with `0o600` permissions, deletable in one click).

### Lightweight Local Acoustic Engine (Zero Heavy ML Bloat, Pure Python / Native DSP)
- Extracts **40-dimensional acoustic speaker embeddings** from 16 kHz mono PCM16 voiced frames (25 ms Hamming window, 10 ms hop, pre-emphasis `0.97`):
  - **20-band Mel-frequency log-energy + DCT (13 MFCCs mean + 13 MFCCs std)** capturing vocal tract timbre.
  - **Fundamental frequency (F0 pitch) statistics** (autocorrelation median & IQR across 70–350 Hz) separating male/female/child pitch registers cleanly.
  - **Spectral centroid, spectral rolloff (85%), spectral flatness, and zero-crossing rate** means/stds capturing bright vs warm voice quality and separating speech from TV/noise.
- **Short-Clip Guard (`MIN_VOICED_SECONDS = 0.75 s`):** Adapted from OpenUltron's `voice_id.py` — short confirmations (`"yes"`, `"stop"`, `"تمام"`) return `uncertain` instead of false-rejecting the user.
- **Speaker Diarizer (`SpeakerDiarizer`):**
  - Segments audio into `1.2 s` voiced windows (`0.6 s` hop), computes cosine distance between adjacent acoustic embeddings, and clusters segments online into `Speaker 1`, `Speaker 2`, ... with speaker-change boundaries and multi-speaker overlap/count indicators (`speaker_count`, `speaker_changed`, `segments`).
  - Crucially: a speaker change does **not** confuse sentence boundaries during single-speaker pauses, and inside an active session flags `other_speaker_detected = True` when a different voice speaks!
- **Optional Speaker Verifier (`SpeakerVerifier`):**
  - Explicit user enrollment via 3 short prompted phrases → stores ONLY the mean L2-normalized embedding vector + variance + enrollment timestamp (raw PCM discarded immediately after embedding extraction).
  - Configurable cosine threshold (default `0.72` for DSP embeddings; tunable `0.55–0.90`).
  - Returns explicit tri-state `VerificationResult(status: "verified" | "rejected" | "uncertain" | "disabled", score: float | None, threshold: float)`.

---

## 4. English, Egyptian Arabic & Code-Switching (`app/voice/bilingual.py` & `app/voice/asr.py`)

### Why Hybrid ASR Is Essential on This Mac
- Apple `SFSpeechRecognizer` `en-US` is fast and on-device, but cannot transcribe Egyptian Arabic.
- Apple `ar-EG` / `ar-SA` is online-only (`on_device = false`) and mangles embedded English technical nouns (`VS Code`, `Downloads`, `React`, `PDF`).
- **Solution:** Hybrid Pluggable ASR (`app/voice/asr.py`):
  1. **Local `whisper.cpp` Metal GPU backend** (`whisper-cli` + multilingual quantized model `ggml-small-q5_1.bin` ~190 MB, optional auto-detected): transcribes mixed Egyptian Arabic + English in a single local pass using an intelligent bilingual hotword initial prompt (`"Rivo, Chrome, Safari, VS Code, Downloads, Documents, folders, PDF, GitHub, React, Python, ريفو, افتح, اعمل, رتب, استنى, خلاص وقف"`) with `-l auto`.
  2. **Automatic Fallback:** When `whisper.cpp` is not installed or user selects `en-US` fast mode, uses native on-device Apple `SFSpeechRecognizer` (or dual-locale `en-US` + `ar-EG` heuristic scoring when bilingual is selected without Whisper).
- **Code-Switch Preserving Normalizer (`app/voice/bilingual.py`):**
  - Preserves original Arabic & English script without translating.
  - Protects technical terms and app names inside Arabic clauses (`الDownloads` → `الـ Downloads`, `الproject` → `الـ project`, `VS Code`, `PDF`, `Chrome`, `Safari`, `Discord`, `React`, `Python`, `GitHub`).
  - Fixes common ASR mishearings of Rivo & tech terms in both scripts (`ريفو`, `ريڤو`, `revo`, `reevo`, `في اس كود` → `VS Code`, `داونلودز` / `الداونلودز` → `Downloads`, `كروم` → `Chrome`).
  - Detects language profile (`en`, `ar-EG`, `mixed-ar-en`) so TTS and the orchestrator maintain natural bilingual continuity without forced translation.

---

## 5. Conversational Context & End-to-End Real-Time Interruptions (`app/voice/session.py`, `app/voice/commands.py`)

### 5.1 Conversational Turn & Session Manager (`VoiceConversationSession`)
- Maintains rolling active-session state:
  - `active: bool`, `last_turn_ts`, `ttl_seconds = 20.0` (configurable), `primary_speaker_embedding`, `recent_entities` (last opened app, last browser search query, last folder/file path), `last_assistant_reply`, `interrupted_at_text`.
- Enriches contextual follow-ups (`"Open the first result"`, `"Now search for React courses"`, `"اعمل ده تاني"`) cleanly with existing `Orchestrator.conversation` memory while decaying back to idle when the session expires (never keeps an unguarded mic session open forever).

### 5.2 Structured Interruption & Barge-In Classifier (`classify_interruption`)
Replaces coarse 4-word substring `is_stop_command` with an explicit 4-way classification:
1. **`cancel`** — Pure stop/abort: `"Stop"`, `"Cancel that"`, `"Abort"`, `"خلاص وقف"`, `"وقف كل حاجة"`, `"الغاء"`, `"اسكت"`, `"بس"`.
   - Action: immediately stop TTS, cancel active audio capture, cancel `Orchestrator` task (`cancel_current_task()`), flush pending utterance queue, transition FSM → `INTERRUPTED` → `IDLE`.
2. **`pause`** — Hold/wait without discarding task: `"Wait"`, `"Hold on"`, `"Pause"`, `"استنى"`, `"استنى، don't execute that yet"`.
   - Action: stop TTS immediately + trigger `HandoffController.human_takeover()` so user has control and can resume or redirect.
3. **`correction`** — Interrupt AND replace/redirect with new instruction: `"Stop, change the plan"`, `"No, do something else"`, `"Actually wait, open Safari instead"`, `"لا، افتح Chrome بدل كده"`.
   - Action: immediately stop TTS + cancel/redirect active task + extract `replacement_instruction` (`"change the plan"` / `"open Safari instead"`) and route it cleanly as the new objective without letting the old plan continue!
4. **`none`** — Normal command that happens to contain the word `"stop"` or `"wait"` as an object (`"Stop the timer"`, `"Wait for the download to finish"`): never falsely cancelled!

### 5.3 Live Barge-In While Speaking
- Instead of pausing `rivo-speech` completely during TTS (`_on_speaking_changed(True)`), `WakeWordDaemon` switches into **`barge_in` monitor mode** (echo-guarded via `VoiceSpeaker.is_own_echo()` + elevated RMS threshold above TTS bleed):
  - Rivo's own spoken output is rejected by trigram echo filtering.
  - Clear user barge-in (`"Stop"`, `"Wait"`, `"استنى"`, `"Stop, change the plan"`, `"Hey Rivo..."`) immediately kills `say`, clears queued sentences, cancels/redirects the active task, and listens cleanly!
