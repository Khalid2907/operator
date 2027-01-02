"""Unified VoiceSessionCoordinator for natural, interruptible, bilingual voice interaction.

Coordinates:
- Single active generation fencing via VoiceStateMachine (drops stale callbacks/completions)
- Multi-chunk long-form transcript reconciliation (reconcile_overlap; never executes partials)
- Wake word, bilingual English/Egyptian-Arabic addressing, and ambient/other-speaker rejection
- Instant barge-in cancellation of both TTS playback and in-flight agent execution
- Milestone-only spoken progress narration via VoicePersonality (never narrates mouse clicks)
- Active pending-approval voice workflow: explicit approve, explicit deny/cancel, and
  natural voice revision ("make it shorter", "add tomorrow's deadline") that invalidates the
  stale approval digest, updates the draft, re-previews, and waits for fresh explicit approval.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from app.computer.handoff import HandoffController
from app.voice.addressing import (
    AddressingDecision,
    CommandAddressingEngine,
    VoiceConversationSession,
)
from app.voice.bilingual import detect_language_profile, normalize_bilingual_transcript
from app.voice.commands import classify_interruption, parse_voice_approval_intent
from app.voice.longform import reconcile_overlap
from app.voice.personality import VoicePersonality, VoicePersonalityStore
from app.voice.semantic_vad import is_backchannel_filler, parse_navigation_mode_voice
from app.voice.speaker import VerificationResult
from app.voice.state_machine import VoiceStateMachine
from app.voice.wake import extract_wake_command, is_trivial_noise

TurnAction = Literal[
    "executed",
    "approval_approved",
    "approval_task_approved",
    "approval_denied",
    "approval_revised",
    "barge_in_cancelled",
    "paused",
    "redirected",
    "mode_switched",
    "ignored",
    "stale_rejected",
    "incomplete_ignored",
]

# Explicit approval confirmations for consequential actions like sending a message or email.
_EXPLICIT_SEND_APPROVE_RE = re.compile(
    r"^\s*(?:yes|yeah|yep|yup|ok|okay|sure|approve|approved|allow|confirm|send(?:\s+it)?|"
    r"go\s+ahead(?:\s+and\s+(?:send|do)(?:\s+it)?)?|"
    r"looks\s+good(?:\s*,?\s*send(?:\s+it)?)?|proceed|do\s+it|click(?:\s+it)?|run(?:\s+it)?|"
    r"ابعت|ابعته|ابعتها|ارسله|ارسلها|موافق|ايوه|ايوا|اه|ايوه\s+ابعته|تمام|تمام\s+ابعته|ماشي|ماشي\s+ابعته|نعم|يلا|نفذ)\s*[.!?؟]*$",
    re.IGNORECASE,
)

# Explicit revision cues when reviewing a draft/approval preview.
_REVISION_HINT_RE = re.compile(
    r"\b(?:make\s+it|change|edit|revise|update|rewrite|shorten|shorter|longer|formal|casual|"
    r"friendlier|warmer|add|mention|include|remove|replace|tone|instead|also\s+say|tell\s+(?:her|him|them)|"
    r"خليه|خليها|غير|عدل|زود|اضف|ضيف|شيل|احذف|اقصر|اطول|رسمي|ودي)\b",
    re.IGNORECASE,
)


@dataclass
class PendingApprovalSession:
    tool: str
    digest: str
    preview: dict[str, Any]
    draft_id: str = ""
    allow_task_trust: bool = False
    status: Literal["pending", "approved", "denied"] = "pending"
    revision_count: int = 0
    invalidated_digests: list[str] = field(default_factory=list)
    on_approve: Callable[[str], Any] | None = None
    on_approve_task: Callable[[str], Any] | None = None
    on_deny: Callable[[], Any] | None = None
    on_revise: Callable[[str, dict[str, Any]], tuple[dict[str, Any], str]] | None = None


@dataclass
class VoiceTurnOutcome:
    action: TurnAction
    generation: int
    transcript: str
    language: str = "en"
    reason: str = ""
    response: str = ""
    spoken_text: str = ""
    approval_digest: str = ""
    preview: dict[str, Any] = field(default_factory=dict)
    decision: AddressingDecision | None = None


class VoiceSessionCoordinator:
    """Single source of truth for voice turn lifecycle, barge-in, narration, and draft revision."""

    def __init__(
        self,
        *,
        fsm: VoiceStateMachine | None = None,
        addressing: CommandAddressingEngine | None = None,
        handoff: HandoffController | None = None,
        personality: VoicePersonality | None = None,
        personality_store: VoicePersonalityStore | None = None,
        speaker: Any = None,
        run_goal: Callable[[str], str] | None = None,
        cancel_agent: Callable[[str], None] | None = None,
        on_narration: Callable[[str], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.fsm = fsm or VoiceStateMachine()
        self.addressing = addressing or CommandAddressingEngine(VoiceConversationSession())
        self.handoff = handoff
        self.personality_store = personality_store
        self.personality = personality or (
            personality_store.load() if personality_store is not None else VoicePersonality()
        )
        self.speaker = speaker
        self.run_goal = run_goal
        self.cancel_agent = cancel_agent
        self.on_narration = on_narration

        self._active_generation: int = self.fsm.generation
        self._partial_chunks: dict[int, list[str]] = {}
        self._pending_approval: PendingApprovalSession | None = None
        self.narrated_messages: list[str] = []

    # ── Personality management ────────────────────────────────────────────

    def update_personality(self, personality: VoicePersonality) -> VoicePersonality:
        with self._lock:
            self.personality = personality
            if self.personality_store is not None:
                self.personality_store.save(personality)
            if self.speaker is not None:
                try:
                    self.speaker.voice = personality.english_voice
                    self.speaker.arabic_voice = personality.arabic_voice
                    self.speaker.rate_wpm = personality.speaking_rate_wpm
                    self.speaker.enabled = personality.speak_replies
                except Exception:
                    pass
            return personality

    # ── Generation & Listening Turn Lifecycle ─────────────────────────────

    def begin_listening(self, *, reason: str = "mic_open") -> int:
        with self._lock:
            self._stop_tts_locked()
            gen = self.fsm.next_generation()
            self._active_generation = gen
            self._partial_chunks[gen] = []
            self.fsm.transition("listening", reason)
            return gen

    def feed_partial(self, text: str, *, generation: int) -> bool:
        """Record an interim ASR partial. Never executes actions on incomplete speech."""
        with self._lock:
            if generation != self._active_generation:
                return False
            if self.fsm.state in {"listening", "wake_word_detected"}:
                self.fsm.transition("speech_detected", "partial_speech")
            elif self.fsm.state == "speech_detected":
                self.fsm.transition("transcribing", "streaming_partial")
            return True

    def feed_chunk(self, text: str, *, generation: int) -> bool:
        """Append a finalized audio window chunk for long-form multi-chunk merging."""
        with self._lock:
            if generation != self._active_generation:
                return False
            clean = (text or "").strip()
            if clean:
                self._partial_chunks.setdefault(generation, []).append(clean)
            if self.fsm.state in {"listening", "speech_detected"}:
                self.fsm.transition("transcribing", "chunk_received")
            return True

    def merge_chunks(self, chunks: list[str]) -> str:
        """Merge overlapping multi-chunk transcripts without truncation or seam duplication."""
        merged = ""
        for piece in chunks:
            clean = (piece or "").strip()
            if not clean:
                continue
            merged = reconcile_overlap(merged, clean) if merged else clean
        return normalize_bilingual_transcript(merged)

    # ── Barge-In & Interruption ───────────────────────────────────────────

    def handle_barge_in(self, reason: str = "user_barge_in") -> int:
        """Immediately halt TTS + in-flight agent run and fence off stale generations."""
        with self._lock:
            self._stop_tts_locked()
            gen = self.fsm.next_generation()
            self._active_generation = gen
            self._partial_chunks[gen] = []
            self.fsm.transition("interrupted", reason)
        if self.cancel_agent is not None:
            try:
                self.cancel_agent(reason)
            except Exception:
                pass
        if self.handoff is not None:
            self.handoff.cancel(reason)
        with self._lock:
            self.fsm.transition("listening", "barge_in_ready")
        return gen

    # ── Pending Approval Registration & Inspection ────────────────────────

    def set_pending_approval(
        self,
        *,
        tool: str,
        preview: dict[str, Any],
        digest: str,
        draft_id: str = "",
        allow_task_trust: bool = False,
        on_approve: Callable[[str], Any] | None = None,
        on_approve_task: Callable[[str], Any] | None = None,
        on_deny: Callable[[], Any] | None = None,
        on_revise: Callable[[str, dict[str, Any]], tuple[dict[str, Any], str]] | None = None,
    ) -> PendingApprovalSession:
        session = PendingApprovalSession(
            tool=tool,
            digest=digest,
            preview=dict(preview),
            draft_id=draft_id or str(preview.get("draft_id") or ""),
            allow_task_trust=allow_task_trust,
            on_approve=on_approve,
            on_approve_task=on_approve_task,
            on_deny=on_deny,
            on_revise=on_revise,
        )
        with self._lock:
            self._pending_approval = session
            # Keep conversational follow-up window warm so the user can approve or revise naturally
            self.addressing.session.activate(user_command=f"review {tool}")
        self.handle_agent_event({"type": "approval_required", "tool": tool, "preview": preview})
        return session

    def pending_approval(self) -> PendingApprovalSession | None:
        with self._lock:
            return self._pending_approval

    def clear_pending_approval(self) -> None:
        with self._lock:
            self._pending_approval = None

    # ── Milestone Narration ───────────────────────────────────────────────

    def handle_agent_event(self, event: dict[str, Any]) -> str | None:
        """Apply milestone-only narration policy to orchestrator events."""
        line = self.personality.format_milestone(event)
        if not line:
            return None
        self._speak(line)
        return line

    def _speak(self, text: str) -> None:
        clean = (text or "").strip()
        if not clean:
            return
        with self._lock:
            self.narrated_messages.append(clean)
            if self.on_narration is not None:
                try:
                    self.on_narration(clean)
                except Exception:
                    pass
            if self.speaker is not None and self.personality.speak_replies:
                try:
                    self.fsm.transition("speaking", "narration")
                    self.speaker.speak(clean)
                except Exception:
                    pass

    def _stop_tts_locked(self) -> None:
        if self.speaker is not None:
            try:
                self.speaker.stop()
            except Exception:
                pass

    # ── Finalized Utterance Handling ──────────────────────────────────────

    def finalize_utterance(
        self,
        transcript: str = "",
        *,
        generation: int | None = None,
        chunks: list[str] | None = None,
        is_complete: bool = True,
        push_to_talk: bool = False,
        other_speaker_detected: bool = False,
        speaker_embedding: list[float] | None = None,
        verification: VerificationResult | None = None,
        now: float | None = None,
    ) -> VoiceTurnOutcome:
        """Process a finalized utterance cleanly with generation fencing and approval revision."""
        with self._lock:
            gen = self._active_generation if generation is None else generation
            if gen != self._active_generation:
                return VoiceTurnOutcome(
                    action="stale_rejected",
                    generation=gen,
                    transcript=transcript,
                    reason=f"stale_generation ({gen} != {self._active_generation})",
                )
            if not is_complete:
                return VoiceTurnOutcome(
                    action="incomplete_ignored",
                    generation=gen,
                    transcript=transcript,
                    reason="incomplete_transcript_never_executed",
                )
            queued = list(self._partial_chunks.pop(gen, []))
            if chunks:
                queued = list(chunks)
            if transcript.strip():
                queued.append(transcript.strip())
            merged = self.merge_chunks(queued)

        lang = detect_language_profile(merged)
        if not merged or is_trivial_noise(merged):
            self.fsm.transition("idle", "empty_or_noise")
            return VoiceTurnOutcome(
                action="ignored",
                generation=gen,
                transcript=merged,
                language=lang,
                reason="trivial_noise_or_empty",
            )

        # Reject TTS echo if speaker reports it
        if self.speaker is not None and hasattr(self.speaker, "is_likely_echo"):
            try:
                if self.speaker.is_likely_echo(merged):
                    return VoiceTurnOutcome(
                        action="ignored",
                        generation=gen,
                        transcript=merged,
                        language=lang,
                        reason="tts_echo_rejected",
                    )
            except Exception:
                pass

        self.fsm.transition("finalizing", "transcript_finalized")

        # 1. If an approval preview is active, route approve / deny / revise first!
        pending = self.pending_approval()
        if pending is not None and pending.status == "pending":
            return self._handle_pending_approval_utterance(pending, merged, generation=gen, language=lang)

        # 2. Check wake word + multi-signal addressing
        wake = extract_wake_command(merged, sensitivity=self.addressing.wake_sensitivity)
        wake_matched = wake is not None
        wake_cmd = wake.command if wake is not None else ""

        decision = self.addressing.evaluate(
            merged,
            wake_matched=wake_matched,
            wake_command=wake_cmd,
            push_to_talk=push_to_talk,
            other_speaker_detected=other_speaker_detected,
            speaker_embedding=speaker_embedding,
            verification=verification,
            now=now,
        )
        if not decision.addressed:
            self.fsm.transition("idle", decision.reason)
            return VoiceTurnOutcome(
                action="ignored",
                generation=gen,
                transcript=merged,
                language=decision.language,
                reason=decision.reason,
                decision=decision,
            )

        command = decision.cleaned_command or merged

        # 2b. Backchannel filler guard during active agent execution ("uh-huh", "yeah", "تمام")
        if (
            self.handoff is not None
            and self.handoff.state == "agent_acting"
            and is_backchannel_filler(command)
        ):
            return VoiceTurnOutcome(
                action="ignored",
                generation=gen,
                transcript=command,
                language=decision.language,
                reason="backchannel_during_execution",
                decision=decision,
            )

        # 2c. Instant SkyDive navigation mode switching ("guide mode", "drive mode", ...)
        target_nav_mode = parse_navigation_mode_voice(command)
        if target_nav_mode is not None:
            if self.handoff is not None:
                self.handoff.set_navigation_mode(target_nav_mode, reason="switched by voice command")
            mode_reply = f"Switched to {target_nav_mode} mode."
            self.fsm.transition("idle", f"nav_mode:{target_nav_mode}")
            return VoiceTurnOutcome(
                action="mode_switched",
                generation=gen,
                transcript=command,
                language=decision.language,
                reason=f"navigation_mode:{target_nav_mode}",
                response=mode_reply,
                spoken_text=mode_reply,
                decision=decision,
            )

        # 3. Check barge-in / pause / live redirect
        interruption = classify_interruption(command)
        if interruption.kind == "cancel":
            self.handle_barge_in("voice_cancel")
            return VoiceTurnOutcome(
                action="barge_in_cancelled",
                generation=self._active_generation,
                transcript=command,
                language=decision.language,
                reason="voice_cancel_command",
                decision=decision,
            )
        if interruption.kind == "pause":
            if self.handoff is not None:
                self.handoff.human_takeover("Paused by voice command")
            self.fsm.transition("interrupted", "voice_pause")
            return VoiceTurnOutcome(
                action="paused",
                generation=gen,
                transcript=command,
                language=decision.language,
                reason="voice_pause_command",
                decision=decision,
            )
        if interruption.kind == "correction" and interruption.replacement_command:
            if self.handoff is not None and self.handoff.state == "agent_acting":
                self.handoff.inject_redirect(interruption.replacement_command)
                return VoiceTurnOutcome(
                    action="redirected",
                    generation=gen,
                    transcript=interruption.replacement_command,
                    language=decision.language,
                    reason="live_voice_redirect",
                    decision=decision,
                )
            command = interruption.replacement_command

        # 4. Execute through orchestrator callback (fenced by generation!)
        self.fsm.transition("understanding", "dispatch_goal")
        self.fsm.transition("executing", "running_goal")
        response = ""
        if self.run_goal is not None:
            response = self.run_goal(command)

        # Drop response if superseded by a barge-in while executing
        with self._lock:
            if gen != self._active_generation:
                return VoiceTurnOutcome(
                    action="stale_rejected",
                    generation=gen,
                    transcript=command,
                    language=decision.language,
                    reason="superseded_during_execution",
                    decision=decision,
                )

        self.addressing.session.record_assistant_reply(response, now=now)
        spoken = self.personality.format_spoken_response(response)
        if spoken and self.personality.progress_style != "silent":
            self._speak(spoken)
        self.fsm.transition("idle", "turn_complete")
        return VoiceTurnOutcome(
            action="executed",
            generation=gen,
            transcript=command,
            language=decision.language,
            reason=decision.reason,
            response=response,
            spoken_text=spoken,
            decision=decision,
        )

    def _handle_pending_approval_utterance(
        self,
        pending: PendingApprovalSession,
        utterance: str,
        *,
        generation: int,
        language: str,
    ) -> VoiceTurnOutcome:
        clean = normalize_bilingual_transcript(utterance)
        # Strip optional wake prefix ("Rivo, make it shorter")
        wake = extract_wake_command(clean, sensitivity=self.addressing.wake_sensitivity)
        if wake is not None and wake.command:
            clean = wake.command

        # A. Explicit revision request ("make it shorter", "change tone", "add ...")
        # Check revision BEFORE simple approve so "yes, but make it shorter" revises rather than sends!
        if _REVISION_HINT_RE.search(clean) and not _EXPLICIT_SEND_APPROVE_RE.match(clean):
            old_digest = pending.digest
            pending.invalidated_digests.append(old_digest)
            if pending.on_revise is not None:
                new_preview, new_digest = pending.on_revise(clean, dict(pending.preview))
            else:
                new_preview = {**pending.preview, "revision_note": clean}
                new_digest = f"{old_digest}_rev{pending.revision_count + 1}"
            with self._lock:
                pending.preview = dict(new_preview)
                pending.digest = new_digest
                pending.revision_count += 1
            spoken = (
                "Updated the draft and cleared the previous approval. "
                "Please review the revised message and say send when ready."
            )
            self._speak(spoken)
            self.fsm.transition("idle", "approval_revised_awaiting_confirmation")
            return VoiceTurnOutcome(
                action="approval_revised",
                generation=generation,
                transcript=clean,
                language=language,
                reason=f"revised_invalidated_digest:{old_digest}",
                response=spoken,
                spoken_text=spoken,
                approval_digest=new_digest,
                preview=dict(new_preview),
            )

        # B. Explicit approval (single step OR task-wide routine trust)
        verdict = parse_voice_approval_intent(clean)
        if verdict == "approve_task":
            approved_digest = pending.digest
            if pending.allow_task_trust and pending.on_approve_task is not None:
                res = pending.on_approve_task(approved_digest)
                result_text = res if isinstance(res, str) and res else "Approved for this task."
                with self._lock:
                    pending.status = "approved"
                    self._pending_approval = None
                self.fsm.transition("idle", "approval_task_approved")
                return VoiceTurnOutcome(
                    action="approval_task_approved",
                    generation=generation,
                    transcript=clean,
                    language=language,
                    reason="explicit_voice_task_approval",
                    response=result_text,
                    approval_digest=approved_digest,
                    preview=dict(pending.preview),
                )
            # Hard-gated capability: approve ONLY this single action (never bypass future gates)
            result_text = "Approved this action."
            if pending.on_approve is not None:
                res = pending.on_approve(approved_digest)
                if isinstance(res, str) and res:
                    result_text = res
            with self._lock:
                pending.status = "approved"
                self._pending_approval = None
            self.fsm.transition("idle", "approval_approved")
            return VoiceTurnOutcome(
                action="approval_approved",
                generation=generation,
                transcript=clean,
                language=language,
                reason="explicit_voice_approval_single_only",
                response=result_text,
                approval_digest=approved_digest,
                preview=dict(pending.preview),
            )

        if _EXPLICIT_SEND_APPROVE_RE.match(clean) or verdict == "approve":
            approved_digest = pending.digest
            result_text = "Approved."
            if pending.on_approve is not None:
                res = pending.on_approve(approved_digest)
                if isinstance(res, str) and res:
                    result_text = res
            with self._lock:
                pending.status = "approved"
                self._pending_approval = None
            self.fsm.transition("idle", "approval_approved")
            return VoiceTurnOutcome(
                action="approval_approved",
                generation=generation,
                transcript=clean,
                language=language,
                reason="explicit_voice_approval",
                response=result_text,
                approval_digest=approved_digest,
                preview=dict(pending.preview),
            )

        # C. Explicit denial / cancellation
        if verdict == "deny" or classify_interruption(clean).kind == "cancel":
            if pending.on_deny is not None:
                pending.on_deny()
            with self._lock:
                pending.status = "denied"
                self._pending_approval = None
            spoken = "Cancelled — nothing was sent."
            self._speak(spoken)
            self.fsm.transition("idle", "approval_denied")
            return VoiceTurnOutcome(
                action="approval_denied",
                generation=generation,
                transcript=clean,
                language=language,
                reason="explicit_voice_denial",
                response=spoken,
                spoken_text=spoken,
                approval_digest=pending.digest,
            )

        # Ambiguous utterance while approval is pending -> fail closed, keep waiting!
        clarify = "Approval is still pending. Say send to approve, cancel to abort, or tell me what to revise."
        self._speak(clarify)
        self.fsm.transition("idle", "approval_ambiguous_fail_closed")
        return VoiceTurnOutcome(
            action="ignored",
            generation=generation,
            transcript=clean,
            language=language,
            reason="ambiguous_pending_approval_fail_closed",
            response=clarify,
            spoken_text=clarify,
            approval_digest=pending.digest,
            preview=dict(pending.preview),
        )
