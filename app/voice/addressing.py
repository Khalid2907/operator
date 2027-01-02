"""Multi-signal Command Addressing Engine & Conversational Turn Session Manager.

Distinguishes:
1. Direct commands addressed to Rivo (wake word, push-to-talk, or clear imperative)
2. Natural follow-up turns during an active conversational session (without repeating "Rivo")
3. Background human conversations, TV/media narration, and third-party speakers nearby

Fails CLOSED when uncertain so ambient speech near the mic never executes unintended actions.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Literal

from app.voice.bilingual import (
    detect_language_profile,
    normalize_bilingual_transcript,
    strip_diacritics_and_normalize,
)
from app.voice.speaker import VerificationResult, cosine_similarity

VoiceInteractionMode = Literal["wake_session", "always_on_addressed", "push_to_talk"]
WakeSensitivity = Literal["strict", "balanced", "sensitive"]

# Imperative & assistant-directed action starters (English + Egyptian Arabic)
_ACTION_STARTER_RE = re.compile(
    r"^\s*(?:(?:please|now|can you|could you|would you|go ahead and|ok(?:ay)?|alright|actually|then|next|also|ممكن|لو سمحت|يلا|دلوقتي|طب|طيب|بعدين)\s+)*"
    r"(?:open|launch|focus|switch\s+to|close|quit|minimize|maximize|search|find|look\s+up|google|"
    r"organize|sort|clean\s+up|inspect|list|show|read|summarize|create|make|write|move|copy|rename|delete|remove|"
    r"click|tap|press|type|scroll|navigate|go\s+to|play|pause|resume|continue|check|run|execute|tell\s+me|explain|help\s+me|"
    r"what(?:'s|\s+is|\s+are)|where(?:'s|\s+is)|who(?:'s|\s+is)|how\s+(?:do|to|many|much)|"
    r"افتح|اقفل|دور|ابحث|شوف|اعمل|رتب|نظم|امسح|انقل|غير|اكتب|دوس|اضغط|انزل|اطلع|كمل|قولي|اشرحلي|ساعدني|ايه|فين|كام|ازاي)\b",
    re.IGNORECASE,
)

# Contextual follow-up references that clearly continue the immediately prior Rivo turn
_FOLLOWUP_ANAPHORA_RE = re.compile(
    r"\b(?:the\s+(?:first|second|third|fourth|last|next|previous|top)\s+(?:one|result|link|item|file|folder|tab|option)|"
    r"that\s+(?:one|file|folder|link|page|app|window|result)|"
    r"click\s+(?:it|that|there|here)|open\s+it|close\s+it|read\s+it|summarize\s+it|delete\s+it|move\s+it|"
    r"do\s+it|try\s+again|go\s+back|scroll\s+(?:down|up)|now\s+search|and\s+also|what\s+about|"
    r"اول\s+(?:واحد|نتيجه|ملف|لينك)|تاني\s+(?:واحد|نتيجه|ملف|لينك)|"
    r"افتحه|اقفله|اقراه|لخصه|كمل|اعمل\s+ده|دوس\s+عليه|انزل\s+تحت|اطلع\s+فوق)\b",
    re.IGNORECASE,
)

# Strong signals of background conversation between people or TV/media broadcast
_AMBIENT_CHATTER_RE = re.compile(
    r"\b(?:breaking\s+news|weather\s+(?:desk|forecast|report)|temperatures?\s+will|stay\s+tuned|"
    r"subscribe\s+to\s+(?:our|the)\s+channel|welcome\s+back\s+to|in\s+today'?s\s+episode|"
    r"did\s+you\s+(?:watch|finish|see|hear|eat|go|get|talk|call)|"
    r"pass\s+me\s+the|hand\s+me\s+the|let'?s\s+(?:eat|go\s+out|order\s+food)|"
    r"i\s+told\s+(?:him|her|them)|he\s+(?:said|told|went|was)|she\s+(?:said|told|went|was)|"
    r"we\s+(?:walked|went|ate|saw|watched|should\s+eat|should\s+meet)|"
    r"yeah\s+i\s+(?:think|guess|know|mean)|last\s+night|for\s+dinner|tonight\s+after|"
    r"الاخبار\s+العاجله|نشره\s+الاخبار|شوفت\s+الماتش|هناكل\s+ايه|قولتله|قالتلي)\b",
    re.IGNORECASE,
)

# Computer/domain nouns strengthening assistant-directed confidence
_COMPUTER_NOUN_RE = re.compile(
    r"\b(?:chrome|safari|firefox|discord|slack|notion|figma|finder|terminal|notes|calculator|spotify|whatsapp|"
    r"vs\s*code|visual\s+studio|github|youtube|downloads|desktop|documents|folder|folders|file|files|pdf|pdfs|"
    r"tab|window|screen|clipboard|screenshot|permissions|handoff|summary|duplicates|result|results|link|browser|"
    r"ملف|ملفات|فولدر|فولدرات|صور|التحميلات|الشاشه|المتصفح|التطبيق|الصلاحيات)\b",
    re.IGNORECASE,
)


@dataclass
class VoiceConversationSession:
    """Tracks an active voice turn session so follow-ups work naturally without repeating 'Rivo'."""

    ttl_seconds: float = 20.0
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _active: bool = False
    _last_activity_ts: float = 0.0
    _primary_speaker_embedding: list[float] | None = None
    _turn_count: int = 0
    _last_user_command: str = ""
    _last_assistant_reply: str = ""
    _recent_entities: list[str] = field(default_factory=list)

    def activate(
        self,
        *,
        user_command: str = "",
        speaker_embedding: list[float] | None = None,
        now: float | None = None,
    ) -> None:
        ts = now if now is not None else time.monotonic()
        with self._lock:
            self._active = True
            self._last_activity_ts = ts
            self._turn_count += 1
            if user_command:
                self._last_user_command = user_command
                self._extract_entities(user_command)
            if speaker_embedding:
                self._primary_speaker_embedding = list(speaker_embedding)

    def record_assistant_reply(self, reply: str, *, now: float | None = None) -> None:
        """Refresh follow-up TTL right when Rivo finishes replying so the user has the full window."""
        ts = now if now is not None else time.monotonic()
        with self._lock:
            if self._active:
                self._last_activity_ts = ts
                self._last_assistant_reply = (reply or "")[:600]
                self._extract_entities(reply or "")

    def touch(self, *, now: float | None = None) -> None:
        ts = now if now is not None else time.monotonic()
        with self._lock:
            if self._active:
                self._last_activity_ts = ts

    def deactivate(self) -> None:
        with self._lock:
            self._active = False
            self._primary_speaker_embedding = None

    def is_active(self, *, now: float | None = None) -> bool:
        ts = now if now is not None else time.monotonic()
        with self._lock:
            if not self._active:
                return False
            if (ts - self._last_activity_ts) > self.ttl_seconds:
                self._active = False
                return False
            return True

    def remaining_seconds(self, *, now: float | None = None) -> float:
        ts = now if now is not None else time.monotonic()
        with self._lock:
            if not self._active:
                return 0.0
            rem = self.ttl_seconds - (ts - self._last_activity_ts)
            if rem <= 0.0:
                self._active = False
                return 0.0
            return rem

    def is_same_session_speaker(
        self,
        embedding: list[float] | None,
        *,
        threshold: float = 0.72,
    ) -> tuple[bool | None, float | None]:
        """Compare incoming utterance speaker against the speaker who started this session."""
        with self._lock:
            ref = self._primary_speaker_embedding
        if not ref or not embedding:
            return None, None
        sim = cosine_similarity(ref, embedding)
        return sim >= threshold, round(sim, 3)

    def snapshot(self) -> dict[str, object]:
        active = self.is_active()
        with self._lock:
            return {
                "active": active,
                "remaining_s": round(self.remaining_seconds(), 1),
                "turn_count": self._turn_count,
                "last_user_command": self._last_user_command,
                "recent_entities": list(self._recent_entities[-6:]),
            }

    def _extract_entities(self, text: str) -> None:
        for m in _COMPUTER_NOUN_RE.finditer(text):
            ent = m.group(0).strip()
            if ent and ent not in self._recent_entities:
                self._recent_entities.append(ent)
                if len(self._recent_entities) > 12:
                    self._recent_entities.pop(0)


@dataclass(frozen=True)
class AddressingDecision:
    addressed: bool
    confidence: float
    reason: str
    cleaned_command: str
    source: Literal["wake_word", "push_to_talk", "active_session", "always_on_command", "ignored"]
    language: str = "en"
    requires_clarification: bool = False


class CommandAddressingEngine:
    """Evaluates whether a finalized utterance is genuinely addressed to Rivo."""

    def __init__(
        self,
        session: VoiceConversationSession | None = None,
        *,
        mode: VoiceInteractionMode = "wake_session",
        wake_sensitivity: WakeSensitivity = "balanced",
    ) -> None:
        self.session = session or VoiceConversationSession()
        self.mode: VoiceInteractionMode = mode
        self.wake_sensitivity: WakeSensitivity = wake_sensitivity

    def evaluate(
        self,
        transcript: str,
        *,
        wake_matched: bool = False,
        wake_command: str = "",
        push_to_talk: bool = False,
        approval_pending: bool = False,
        other_speaker_detected: bool = False,
        speaker_embedding: list[float] | None = None,
        verification: VerificationResult | None = None,
        now: float | None = None,
    ) -> AddressingDecision:
        cleaned = normalize_bilingual_transcript(wake_command if wake_matched else transcript)
        raw_clean = normalize_bilingual_transcript(transcript)
        lang = detect_language_profile(cleaned or raw_clean)

        if not raw_clean:
            return AddressingDecision(False, 0.0, "empty_transcript", "", "ignored", lang)

        # 1. Explicit Push-to-Talk activation always counts as addressed (still respects opt-in verification if explicitly rejected)
        if push_to_talk:
            if verification is not None and verification.status == "rejected":
                return AddressingDecision(
                    False,
                    0.15,
                    f"speaker_verification_rejected ({verification.reason})",
                    "",
                    "ignored",
                    lang,
                )
            self.session.activate(user_command=cleaned, speaker_embedding=speaker_embedding, now=now)
            return AddressingDecision(True, 0.99, "push_to_talk", cleaned, "push_to_talk", lang)

        # 2. Explicit Wake Word ("Rivo, ..." / "Hey Rivo, ..." / "يا ريفو ...")
        if wake_matched:
            if verification is not None and verification.status == "rejected":
                return AddressingDecision(
                    False,
                    0.20,
                    f"wake_rejected_by_speaker_verification ({verification.reason})",
                    "",
                    "ignored",
                    lang,
                )
            self.session.activate(user_command=cleaned, speaker_embedding=speaker_embedding, now=now)
            return AddressingDecision(True, 0.96, "wake_word_matched", cleaned, "wake_word", lang)

        # 2b. Active approval prompt over desktop: accept concise spoken verdicts
        # ("approve", "send", "yes", "allow task", "deny", "ابعته", "موافق") without
        # forcing the user to repeat the wake word, while still honoring opt-in speaker verification.
        if approval_pending:
            if verification is not None and verification.status == "rejected":
                return AddressingDecision(
                    False,
                    0.15,
                    f"approval_rejected_by_speaker_verification ({verification.reason})",
                    "",
                    "ignored",
                    lang,
                )
            if other_speaker_detected:
                return AddressingDecision(
                    False,
                    0.15,
                    "other_speaker_during_approval",
                    "",
                    "ignored",
                    lang,
                )
            self.session.activate(user_command=cleaned or raw_clean, speaker_embedding=speaker_embedding, now=now)
            return AddressingDecision(
                True,
                0.95,
                "pending_approval_response",
                cleaned or raw_clean,
                "active_session",
                lang,
            )

        # 3. Push-to-talk-only mode ignores ambient audio completely
        if self.mode == "push_to_talk":
            return AddressingDecision(False, 0.0, "push_to_talk_mode_only", "", "ignored", lang)

        # 4. Opt-in Speaker Verification rejection blocks non-enrolled speakers immediately
        if verification is not None and verification.status == "rejected":
            return AddressingDecision(
                False,
                0.10,
                f"other_speaker_rejected_by_verification ({verification.reason})",
                "",
                "ignored",
                lang,
            )

        # 5. Check whether we are inside an active conversational follow-up window
        in_session = self.session.is_active(now=now)

        # Guard against ANOTHER person chiming in during an active session!
        if in_session:
            same_speaker, sim = self.session.is_same_session_speaker(speaker_embedding)
            if other_speaker_detected or same_speaker is False:
                return AddressingDecision(
                    False,
                    0.12,
                    f"different_speaker_during_session (sim={sim})",
                    "",
                    "ignored",
                    lang,
                )

        # Score linguistic addressing vs ambient chatter
        score, signals = self._score_addressing(raw_clean, in_session=in_session)

        if in_session:
            # Inside an active interaction session, accept clear follow-ups / imperatives,
            # while still rejecting obvious third-party ambient conversation or TV audio.
            if score >= 0.52:
                self.session.activate(user_command=raw_clean, speaker_embedding=speaker_embedding, now=now)
                return AddressingDecision(
                    True,
                    round(score, 3),
                    f"active_session_followup ({', '.join(signals)})",
                    raw_clean,
                    "active_session",
                    lang,
                )
            return AddressingDecision(
                False,
                round(score, 3),
                f"ambient_chatter_ignored_in_session ({', '.join(signals)})",
                "",
                "ignored",
                lang,
            )

        # 6. Outside an active session:
        # - In `wake_session` mode (default): strictly require wake word -> 0% ambient false activations!
        if self.mode == "wake_session":
            return AddressingDecision(
                False,
                round(score, 3),
                "no_wake_word_outside_active_session",
                "",
                "ignored",
                lang,
            )

        # - In `always_on_addressed` mode: fail-closed unless strongly command-directed AND not ambient chatter
        if other_speaker_detected:
            return AddressingDecision(
                False,
                0.15,
                "multi_speaker_ambient_ignored",
                "",
                "ignored",
                lang,
            )
        if score >= 0.78:
            self.session.activate(user_command=raw_clean, speaker_embedding=speaker_embedding, now=now)
            return AddressingDecision(
                True,
                round(score, 3),
                f"always_on_clear_command ({', '.join(signals)})",
                raw_clean,
                "always_on_command",
                lang,
            )
        return AddressingDecision(
            False,
            round(score, 3),
            f"ambiguous_or_ambient_ignored ({', '.join(signals)})",
            "",
            "ignored",
            lang,
        )

    @staticmethod
    def _score_addressing(text: str, *, in_session: bool) -> tuple[float, list[str]]:
        norm = strip_diacritics_and_normalize(text)
        score = 0.25 if in_session else 0.10
        signals: list[str] = []

        if _AMBIENT_CHATTER_RE.search(norm) or _AMBIENT_CHATTER_RE.search(text):
            score -= 0.55
            signals.append("ambient_chatter")

        if _ACTION_STARTER_RE.search(norm) or _ACTION_STARTER_RE.search(text):
            score += 0.45
            signals.append("imperative_or_query")

        if _FOLLOWUP_ANAPHORA_RE.search(norm) or _FOLLOWUP_ANAPHORA_RE.search(text):
            score += 0.35 if in_session else 0.12
            signals.append("contextual_followup")

        if _COMPUTER_NOUN_RE.search(norm) or _COMPUTER_NOUN_RE.search(text):
            score += 0.28
            signals.append("computer_domain_term")

        words = norm.split()
        if len(words) < 2 and not in_session:
            score -= 0.25
            signals.append("too_short")

        return max(0.0, min(1.0, score)), (signals or ["neutral"])
