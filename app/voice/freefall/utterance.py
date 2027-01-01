"""Pre-ASR silence gate, non-speech tag cleaner, and multilingual whole-utterance stop check.

Ported from Freefall (`src/freefall/audio/utterance.py`, MIT License, Copyright 2026 Freefall contributors),
extended with Rivo's Egyptian Arabic stop words (`خلاص وقف`, `استنى`, `اسكت`, `بلاش`).
"""

from __future__ import annotations

import re
import unicodedata

from app.voice.freefall.vad import rms_dbfs

SILENCE_DBFS = -55.0
_WINDOW_S = 0.03


def heard_speech(pcm: bytes, rate: int = 16000) -> bool:
    """Return False for digital/near-silence clips so ASR never hallucinates on empty audio."""
    if not pcm or rate <= 0:
        return False
    step = max(2, int(rate * _WINDOW_S) * 2)
    return any(rms_dbfs(pcm[i : i + step]) > SILENCE_DBFS for i in range(0, len(pcm), step))


_TAGS = re.compile(r"\[[^\]]*\]|\([^)]*\)|（[^）]*）|［[^］]*］|【[^】]*】|\*[^*]*\*|[♪♫]+")
_TAG_WORDS = frozenset(
    {
        "blank", "audio", "silence", "silent", "pause", "noise", "noises", "music",
        "laughs", "laughing", "laughter", "cough", "coughs", "coughing",
        "sigh", "sighs", "sighing", "applause", "clapping", "claps",
        "beep", "beeps", "static", "gunshot", "gunshots", "rustling", "shuffling",
        "unintelligible", "inaudible", "indistinct", "mumbling", "humming",
        "singing", "breathing", "typing", "ringing", "barking",
        "音楽", "雑音", "拍手", "無音", "咳", "笑い",
        "موسيقى", "ضوضاء", "صمت",
    }
)
_WORD = re.compile(r"[^\W_]+")


def _drop_tag(m: re.Match[str]) -> str:
    text = m.group(0)
    words = _WORD.findall(text)
    if not words or any(ch.isdigit() for ch in text):
        return " " if not words else text
    return " " if any(w.lower() in _TAG_WORDS for w in words) else text


def clean_transcript(text: str) -> str:
    """Return spoken words only; '' when transcript holds nothing but noise annotations.

    Preserves dictated parenthetical text like 'search for (2024) revenue' or 'translate (hello)'.
    """
    text = text or ""
    if not any(unicodedata.category(ch)[0] in "LN" for ch in _TAGS.sub(" ", text)):
        return ""
    return " ".join(_TAGS.sub(_drop_tag, text).split())


def _norm(text: str) -> str:
    s = unicodedata.normalize("NFD", text.replace("’", "'").lower())
    s = "".join(
        " " if unicodedata.category(ch)[0] == "P" and ch not in "'-" else ch
        for ch in s
        if unicodedata.category(ch) != "Mn"
    )
    return " ".join(s.split()).strip(" '-")


_STOP_WORDS = {
    # English
    "stop", "stop it", "stop now", "stop that", "stop stop",
    "cancel", "cancel that", "cancel it", "abort", "halt",
    "never mind", "nevermind", "freeze",
    # French / Spanish / German
    "arrête", "arrete", "arrêtez", "arretez", "stoppe", "annule", "annuler",
    "para", "pare", "detente", "alto", "cancela", "basta", "parar",
    "stopp", "abbrechen", "aufhören", "hör auf",
    # Arabic (MSA + Egyptian Arabic)
    "توقف", "وقف", "قف", "أوقف", "اوقف", "كفى", "إلغاء", "الغاء", "ألغ", "الغ",
    "خلاص وقف", "خلاص", "اسكت", "بلاش", "الغي",
    # Hindi, Chinese, Japanese, Korean, Russian
    "रुको", "बंद करो", "रुक जाओ",
    "停", "停止", "停下", "别动", "取消",
    "止めて", "やめて", "ストップ", "止まれ",
    "멈춰", "그만", "정지",
    "стоп", "остановись", "хватит", "отмена",
}
_STOP_WORDS = {_norm(w) for w in _STOP_WORDS}
_POLITE = r"hey|ok|okay|please|rivo|freefall|يا\s+ريفو|ريفو|لو\s+سمحت|من\s+فضلك"
_LEAD = re.compile(rf"^(?:(?:{_POLITE})\s+)+")
_TRAIL = re.compile(rf"(?:\s+(?:{_POLITE}))+$")
_ASCII_TAGS = re.compile(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*|[♪♫]+")


def _ascii_clean(text: str) -> str:
    words = _ASCII_TAGS.sub(" ", text or "")
    if not any(unicodedata.category(ch)[0] in "LN" for ch in words):
        return ""
    return " ".join(words.split())


def _is_stop_words(cleaned: str) -> bool:
    s = _norm(cleaned)
    s = _TRAIL.sub("", _LEAD.sub("", s)).strip()
    if s in _STOP_WORDS:
        return True
    parts = s.split()
    return len(parts) in (2, 3) and len(set(parts)) == 1 and parts[0] in _STOP_WORDS


def is_stop(text: str) -> bool:
    """Whole-utterance multilingual stop detector (never misfires on 'stop the timer')."""
    return _is_stop_words(_TAGS.sub(" ", clean_transcript(text))) or _is_stop_words(_ascii_clean(text))
