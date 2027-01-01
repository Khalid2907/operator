"""Comprehensive Voice Overhaul Test Suite (Phases 3-11 & Acceptance Tests 1-7).

Tests adaptive VAD, pre/post-roll ring buffering, long-form overlapping chunk stitching,
11-state voice FSM, wake-word & command addressing, local speaker diarization,
opt-in speaker verification, English/Egyptian Arabic code-switching, real-time
interruptions/corrections, reliability edge cases, and desktop UI integration.
"""

from __future__ import annotations

import array
import math
import os
import subprocess
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("RIVO_DISABLE_WAKE_AUTOSTART", "1")

import pytest
from PySide6.QtWidgets import QApplication

from app.voice.addressing import CommandAddressingEngine, VoiceConversationSession
from app.voice.asr import HybridASREngine, WhisperCppBackend
from app.voice.audio_pipeline import (
    CANONICAL_SAMPLE_RATE,
    AdaptiveVAD,
    AudioFrame,
    AudioRingBuffer,
    VADConfig,
    read_wav_pcm16,
    resample_pcm16_mono,
    rms_dbfs,
)
from app.voice.bilingual import (
    clean_asr_transcript,
    detect_language_profile,
    is_incomplete_clause,
    normalize_bilingual_transcript,
)
from app.voice.commands import (
    classify_interruption,
    detect_handoff_command,
    is_stop_command,
)
from app.voice.longform import (
    ChunkTranscript,
    LongFormTranscriber,
    merge_chunk_transcripts,
    reconcile_overlap,
    split_pcm_overlapping_windows,
)
from app.voice.speaker import SpeakerDiarizer, SpeakerVerifier
from app.voice.state_machine import ALL_VOICE_STATES, VoiceStateMachine
from app.voice.wake import extract_wake_command


def _tone_pcm(
    seconds: float,
    *,
    freq_hz: float = 180.0,
    amp: float = 0.28,
    mod_hz: float = 4.5,
    sr: int = CANONICAL_SAMPLE_RATE,
) -> bytes:
    """Generate speech-like harmonic formant signal with syllabic amplitude modulation."""
    n = int(seconds * sr)
    buf = array.array("h", [0] * n)
    for i in range(n):
        t = i / float(sr)
        env = 0.55 + 0.45 * math.sin(2.0 * math.pi * mod_hz * t)
        sig = (
            0.55 * math.sin(2.0 * math.pi * freq_hz * t)
            + 0.28 * math.sin(2.0 * math.pi * (freq_hz * 2.0) * t)
            + 0.17 * math.sin(2.0 * math.pi * (freq_hz * 3.0) * t)
        )
        val = int(max(-1.0, min(1.0, sig * env * amp)) * 32767.0)
        buf[i] = val
    return buf.tobytes()


def _silence_pcm(seconds: float, *, sr: int = CANONICAL_SAMPLE_RATE) -> bytes:
    return b"\x00\x00" * int(seconds * sr)


def _steady_noise_pcm(seconds: float, *, amp: float = 0.025, sr: int = CANONICAL_SAMPLE_RATE) -> bytes:
    """Steady low-variance room hum (~-35 dBFS) that traps fixed-threshold VADs."""
    n = int(seconds * sr)
    buf = array.array("h", [0] * n)
    for i in range(n):
        t = i / float(sr)
        sig = amp * (0.65 * math.sin(2.0 * math.pi * 120.0 * t) + 0.35 * math.sin(2.0 * math.pi * 317.0 * t))
        buf[i] = max(-32768, min(32767, int(sig * 32767.0)))
    return buf.tobytes()


def _mix_pcm(a: bytes, b: bytes) -> bytes:
    sa = array.array("h")
    sb = array.array("h")
    sa.frombytes(a)
    sb.frombytes(b)
    n = min(len(sa), len(sb))
    out = array.array("h", [max(-32768, min(32767, sa[i] + sb[i])) for i in range(n)])
    return out.tobytes()


# --- 1. Adaptive VAD, Ring Buffer & Long-Command Capture (Acceptance Test 1) ---


def test_adaptive_vad_captures_long_command_with_natural_pauses_and_clause_extension() -> None:
    cfg = VADConfig(silence_endpoint_s=2.0, clause_extension_s=1.2, max_command_seconds=180.0, pre_roll_ms=400, post_roll_ms=200)
    vad = AdaptiveVAD(cfg)

    # 3 clauses separated by 1.4s and 2.5s mid-clause thinking pauses, followed by 2.4s final silence
    stream = (
        _silence_pcm(0.6)
        + _tone_pcm(3.0)
        + _silence_pcm(1.4)  # natural breath pause (< 2.0s)
        + _tone_pcm(3.5)
        + _silence_pcm(2.5)  # mid-clause pause while partial ends in "and" (< 3.2s)
        + _tone_pcm(3.0)
        + _silence_pcm(2.5)
    )

    chunk_bytes = 640  # 20 ms @ 16 kHz PCM16
    ended = []
    for idx, off in enumerate(range(0, len(stream), chunk_bytes)):
        t_s = (idx * 20) / 1000.0
        if 7.5 <= t_s <= 11.5:
            vad.set_context_hints(partial_text="create separate folders for documents, images, and")
        elif t_s > 11.5:
            vad.set_context_hints(partial_text="verify everything was moved correctly and give me a summary.")
        for ev in vad.feed(stream[off : off + chunk_bytes]):
            if ev.kind == "speech_end":
                ended.append(ev)

    assert len(ended) == 1, f"Expected 1 complete unsplit utterance, got {len(ended)}"
    captured_s = len(ended[0].pcm16) / (CANONICAL_SAMPLE_RATE * 2)
    assert captured_s >= 13.0, f"Long command truncated prematurely ({captured_s:.2f}s)"


def test_adaptive_vad_steady_noise_escape_closes_cleanly() -> None:
    cfg = VADConfig(silence_endpoint_s=2.0, noise_escape_ms=800, noise_escape_db=10.0, noise_steady_db=6.0)
    vad = AdaptiveVAD(cfg)

    # 1.2s ambient hum (floor adapts), 2.5s loud speech over hum, then 2.5s steady hum
    bg = _steady_noise_pcm(6.5, amp=0.025)
    speech = _silence_pcm(1.2) + _tone_pcm(2.5, amp=0.45) + _silence_pcm(2.8)
    mixed = _mix_pcm(bg, speech)

    escaped = False
    ended = []
    for off in range(0, len(mixed), 640):
        for ev in vad.feed(mixed[off : off + 640]):
            if ev.kind == "noise_escaped":
                escaped = True
            elif ev.kind == "speech_end":
                ended.append(ev)

    assert len(ended) == 1
    assert escaped or ended[0].reason.startswith("silence>=")


def test_ring_buffer_tracks_sequence_gaps_and_overflow_backpressure() -> None:
    rb = AudioRingBuffer(max_seconds=0.5, pre_roll_ms=100)
    chunk = b"\x01\x00" * 1600  # 100 ms
    rb.push_pre_roll(AudioFrame(seq=0, timestamp_s=0.1, pcm16=chunk))
    rb.activate_with_pre_roll()
    rb.push_active(AudioFrame(seq=1, timestamp_s=0.2, pcm16=chunk))
    rb.push_active(AudioFrame(seq=4, timestamp_s=0.5, pcm16=chunk))  # gap of 2 (seq 2, 3)
    assert rb.sequence_gaps == 2

    evicted_any = False
    for s in range(5, 14):
        if rb.push_active(AudioFrame(seq=s, timestamp_s=s * 0.1, pcm16=chunk)):
            evicted_any = True
    assert evicted_any is True
    assert rb.overflow_evictions > 0
    assert rb.active_duration_s <= 0.501


def test_resample_48k_stereo_to_16k_mono() -> None:
    # 0.25s stereo 48 kHz -> 16 kHz mono (4000 samples = 8000 bytes)
    stereo_48k = array.array("h", [1000, 1000] * 12000).tobytes()
    out = resample_pcm16_mono(stereo_48k, src_rate=48000, dst_rate=16000, src_channels=2)
    assert len(out) == 4000 * 2
    assert rms_dbfs(out) > -35.0


# --- 2. Long-Form Overlapping Windowing & Transcript Reconciliation ---


def test_longform_overlap_reconciliation_no_loss_no_duplication() -> None:
    c1 = "Rivo, open my Downloads folder, inspect the files, create separate folders for documents, images,"
    c2 = "separate folders for documents, images, videos, and archives, then organize the files into the appropriate folders."
    c3 = "into the appropriate folders. After that, verify that everything was moved correctly and give me a summary."

    merged = merge_chunk_transcripts(
        [
            ChunkTranscript(seq=0, start_s=0.0, end_s=25.0, text=c1),
            ChunkTranscript(seq=1, start_s=22.0, end_s=47.0, text=c2),
            ChunkTranscript(seq=2, start_s=44.0, end_s=62.0, text=c3),
        ]
    )
    assert merged.count("separate folders") == 1
    assert merged.count("appropriate folders") == 1
    assert "open my Downloads folder" in merged
    assert "give me a summary" in merged

    # Bilingual Arabic + English overlap seam
    ar1 = "ريفو، افتح الـ Downloads folder واعمل folders للصور"
    ar2 = "واعمل folders للصور والـ documents وبعدين قولي الملخص"
    merged_ar = reconcile_overlap(ar1, ar2)
    assert merged_ar.count("folders") == 1
    assert "ريفو" in merged_ar and "documents" in merged_ar and "الملخص" in merged_ar


def test_longform_transcriber_lifecycle_and_cancellation() -> None:
    class FakeBackend:
        name = "fake-asr"

        def __init__(self) -> None:
            self.calls = 0

        def transcribe_pcm(self, pcm16: bytes, sample_rate: int = 16000, *, language_mode="bilingual", prompt=""):
            self.calls += 1
            if self.calls == 1:
                return "Rivo open my Downloads folder and inspect the files", "en"
            return "inspect the files and give me a summary", "en"

    phases: list[str] = []
    backend = FakeBackend()
    lf = LongFormTranscriber(backend, chunk_seconds=10.0, overlap_seconds=2.0, on_phase=lambda p, _d: phases.append(p))
    pcm_16s = _tone_pcm(16.0)
    wins = split_pcm_overlapping_windows(pcm_16s, chunk_seconds=10.0, overlap_seconds=2.0)
    assert len(wins) == 2

    res = lf.transcribe(pcm_16s)
    assert res.status == "final"
    assert res.text == "Rivo open my Downloads folder and inspect the files and give me a summary"
    assert "transcribing" in phases and "more_audio" in phases and "finalizing" in phases and "transcript_complete" in phases

    # Cancelled mid-transcription returns incomplete
    cancelled = lf.transcribe(pcm_16s, is_cancelled=lambda: True)
    assert cancelled.status == "incomplete" and cancelled.error == "cancelled"


# --- 3. Wake Word, Addressing & Active Session (Acceptance Tests 2, 3, 4, 7) ---


def test_wake_word_and_addressing_acceptance_scenarios() -> None:
    session = VoiceConversationSession(ttl_seconds=20.0)
    engine = CommandAddressingEngine(session, mode="wake_session", wake_sensitivity="balanced")

    # Acceptance Test 2: Background conversation near mic -> IGNORED
    for bg in (
        "Did you finish the project report for tomorrow?",
        "Yeah I think we should eat pizza tonight after dinner.",
        "Breaking news from the weather desk, temperatures will rise this week.",
        "We walked along the river yesterday afternoon.",
    ):
        wm = extract_wake_command(bg)
        assert wm is None
        dec = engine.evaluate(bg, wake_matched=False, now=100.0)
        assert dec.addressed is False, f"Background speech falsely triggered: {bg}"

    # Acceptance Test 3: Direct wake interaction -> EXECUTED
    direct = "Rivo, open Chrome and search for AI engineering resources."
    wm = extract_wake_command(direct)
    assert wm is not None and wm.command.startswith("open Chrome")
    dec = engine.evaluate(direct, wake_matched=True, wake_command=wm.command, speaker_embedding=[1.0, 0.0, 0.0], now=105.0)
    assert dec.addressed is True and dec.source == "wake_word"

    # Acceptance Test 4: Follow-up WITHOUT repeating wake word during active session -> EXECUTED
    session.record_assistant_reply("Chrome is open with AI engineering search results.", now=108.0)
    fu = engine.evaluate("Open the first result.", wake_matched=False, speaker_embedding=[0.98, 0.1, 0.0], now=112.0)
    assert fu.addressed is True and fu.source == "active_session"

    # Acceptance Test 7: ANOTHER speaker speaks during active session -> IGNORED
    other = engine.evaluate("Open Settings right now.", wake_matched=False, speaker_embedding=[0.0, 1.0, 0.0], now=115.0)
    assert other.addressed is False and "different_speaker" in other.reason

    # Ambient chatter even from same speaker inside session -> IGNORED
    amb = engine.evaluate("Yeah I think we should eat dinner soon.", wake_matched=False, speaker_embedding=[0.99, 0.05, 0.0], now=116.0)
    assert amb.addressed is False

    # After TTL expires -> follow-up requires wake word again
    expired = engine.evaluate("Open the second result.", wake_matched=False, speaker_embedding=[1.0, 0.0, 0.0], now=145.0)
    assert expired.addressed is False


def test_bilingual_wake_and_code_switching_acceptance_test_5() -> None:
    mixed = "Rivo، افتح الDownloads folder واعمل folders للصور والdocuments."
    wm = extract_wake_command(mixed)
    assert wm is not None, "Arabic comma (،) after Rivo must match wake word!"
    assert "Downloads" in wm.command and "folders" in wm.command and "documents" in wm.command
    assert "افتح" in wm.command and "للصور" in wm.command
    assert detect_language_profile(wm.command) == "mixed-ar-en"

    # Tech term protection inside Egyptian Arabic
    norm = normalize_bilingual_transcript("[BLANK_AUDIO] ريفو افتح في اس كود وروح على البروجكت بتاعنا (2026)")
    assert "VS Code" in norm and "project" in norm and "(2026)" in norm and "BLANK_AUDIO" not in norm
    assert clean_asr_transcript("(coughing) [Silence] ♪") == ""
    assert is_incomplete_clause("افتح التحميلات وبعدين") is True


# --- 4. Speaker Diarization & Optional Opt-In Speaker Verification ---


def test_speaker_diarization_separates_two_distinct_voices() -> None:
    # Distinct fundamental frequencies & harmonic profiles: Speaker A (215 Hz) vs Speaker B (105 Hz)
    spk_a = _tone_pcm(2.6, freq_hz=215.0, amp=0.35, mod_hz=4.0)
    spk_b = _tone_pcm(2.6, freq_hz=105.0, amp=0.35, mod_hz=3.0)
    diar = SpeakerDiarizer()

    single = diar.diarize(spk_a)
    assert single.speaker_count == 1 and single.multi_speaker_detected is False

    two = diar.diarize(spk_a + _silence_pcm(0.4) + spk_b)
    assert two.speaker_count >= 2
    assert two.multi_speaker_detected is True
    assert two.speaker_changed is True


def test_optional_speaker_verification_enrollment_and_privacy(tmp_path: Path) -> None:
    vp_path = tmp_path / "voiceprints.json"
    verifier = SpeakerVerifier(vp_path, enabled=False, threshold=0.72)
    assert verifier.verify(_tone_pcm(2.0, freq_hz=210.0)).status == "disabled"

    # Explicitly enroll Speaker A (210 Hz); ensure NO raw audio is saved
    enroll_clips = [_tone_pcm(2.0, freq_hz=210.0, amp=0.32), _tone_pcm(2.0, freq_hz=215.0, amp=0.28)]
    summary = verifier.enroll_from_pcm_clips(enroll_clips)
    assert summary["enrolled"] is True and summary["stores_raw_audio"] is False
    assert vp_path.exists() and vp_path.stat().st_size < 4096

    verifier.configure(enabled=True)
    # Matching speaker verifies
    same = verifier.verify(_tone_pcm(2.0, freq_hz=212.0, amp=0.30))
    assert same.status == "verified" and same.allowed is True

    # Distinct speaker (100 Hz) rejected
    other = verifier.verify(_tone_pcm(2.0, freq_hz=100.0, amp=0.30))
    assert other.status == "rejected" and other.allowed is False

    # Short confirmation clip (< 0.75s) returns uncertain (never false-rejects "yes"/"stop")
    short = verifier.verify(_tone_pcm(0.35, freq_hz=100.0, amp=0.30))
    assert short.status == "uncertain" and short.allowed is True

    assert verifier.delete_enrollment() is True
    assert verifier.is_enrolled is False


# --- 5. Bilingual Interruptions, Corrections & State Machine (Acceptance Test 6) ---


def test_bilingual_interruption_classification_acceptance_test_6() -> None:
    assert classify_interruption("Stop.").kind == "cancel"
    assert classify_interruption("Cancel that.").kind == "cancel"
    assert classify_interruption("خلاص وقف.").kind == "cancel"
    assert classify_interruption("Wait.").kind == "pause"
    assert classify_interruption("استنى.").kind == "pause"
    assert classify_interruption("استنى، don't execute that yet.").kind == "pause"

    corr1 = classify_interruption("Stop, change the plan.")
    assert corr1.kind == "correction" and corr1.replacement_command == "change the plan."

    corr2 = classify_interruption("No, do something else.")
    assert corr2.kind == "correction" and corr2.replacement_command == "do something else."

    # Must NEVER falsely intercept normal commands containing stop/wait
    assert classify_interruption("Stop the timer in ten minutes.").kind == "none"
    assert classify_interruption("Wait for the file to finish downloading.").kind == "none"
    assert is_stop_command("Stop the timer in ten minutes.") is False
    assert detect_handoff_command("خلاص وقف") == "cancel"


def test_voice_state_machine_11_states_fencing_and_dedupe() -> None:
    fsm = VoiceStateMachine()
    assert len(ALL_VOICE_STATES) == 11
    assert fsm.claim_mic("wake") is True
    assert fsm.claim_mic("ptt") is False  # prevents simultaneous mic sessions!
    gen = fsm.force_claim_mic("ptt")
    assert fsm.mic_owner == "ptt" and fsm.is_current(gen)

    assert fsm.transition("listening", "PTT", expected_generation=gen) is not None
    assert fsm.transition("speech_detected", "VAD", expected_generation=gen) is not None
    assert fsm.transition("transcribing", "ASR", expected_generation=gen) is not None
    assert fsm.transition("finalizing", "End", expected_generation=gen) is not None
    assert fsm.transition("understanding", "Plan", expected_generation=gen) is not None
    assert fsm.transition("executing", "Tool", expected_generation=gen) is not None
    assert fsm.transition("speaking", "TTS", expected_generation=gen) is not None

    # Stale generation rejected
    assert fsm.transition("idle", "stale", expected_generation=gen - 1) is None

    # Interrupt bumps generation and blocks duplicate rapid finals
    ev = fsm.interrupt("User said stop")
    assert ev.new_state == "interrupted" and not fsm.is_current(gen)
    assert fsm.should_accept_final("open Safari") is True
    assert fsm.should_accept_final("open Safari") is False  # duplicate blocked


# --- 6. Real Local Whisper.cpp Metal Bilingual ASR Test (runs if installed) ---


def test_real_local_whisper_cpp_transcribes_english_and_mixed_audio(tmp_path: Path) -> None:
    wb = WhisperCppBackend()
    if not wb.is_available():
        pytest.skip("whisper-cli or GGML model not installed")

    aiff = tmp_path / "cmd.aiff"
    wav = tmp_path / "cmd.wav"
    subprocess.run(
        ["say", "-v", "Samantha", "-o", str(aiff), "Rivo, open Chrome and search for AI engineering resources."],
        check=True,
    )
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(aiff), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    pcm16, sr = read_wav_pcm16(str(wav))
    engine = HybridASREngine(whisper=wb)
    res = engine.transcribe(pcm16, sr, language_mode="bilingual")
    assert res.status == "final"
    lower = res.text.lower()
    assert "chrome" in lower and "ai engineering" in lower


# --- 7. Desktop UI Integration Test (11 Voice States & Voice Settings Controls) ---


def test_ui_voice_11_states_and_voice_settings_panel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)

    monkeypatch.setenv("RIVO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("RIVO_DB_PATH", str(tmp_path / "voice_ui.db"))
    monkeypatch.setenv("RIVO_FS_ROOTS", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)

    from app.ui.window import RivoMainWindow

    win = RivoMainWindow(show_hud=False, start_in_background=False)
    try:
        for state in ALL_VOICE_STATES:
            win._set_voice_visual_state(state, f"State={state}")
        win.voice_bar.set_speaker_context("Session active", "ready")
        assert win.voice_bar.speaker_pill.isVisibleTo(win.voice_bar) is True
        assert win.voice_bar.stop_listening_btn.accessibleName() == "Stop Listening"
        assert not win.voice_bar.stop_listening_btn.icon().isNull()
        win.voice_bar.stop_listening_btn.click()
        assert win._mic_disabled_by_user is True
        assert win.voice_bar.stop_listening_btn.accessibleName() == "Mic Off"
        win._on_live_utterance("ignore this while microphone is disabled")
        assert win.prompt_input.text() == ""

        # Open Settings -> Voice (index 2) and confirm real configurable controls exist
        win._navigate_to(5)
        win.settings_view.open_section(2)
        app.processEvents()
        assert win.settings_view.silence_spin.value() >= 1.8
        assert win.settings_view.max_cmd_spin.value() >= 120
        assert win.settings_view.speaker_verify_cb.isChecked() is False
    finally:
        win._force_quit = True
        win.close()
        app.processEvents()
