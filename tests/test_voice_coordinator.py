"""Phase 5 tests: VoiceSessionCoordinator, VoicePersonality, barge-in, longform, approval revision."""

from __future__ import annotations

import stat
from pathlib import Path
from typing import Any

from app.computer.handoff import HandoffController
from app.voice.coordinator import VoiceSessionCoordinator
from app.voice.personality import VoicePersonality, VoicePersonalityStore


class _FakeSpeaker:
    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.stopped = 0
        self.voice = "Samantha"
        self.arabic_voice = "Majed"
        self.rate_wpm = 195
        self.enabled = True

    def speak(self, text: str) -> None:
        self.spoken.append(text)

    def stop(self) -> None:
        self.stopped += 1

    def is_likely_echo(self, text: str) -> bool:
        return text.strip().lower() == "draft ready for sara"


def test_barge_in_cancels_tts_and_rejects_stale_generation() -> None:
    cancelled: list[str] = []
    speaker = _FakeSpeaker()
    handoff = HandoffController()
    coord = VoiceSessionCoordinator(
        handoff=handoff,
        speaker=speaker,
        personality=VoicePersonality(speak_replies=True),
        run_goal=lambda g: f"ran:{g}",
        cancel_agent=cancelled.append,
    )
    old_gen = coord.begin_listening()
    assert coord.feed_partial("Rivo open", generation=old_gen) is True

    # User interrupts mid-speech / mid-TTS!
    new_gen = coord.handle_barge_in("user_interrupted")
    assert new_gen > old_gen
    assert speaker.stopped >= 1
    assert cancelled == ["user_interrupted"]

    # Stale callback from old_gen MUST be rejected
    stale = coord.finalize_utterance("Rivo open Safari", generation=old_gen)
    assert stale.action == "stale_rejected"

    # Incomplete transcript on new_gen MUST NOT execute
    inc = coord.finalize_utterance("Rivo open", generation=new_gen, is_complete=False)
    assert inc.action == "incomplete_ignored"

    # Complete utterance on new_gen executes cleanly
    ok = coord.finalize_utterance("Hey Rivo, open Finder", generation=new_gen, is_complete=True)
    assert ok.action == "executed"
    assert ok.response == "ran:open Finder"


def test_long_command_chunk_merge_and_bilingual_code_switch() -> None:
    goals: list[str] = []
    coord = VoiceSessionCoordinator(run_goal=lambda g: (goals.append(g) or "Done"))
    gen = coord.begin_listening()
    coord.feed_chunk("Hey Rivo, inspect the nova branding folder and check the logo files", generation=gen)
    coord.feed_chunk("check the logo files then draft an update email for Sara in Arabic", generation=gen)
    out = coord.finalize_utterance("", generation=gen)
    assert out.action == "executed"
    # Overlap seam "check the logo files" deduplicated, nothing truncated!
    assert goals[0].count("check the logo files") == 1
    assert "draft an update email for Sara in Arabic" in goals[0]

    # Follow-up in Egyptian Arabic / code-switch during active session works without wake word
    gen2 = coord.begin_listening()
    out2 = coord.finalize_utterance("اقراه ولخصه", generation=gen2)
    assert out2.action == "executed"
    assert out2.language in {"ar", "ar-EG", "mixed"}

    # Background TV/conversation by another speaker is ignored
    gen3 = coord.begin_listening()
    ignored = coord.finalize_utterance(
        "breaking news temperatures will rise tomorrow",
        generation=gen3,
        other_speaker_detected=True,
    )
    assert ignored.action == "ignored"


def test_milestone_only_narration_never_speaks_mouse_clicks() -> None:
    p = VoicePersonality(tone="calm", verbosity="minimal", progress_style="milestones", speak_replies=True)
    # Low-level mouse clicks & keystrokes MUST be silent
    for tool in ("click_on_screen", "click_coordinates", "type_text", "scroll", "press_key", "capture_screen"):
        assert p.format_milestone({"type": "tool_call", "tool": tool}) is None
        assert p.format_milestone({"type": "tool_result", "tool": tool}) is None

    # High-level milestones DO speak concisely
    plan_line = p.format_milestone({"type": "plan_progress", "total": 4, "completed": 0})
    assert plan_line is not None and "4-step plan" in plan_line

    approval_line = p.format_milestone(
        {
            "type": "approval_required",
            "tool": "gmail_send_draft",
            "preview": {"action": "send email", "to": "sara@clientco.example", "subject": "Nova Update"},
        }
    )
    assert approval_line is not None and "sara@clientco.example" in approval_line

    # Silent mode suppresses everything
    silent = VoicePersonality(progress_style="silent")
    assert silent.format_milestone({"type": "plan_progress", "total": 4, "completed": 0}) is None
    assert silent.format_milestone({"type": "approval_required", "tool": "gmail_send_draft", "preview": {}}) is None


def test_voice_revision_invalidates_old_approval_digest_before_send() -> None:
    approved_digests: list[str] = []
    denied_count = [0]
    revised_calls: list[str] = []

    coord = VoiceSessionCoordinator()
    coord.set_pending_approval(
        tool="gmail_send_draft",
        draft_id="d_1",
        digest="digest_v1",
        preview={
            "action": "send email",
            "to": "sara@clientco.example",
            "subject": "Re: Nova Branding",
            "body": "Long initial draft...",
        },
        on_approve=lambda d: (approved_digests.append(d) or f"Sent with {d}"),
        on_deny=lambda: denied_count.__setitem__(0, denied_count[0] + 1),
        on_revise=lambda instr, prev: (
            revised_calls.append(instr) or None,
            ({**prev, "body": f"Short revised draft ({instr})"}, "digest_v2"),
        )[1],
    )

    # 1. Ambiguous utterance fails closed (never sends!)
    g1 = coord.begin_listening()
    amb = coord.finalize_utterance("hmm interesting", generation=g1)
    assert amb.action == "ignored"
    assert approved_digests == []

    # 2. Voice revision ("make it shorter and mention tomorrow") invalidates digest_v1 -> digest_v2
    g2 = coord.begin_listening()
    rev = coord.finalize_utterance("Yes, but make it shorter and mention tomorrow", generation=g2)
    assert rev.action == "approval_revised"
    assert rev.approval_digest == "digest_v2"
    assert approved_digests == []  # NEVER auto-sends on revision!
    pending = coord.pending_approval()
    assert pending is not None
    assert "digest_v1" in pending.invalidated_digests
    assert pending.digest == "digest_v2"

    # 3. Explicit Arabic/English approval sends with NEW digest_v2
    g3 = coord.begin_listening()
    app = coord.finalize_utterance("تمام ابعته", generation=g3)
    assert app.action == "approval_approved"
    assert approved_digests == ["digest_v2"]
    assert coord.pending_approval() is None

    # 4. Separate pending approval denied by voice
    coord.set_pending_approval(
        tool="gmail_send_draft",
        digest="digest_v3",
        preview={"action": "send email", "to": "x@y.com", "subject": "S", "body": "B"},
        on_approve=lambda d: approved_digests.append(d),
        on_deny=lambda: denied_count.__setitem__(0, denied_count[0] + 1),
    )
    g4 = coord.begin_listening()
    den = coord.finalize_utterance("no cancel", generation=g4)
    assert den.action == "approval_denied"
    assert denied_count[0] == 1
    assert approved_digests == ["digest_v2"]


def test_voice_personality_store_persistence_0600(tmp_path: Path) -> None:
    store = VoicePersonalityStore.for_vault(tmp_path)
    saved = store.save(
        VoicePersonality(
            tone="professional",
            verbosity="minimal",
            progress_style="summary_only",
            speaking_rate_wpm=210,
            language_mode="bilingual",
            speak_replies=True,
        )
    )
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    reloaded = store.load()
    assert reloaded == saved
