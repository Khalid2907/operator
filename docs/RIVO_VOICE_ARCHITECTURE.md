# RIVO Voice Architecture

**Modules:** `app/voice/coordinator.py`, `app/voice/personality.py`, `app/voice/state_machine.py`, `app/voice/addressing.py`, `app/voice/longform.py`, `app/voice/wake.py`, `app/voice/asr.py`, `app/voice/audio_pipeline.py`, `app/voice/speaker.py`, `app/voice/bilingual.py`, `app/voice/commands.py`, `app/voice/tts.py`, `app/voice/live_mode.py`  
**Tests:** `tests/test_voice_coordinator.py`, `tests/test_voice_overhaul.py`, `tests/test_freefall_voice.py`, `tests/test_live_mode.py`, `tests/test_voice.py`, `tests/test_background_wake.py`

---

## 1. Architecture Choice: Chained Local-First Pipeline with Full-Duplex Barge-In

RIVO adopts a local-first chained pipeline coordinated by `VoiceSessionCoordinator` (ADR-009):

```text
MICROPHONE (CoreAudio)
  → ADAPTIVE VAD & PRE-ROLL (rivo-speech Swift / Freefall VAD)
  → LONG-FORM OVERLAPPING ASR (Apple Speech / warm LocalWhisper Metal GPU)
  → CHUNK RECONCILIATION (reconcile_overlap — zero truncation / zero seam duplicates)
  → ECHO REJECTION + DIARIZATION + OPT-IN SPEAKER VERIFICATION
  → ADDRESSING ENGINE (Wake word · Active Follow-Up Window · Ambient/TV Rejection)
  → VOICE SESSION COORDINATOR (Generation Fencing · Barge-In · Approval Revision)
  → ORCHESTRATOR & TOOLS
  → VOICE PERSONALITY (Milestone-Only Narration · Tone/Verbosity)
  → BILINGUAL TTS (VoiceSpeaker: English + Arabic voices, instant stop on barge-in)
```

Why chained local-first over mandatory cloud Realtime API:
- Zero ongoing API cost and zero raw audio leaving the Mac by default.
- Deterministic tool authorization and digest-bound approval previews stay under local Python policy enforcement.
- Works offline with English, Egyptian Arabic (`ar-EG`), and Arabic-English code-switching.

---

## 2. Explicit State Machine & Generation Fencing

`VoiceStateMachine` (`app/voice/state_machine.py`) enforces 11 explicit thread-safe states:
`idle → wake_word_detected → listening → speech_detected → transcribing → finalizing → understanding → executing → speaking` plus `interrupted` and `error`.

Every listening turn and barge-in increments a monotonic `generation` counter in `VoiceSessionCoordinator`:
- Interim partials (`feed_partial`) update UI state only and **never** execute actions.
- Incomplete transcripts (`is_complete=False`) are rejected (`incomplete_ignored`).
- Stale completions from a superseded generation (after barge-in) are dropped (`stale_rejected`).

---

## 3. Long Commands, Bilingual Support & Speaker Intelligence

- **Long-form capture:** `longform.reconcile_overlap` and `VoiceSessionCoordinator.feed_chunk` stitch multi-window audio chunks (25 s windows, 3 s overlap) without losing words at pauses or duplicating overlap seams.
- **Speaker & Addressing Intelligence (`app/voice/addressing.py`, `app/voice/speaker.py`):**
  - Separates speaker diarization ("did another speaker chime in?") from optional opt-in speaker verification (compact numeric embeddings in `~/.rivo-private/voiceprints.json`; zero raw audio retained on disk).
  - Fails CLOSED on TV/media broadcasts, background chatter, and non-enrolled speakers.
  - Supports natural multi-turn follow-ups inside a configurable TTL window (`VoiceConversationSession`) without repeating `"Rivo"`.

---

## 4. Voice Personality & Milestone-Only Narration

`VoicePersonality` (`app/voice/personality.py`, persisted 0600 in `~/.rivo-private/voice_personality.json`) configures `tone`, `verbosity` (`minimal`/`balanced`/`detailed`), `progress_style` (`milestones`/`summary_only`/`silent`), `speaking_rate_wpm`, and bilingual voices independently of the reasoning model:
- Low-level UI events (`click_on_screen`, `type_text`, `scroll`, `press_key`, `capture_screen`, etc.) are **strictly silent**.
- Only user-relevant milestones speak: plan ready, halfway progress, first recovery, approval preview prompt, and final summary.

---

## 5. Voice Approval & Revision Without Restarting

When an approval preview is active (`set_pending_approval`), `VoiceSessionCoordinator` routes spoken utterances directly against the pending preview:
- **Revision** (`"make it shorter"`, `"mention tomorrow"`, `"خليه اقصر"`): immediately invalidates the old approval digest, invokes `on_revise` (e.g., `gmail_update_draft`), displays the updated preview with a new digest, and waits for fresh explicit approval.
- **Explicit Approval** (`"yes, send it"`, `"تمام ابعته"`): approves only against the current digest.
- **Explicit Denial** (`"no"`, `"cancel"`, `"بلاش"`): aborts cleanly without side effects.
- **Ambiguous speech:** fails closed and keeps waiting.
