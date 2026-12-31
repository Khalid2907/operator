import os
import re
import subprocess
from pathlib import Path
from typing import Literal

ApprovalDecision = Literal["approve", "deny"]
HandoffVoiceCommand = Literal["takeover", "resume", "cancel"]
SoundCue = Literal["start", "end", "click", "handoff", "approve", "error"]

_APPROVE_WORDS = {
    "approve",
    "approved",
    "yes",
    "yeah",
    "yep",
    "ok",
    "okay",
    "allow",
    "confirm",
    "proceed",
    "do it",
    "go ahead",
    "موافق",
    "ايوه",
    "أيوة",
    "نعم",
    "تمام",
}

_DENY_WORDS = {
    "deny",
    "denied",
    "no",
    "nope",
    "cancel",
    "reject",
    "decline",
    "stop",
    "abort",
    "dont",
    "don't",
    "لا",
    "الغاء",
    "إلغاء",
    "ارفض",
    "توقف",
}

_STOP_WORDS = {
    "stop",
    "stop talking",
    "stop speaking",
    "quiet",
    "be quiet",
    "silence",
    "shut up",
    "cancel",
    "never mind",
    "nevermind",
    "اسكت",
    "توقف",
    "بس",
}

_TAKEOVER_PHRASES = {
    "take over",
    "takeover",
    "my turn",
    "let me",
    "i got it",
    "i'll take it",
    "pause",
    "hold on",
    "wait",
    "give me control",
    "hand over",
    "استنى",
    "استني",
    "وقف",
    "انا هاخدها",
    "سيبها لي",
}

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

_CANCEL_PHRASES = {
    "abort",
    "cancel task",
    "stop everything",
    "stop task",
    "quit task",
    "الغي",
    "إلغاء المهمة",
    "وقف كل حاجة",
}

_SOUND_FILES: dict[SoundCue, str] = {
    "start": "/System/Library/Sounds/Tink.aiff",
    "end": "/System/Library/Sounds/Pop.aiff",
    "click": "/System/Library/Sounds/Morse.aiff",
    "handoff": "/System/Library/Sounds/Glass.aiff",
    "approve": "/System/Library/Sounds/Hero.aiff",
    "error": "/System/Library/Sounds/Basso.aiff",
}


def _normalize(text: str) -> str:
    cleaned = re.sub(r"[^\w\s']", " ", text.lower()).strip()
    return re.sub(r"\s+", " ", cleaned)


def detect_approval_command(text: str) -> ApprovalDecision | None:
    """Interpret short spoken approval/denial utterances (English & Arabic)."""
    norm = _normalize(text)
    if not norm or len(norm.split()) > 5:
        return None
    if norm in _APPROVE_WORDS:
        return "approve"
    if norm in _DENY_WORDS:
        return "deny"
    words = set(norm.split())
    if words & {"approve", "approved", "allow", "confirm", "yes", "yeah", "ok", "okay", "proceed", "موافق", "نعم", "تمام"}:
        return "approve"
    if words & {"deny", "denied", "reject", "cancel", "abort", "no", "nope", "stop", "ارفض", "لا"}:
        return "deny"
    return None


def detect_stop_command(text: str) -> bool:
    """Detect brief spoken barge-in / stop commands."""
    norm = _normalize(text)
    if not norm or len(norm.split()) > 4:
        return False
    return norm in _STOP_WORDS or any(phrase in norm for phrase in _STOP_WORDS)


# Backwards-compatible helpers used by tests and UI
def parse_voice_approval(text: str) -> Literal["approve", "deny", "unknown"]:
    return detect_approval_command(text) or "unknown"


is_stop_command = detect_stop_command


def detect_handoff_command(text: str) -> HandoffVoiceCommand | None:
    """Interpret SkyDive-style spoken handoff commands (take over, resume, cancel)."""
    norm = _normalize(text)
    if not norm or len(norm.split()) > 6:
        return None
    if norm in _CANCEL_PHRASES:
        return "cancel"
    if norm in _TAKEOVER_PHRASES:
        return "takeover"
    if norm in _RESUME_PHRASES:
        return "resume"
    for phrase in _CANCEL_PHRASES:
        if phrase in norm:
            return "cancel"
    for phrase in _TAKEOVER_PHRASES:
        if phrase in norm:
            return "takeover"
    for phrase in _RESUME_PHRASES:
        if phrase in norm:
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
