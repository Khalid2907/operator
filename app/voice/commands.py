import re
from typing import Literal

VoiceApprovalDecision = Literal["approve", "deny", "unknown"]

_APPROVE_WORDS = frozenset(
    {
        "approve",
        "approved",
        "allow",
        "yes",
        "yeah",
        "yep",
        "confirm",
        "confirmed",
        "proceed",
        "do it",
        "go ahead",
        "accept",
        "ok",
        "okay",
        "نعم",
        "موافق",
        "ايوه",
    }
)

_DENY_WORDS = frozenset(
    {
        "deny",
        "denied",
        "no",
        "nope",
        "cancel",
        "stop",
        "reject",
        "abort",
        "don't",
        "do not",
        "block",
        "لا",
        "الغاء",
        "ارفض",
    }
)


def parse_voice_approval(transcript: str) -> VoiceApprovalDecision:
    """Classify a short spoken response during an active approval prompt."""
    normalized = re.sub(r"[^\w\s']", " ", transcript.lower()).strip()
    normalized = re.sub(r"\s+", " ", normalized)
    if not normalized:
        return "unknown"

    if normalized in _DENY_WORDS or any(
        re.search(rf"\b{re.escape(w)}\b", normalized) for w in _DENY_WORDS
    ):
        return "deny"

    if normalized in _APPROVE_WORDS or any(
        re.search(rf"\b{re.escape(w)}\b", normalized) for w in _APPROVE_WORDS
    ):
        return "approve"

    return "unknown"


def is_stop_command(transcript: str) -> bool:
    """Detect spoken barge-in / silence commands like 'stop' or 'be quiet'."""
    normalized = re.sub(r"[^\w\s]", " ", transcript.lower()).strip()
    return normalized in {"stop", "quiet", "be quiet", "shut up", "cancel", "pause", "توقف"}
