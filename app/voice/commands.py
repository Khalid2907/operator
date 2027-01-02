"""Voice commands, approvals, handoff control, and structured bilingual interruption parsing.

Distinguishes:
- Pure cancellation ("Stop", "Cancel that", "خلاص وقف")
- Temporary pause / hold ("Wait", "استنى", "استنى، don't execute that yet")
- Interrupt-and-pivot corrections ("Stop, change the plan", "No, do something else")
- Normal commands that merely contain "stop" or "wait" as an object ("Stop the timer")
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app.voice.bilingual import (
    normalize_bilingual_transcript,
    strip_diacritics_and_normalize,
)
from app.voice.freefall.utterance import is_stop as _freefall_is_stop

ApprovalDecision = Literal["approve", "deny"]
ApprovalVoiceIntent = Literal["approve", "approve_task", "deny", "unknown"]
HandoffVoiceCommand = Literal["takeover", "resume", "cancel"]
SoundCue = Literal["start", "end", "click", "handoff", "approve", "error"]
InterruptionKind = Literal["cancel", "pause", "correction", "none"]

_APPROVE_WORDS = {
    "approve",
    "approved",
    "approve it",
    "yes",
    "yeah",
    "yep",
    "yup",
    "ok",
    "okay",
    "sure",
    "fine",
    "allow",
    "allow it",
    "confirm",
    "confirmed",
    "proceed",
    "do it",
    "go ahead",
    "go",
    "go for it",
    "send",
    "send it",
    "yes send",
    "yes send it",
    "ok send",
    "ok send it",
    "click",
    "click it",
    "type it",
    "press it",
    "run it",
    "continue",
    "looks good",
    "موافق",
    "ايوه",
    "ايوا",
    "اه",
    "نعم",
    "تمام",
    "ماشي",
    "يلا",
    "ابعت",
    "ابعته",
    "ابعتها",
    "ارسله",
    "ارسلها",
    "نفذ",
    "نفذها",
    "دوس",
    "اضغط",
    "اكتب",
    "كمل",
    "خلاص ابعت",
    "اه ابعته",
    "ايوه ابعته",
    "تمام ابعته",
}

_APPROVE_TASK_PHRASES = {
    "approve all",
    "allow all",
    "allow task",
    "allow this task",
    "approve task",
    "approve this task",
    "trust this task",
    "approve for this task",
    "allow for this task",
    "approve all steps",
    "allow all steps",
    "allow all moves",
    "always allow",
    "auto approve",
    "don't ask again",
    "dont ask again",
    "stop asking",
    "just do it all",
    "go ahead with all",
    "وافق على الكل",
    "وافق علي الكل",
    "موافق على الكل",
    "موافق علي الكل",
    "اسمح بالكل",
    "كمل لوحدك",
    "متسالش تاني",
    "ما تسالش تاني",
    "ابعت وكمل",
}

_DENY_WORDS = {
    "deny",
    "denied",
    "no",
    "nope",
    "nah",
    "cancel",
    "reject",
    "decline",
    "stop",
    "abort",
    "dont",
    "don't",
    "don't send",
    "dont send",
    "never mind",
    "skip",
    "لا",
    "الغاء",
    "الغي",
    "ارفض",
    "توقف",
    "وقف",
    "بلاش",
    "متبعتش",
    "ما تبعتش",
    "متعملش",
}

_APPROVAL_REVISION_GUARD_RE = re.compile(
    r"\b(?:but|instead|change|edit|revise|shorter|longer|rewrite|add|mention|remove|replace|خليه|غير|عدل|بدل)\b",
    re.IGNORECASE,
)

# Whole-utterance pure cancel / stop commands (English + Egyptian Arabic + MSA)
_PURE_CANCEL_PHRASES = {
    "stop",
    "stop it",
    "stop now",
    "stop that",
    "stop talking",
    "stop speaking",
    "stop everything",
    "stop task",
    "quiet",
    "be quiet",
    "silence",
    "shut up",
    "cancel",
    "cancel that",
    "cancel it",
    "cancel task",
    "abort",
    "abort task",
    "quit task",
    "never mind",
    "nevermind",
    "forget it",
    "اسكت",
    "توقف",
    "وقف",
    "خلاص وقف",
    "خلاص",
    "وقف كل حاجه",
    "الغاء",
    "الغاء المهمه",
    "الغي",
    "الغي المهمه",
    "بلاش",
    "بس",
}

# Whole-utterance or leading pause / wait directives (do not execute yet)
_PURE_PAUSE_PHRASES = {
    "wait",
    "wait a second",
    "wait a minute",
    "hold on",
    "pause",
    "freeze",
    "take over",
    "takeover",
    "my turn",
    "let me",
    "i got it",
    "i'll take it",
    "give me control",
    "hand over",
    "استني",
    "ثانيه",
    "استني ثانيه",
    "استني شويه",
    "انا هاخدها",
    "سيبها لي",
}

_HOLD_EXECUTION_RE = re.compile(
    r"(?:don'?t\s+(?:execute|run|do|send|click)\s+(?:that|it)(?:\s+yet)?|"
    r"ما\s*تنفذش|متنفذش|مش\s+دلوقتي)",
    re.IGNORECASE,
)

# Leading interruption triggers that introduce a correction / new plan
_CORRECTION_LEAD_RE = re.compile(
    r"^\s*(?:(?:hey|ok|okay|rivo|ريفو|يا\s+ريفو)\s*[,،.:\-]?\s*)?"
    r"(stop|cancel(?:\s+that|\s+it)?|no|nope|wait|pause|hold\s+on|actually(?:\s+wait)?|"
    r"never\s*mind|scratch\s+that|forget\s+that|"
    r"لا|استني|وقف|خلاص\s+وقف|بلاش|استنى)"
    r"(?:\s*[,،.:\-]+\s*|\s+)"
    r"(.+?)\s*$",
    re.IGNORECASE,
)

# Explicit cues that what follows a leading stop/wait is a task object, NOT an interruption
_OBJECT_AFTER_STOP_RE = re.compile(
    r"^(?:the|a|an|my|this|that|for|until|to)\s+\w+",
    re.IGNORECASE,
)

_RESUME_PHRASES = {
    "continue",
    "resume",
    "keep going",
    "go ahead",
    "your turn",
    "take control",
    "hand back",
    "you can continue",
    "كمل",
    "اتفضل",
    "كملي",
}

_SOUND_FILES: dict[SoundCue, str] = {
    "start": "/System/Library/Sounds/Tink.aiff",
    "end": "/System/Library/Sounds/Pop.aiff",
    "click": "/System/Library/Sounds/Morse.aiff",
    "handoff": "/System/Library/Sounds/Glass.aiff",
    "approve": "/System/Library/Sounds/Hero.aiff",
    "error": "/System/Library/Sounds/Basso.aiff",
}


@dataclass(frozen=True)
class InterruptionResult:
    kind: InterruptionKind
    matched_phrase: str = ""
    replacement_command: str = ""


def _normalize(text: str) -> str:
    folded = strip_diacritics_and_normalize(text)
    cleaned = re.sub(r"[^A-Za-z0-9\u0621-\u064a\u0660-\u0669\s']", " ", folded).strip()
    return re.sub(r"\s+", " ", cleaned)


def classify_interruption(text: str) -> InterruptionResult:
    """Classify spoken utterance into cancel, pause, correction (with new instruction), or none.

    Safely avoids false-cancelling normal tasks like "Stop the timer in ten minutes."
    or "Wait for the file to finish downloading."
    """
    raw = normalize_bilingual_transcript(text)
    if not raw:
        return InterruptionResult("none")

    norm = _normalize(raw)
    if not norm:
        if _freefall_is_stop(raw):
            return InterruptionResult("cancel", matched_phrase=raw.strip())
        return InterruptionResult("none")

    # Strip optional leading & trailing polite/wake wrappers ("Hey Rivo, stop", "Pause please")
    stripped_norm = re.sub(
        r"^(?:(?:hey|ok|okay|please|rivo|ريفو|يا\s+ريفو|لو\s+سمحت|من\s+فضلك)\s+)+",
        "",
        norm,
    ).strip()
    stripped_norm = re.sub(
        r"(?:\s+(?:please|now|right\s+now|لو\s+سمحت|من\s+فضلك))+$",
        "",
        stripped_norm,
    ).strip()

    # 1. Exact whole-utterance cancel or repeated cancel ("stop stop")
    if stripped_norm in _PURE_CANCEL_PHRASES:
        return InterruptionResult("cancel", matched_phrase=stripped_norm)
    parts = stripped_norm.split()
    if len(parts) in (2, 3) and len(set(parts)) == 1 and parts[0] in _PURE_CANCEL_PHRASES:
        return InterruptionResult("cancel", matched_phrase=stripped_norm)

    # 2. Exact whole-utterance pause / hold
    if stripped_norm in _PURE_PAUSE_PHRASES:
        return InterruptionResult("pause", matched_phrase=stripped_norm)

    # 2b. Freefall Unicode NFD multilingual whole-utterance stop check (FR/ES/DE/AR/ZH/JA/KO/HI/RU)
    if _freefall_is_stop(raw):
        return InterruptionResult("cancel", matched_phrase=stripped_norm or norm)

    # 3. Leading directive + remainder: distinguish pause-hold, correction/pivot, or normal command
    m = _CORRECTION_LEAD_RE.match(raw)
    if m:
        lead_raw = m.group(1).strip()
        lead_norm = _normalize(lead_raw)
        remainder_raw = m.group(2).strip().lstrip(",،.:;- ").strip()
        remainder_norm = _normalize(remainder_raw)

        if not remainder_norm:
            if lead_norm in _PURE_PAUSE_PHRASES:
                return InterruptionResult("pause", matched_phrase=lead_norm)
            return InterruptionResult("cancel", matched_phrase=lead_norm)

        # Check for pause-without-executing ("استنى، don't execute that yet" / "wait, don't run it")
        if _HOLD_EXECUTION_RE.search(remainder_raw) or _HOLD_EXECUTION_RE.search(remainder_norm):
            return InterruptionResult("pause", matched_phrase=lead_norm)

        # Distinguish "Stop the timer" / "Wait for the download" (no punctuation pause + object preposition/article)
        has_explicit_break = bool(re.search(r"[,،.:\-]", raw[: m.start(2)]))
        if not has_explicit_break and lead_norm in {"stop", "wait"} and _OBJECT_AFTER_STOP_RE.match(remainder_norm):
            return InterruptionResult("none")

        # Pure cancel phrase with trailing "please" / "right now"
        if remainder_norm in {"please", "now", "right now", "all", "everything", "دلوقتي", "بسرعه"}:
            kind: InterruptionKind = "pause" if lead_norm in _PURE_PAUSE_PHRASES else "cancel"
            return InterruptionResult(kind, matched_phrase=f"{lead_norm} {remainder_norm}")

        # Otherwise this is an explicit correction / pivot ("Stop, change the plan" / "No, do something else")
        return InterruptionResult(
            "correction",
            matched_phrase=lead_norm,
            replacement_command=remainder_raw,
        )

    return InterruptionResult("none")


def detect_task_approval_command(text: str) -> bool:
    """Detect spoken task-wide approval ('approve all', 'allow this task', 'وافق على الكل')."""
    norm = _normalize(text)
    if not norm or len(norm.split()) > 8:
        return False
    if _APPROVAL_REVISION_GUARD_RE.search(norm):
        return False
    stripped = re.sub(r"^(?:(?:hey|ok|okay|please|rivo|ريفو|يا\s+ريفو)\s+)+", "", norm).strip()
    if stripped in _APPROVE_TASK_PHRASES:
        return True
    return any(phrase in stripped for phrase in _APPROVE_TASK_PHRASES)


def detect_approval_command(text: str) -> ApprovalDecision | None:
    """Interpret short spoken approval/denial utterances (English & Egyptian Arabic)."""
    norm = _normalize(text)
    if not norm or len(norm.split()) > 6:
        return None
    if _APPROVAL_REVISION_GUARD_RE.search(norm):
        return None
    stripped = re.sub(r"^(?:(?:hey|ok|okay|please|rivo|ريفو|يا\s+ريفو)\s+)+", "", norm).strip()
    if stripped in _APPROVE_WORDS or stripped in _APPROVE_TASK_PHRASES:
        return "approve"
    if stripped in _DENY_WORDS:
        return "deny"
    words = set(stripped.split())
    if words & {
        "deny", "denied", "reject", "cancel", "abort", "no", "nope", "nah", "stop", "dont", "don't",
        "ارفض", "لا", "بلاش", "الغي", "الغاء", "متبعتش",
    }:
        return "deny"
    if words & {
        "approve", "approved", "allow", "confirm", "yes", "yeah", "yep", "yup", "ok", "okay", "sure",
        "proceed", "send", "go", "click", "run",
        "موافق", "نعم", "تمام", "ماشي", "ايوه", "ايوا", "اه", "يلا", "ابعت", "ابعته", "ابعتها", "ارسله", "نفذ",
    }:
        return "approve"
    return None


def parse_voice_approval_intent(text: str) -> ApprovalVoiceIntent:
    """Distinguish single-step approve, task-wide approve, deny, or unknown."""
    if detect_task_approval_command(text):
        return "approve_task"
    verdict = detect_approval_command(text)
    return verdict if verdict is not None else "unknown"


def detect_stop_command(text: str) -> bool:
    """Detect spoken pure stop/cancel barge-in commands (whole-utterance safe)."""
    return classify_interruption(text).kind == "cancel"


# Backwards-compatible helpers used by tests and UI
def parse_voice_approval(text: str) -> Literal["approve", "deny", "unknown"]:
    return detect_approval_command(text) or "unknown"


is_stop_command = detect_stop_command


def detect_handoff_command(text: str) -> HandoffVoiceCommand | None:
    """Interpret SkyDive-style spoken handoff commands (take over, resume, cancel)."""
    res = classify_interruption(text)
    if res.kind == "cancel":
        return "cancel"
    if res.kind == "pause":
        return "takeover"
    norm = _normalize(text)
    if not norm or len(norm.split()) > 6:
        return None
    if norm in _RESUME_PHRASES or any(phrase in norm for phrase in _RESUME_PHRASES):
        return "resume"
    return None


def play_sound_cue(cue: SoundCue) -> bool:
    """Play a subtle non-blocking macOS system sound cue (disabled in headless/test runs)."""
    if os.getenv("QT_QPA_PLATFORM") == "offscreen" or os.getenv("RIVO_MUTE_CUES") == "1":
        return False
    sound_path = _SOUND_FILES.get(cue)
    if not sound_path or not Path(sound_path).exists():
        return False
    try:
        subprocess.Popen(
            ["afplay", "-v", "0.35", sound_path],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except Exception:
        return False
