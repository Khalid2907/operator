"""English + Egyptian Arabic + Code-Switching linguistic engine for Rivo.

Preserves original spoken language and natural Arabic/English code-switching
without forced translation, protects technical terms inside Arabic utterances,
and cleans non-speech ASR annotations safely.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Literal

LanguageProfile = Literal["en", "ar-EG", "mixed-ar-en"]
LanguageMode = Literal["bilingual", "en-US", "ar-EG"]

# Compact initial prompt for local Whisper Metal decoding: biases spelling toward
# Rivo, common macOS apps, developer terms, and Egyptian Arabic directives.
BILINGUAL_WHISPER_PROMPT = (
    "Rivo, Hey Rivo, Safari, Chrome, VS Code, Downloads, Documents, Desktop, "
    "folders, PDF, images, videos, archives, React, Python, GitHub, Discord, "
    "ريفو، يا ريفو، افتح، اعمل، رتب، دور، استنى، خلاص وقف، الDownloads، الproject."
)

# Bracketed non-speech tags emitted by Whisper / local ASR engines
_ASR_BRACKET_RE = re.compile(
    r"\[[^\]]*\]|\([^)]*\)|（[^）]*）|［[^］]*］|【[^】]*】|\*[^*]*\*|[♪♫]+"
)
_TAG_WORD_RE = re.compile(r"[^\W_]+")
_NON_SPEECH_TAG_WORDS: frozenset[str] = frozenset(
    {
        "blank",
        "audio",
        "blank_audio",
        "silence",
        "silent",
        "pause",
        "noise",
        "noises",
        "music",
        "upbeat",
        "laughs",
        "laughing",
        "laughter",
        "cough",
        "coughs",
        "coughing",
        "sigh",
        "sighs",
        "applause",
        "clapping",
        "beep",
        "static",
        "unintelligible",
        "inaudible",
        "indistinct",
        "mumbling",
        "humming",
        "singing",
        "breathing",
        "typing",
        "ringing",
        "موسيقى",
        "ضوضاء",
        "صمت",
        "سعال",
        "ضحك",
    }
)

# Phonetic & Arabic-transliteration fixups that preserve code-switching cleanly
_BILINGUAL_FIXUPS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Phonetic & ASR glitch fixups (preserves original Arabic/English language without unnecessary translation!)
    # Wake name in English & Arabic variants
    (re.compile(r"\b(?:revo|reevo|rivoo|rivo's|ribo)\b", re.IGNORECASE), "Rivo"),
    (re.compile(r"(?<![\w\u0600-\u06ff])(?:ريڤو|ريفوو|ريبو)(?![\w\u0600-\u06ff])"), "ريفو"),
    # English app/tech mishearings
    (re.compile(r"\b(?:this\s+cord|dis\s+cord|disc\s+ord)\b", re.IGNORECASE), "Discord"),
    (re.compile(r"\b(?:what'?s\s+app|whats\s+app)\b", re.IGNORECASE), "WhatsApp"),
    (re.compile(r"\b(?:spot\s+if\s+i|spot\s+a\s+fly)\b", re.IGNORECASE), "Spotify"),
    (re.compile(r"\b(?:v\.?\s*s\.?\s*code)\b", re.IGNORECASE), "VS Code"),
    (re.compile(r"\b(?:you\s+tube)\b", re.IGNORECASE), "YouTube"),
    (re.compile(r"\b(?:chat\s+g\.?p\.?t\.?)\b", re.IGNORECASE), "ChatGPT"),
    (re.compile(r"\b(?:git\s+hub)\b", re.IGNORECASE), "GitHub"),
    (re.compile(r"\b(?:hand\s+off)\b", re.IGNORECASE), "handoff"),
    (re.compile(r"\b(?:down\s+loads)\b", re.IGNORECASE), "Downloads"),
    # Spaced Arabic-spelled acronyms that Whisper splits across letters ("في اس كود" -> "VS Code", "بي دي اف" -> "PDF")
    (re.compile(r"(?<![\w\u0600-\u06ff])في\s*[إاأ]س\s*كود(?![\w\u0600-\u06ff])"), "VS Code"),
    (re.compile(r"(?<![\w\u0600-\u06ff])بي\s*دي\s*[إاأ]ف(?![\w\u0600-\u06ff])"), "PDF"),
    (re.compile(r"(?<![\w\u0600-\u06ff])البروجكت(?![\w\u0600-\u06ff])"), "الـ project"),
    # Preserve natural Egyptian Arabic definite article glued onto English word (e.g. "الDownloads" -> "الـ Downloads")
    (re.compile(r"(?<![\w\u0600-\u06ff])وال([A-Za-z][A-Za-z0-9_.-]+)"), r"والـ \1"),
    (re.compile(r"(?<![\w\u0600-\u06ff])ال([A-Za-z][A-Za-z0-9_.-]+)"), r"الـ \1"),
)

_ARABIC_CHAR_RE = re.compile(r"[\u0600-\u06ff]")
_LATIN_CHAR_RE = re.compile(r"[A-Za-z]")

# Trailing tokens indicating the speaker paused mid-thought and is likely continuing
_INCOMPLETE_TRAILING_WORDS: frozenset[str] = frozenset(
    {
        # English clause continuers / prepositions / fillers
        "and",
        "or",
        "but",
        "then",
        "so",
        "because",
        "also",
        "plus",
        "for",
        "to",
        "into",
        "from",
        "with",
        "in",
        "on",
        "at",
        "the",
        "a",
        "an",
        "my",
        "their",
        "actually",
        "wait",
        "um",
        "uh",
        "like",
        "after",
        "before",
        "while",
        "when",
        "if",
        # Egyptian Arabic & MSA clause continuers
        "و",
        "أو",
        "او",
        "بعدين",
        "وبعدين",
        "ثم",
        "عشان",
        "علشان",
        "يعني",
        "على",
        "علي",
        "في",
        "من",
        "ل",
        "لل",
        "ال",
        "الـ",
        "بتاع",
        "بتاعت",
        "كمان",
        "بس",
        "لو",
        "استنى",
    }
)


def strip_diacritics_and_normalize(text: str) -> str:
    """Fold case, normalize Alef/Ta-Marbuta forms, and drop combining marks (Arabic tashkeel)."""
    if not text:
        return ""
    s = unicodedata.normalize("NFD", text.replace("’", "'").lower())
    out_chars: list[str] = []
    for ch in s:
        if unicodedata.category(ch) == "Mn":
            continue
        if ch in {"أ", "إ", "آ"}:
            out_chars.append("ا")
        elif ch == "ى":
            out_chars.append("ي")
        elif ch == "ة":
            out_chars.append("ه")
        else:
            out_chars.append(ch)
    return "".join(out_chars)


def _replace_tag(match: re.Match[str]) -> str:
    raw = match.group(0)
    words = _TAG_WORD_RE.findall(raw)
    if not words:
        return " "
    if any(ch.isdigit() for ch in raw):
        return raw
    if any(w.lower() in _NON_SPEECH_TAG_WORDS for w in words):
        return " "
    return raw


def clean_asr_transcript(text: str) -> str:
    """Drop ASR non-speech annotations ([BLANK_AUDIO], (cough)) while preserving real words."""
    raw = (text or "").strip()
    if not raw:
        return ""
    without_all_tags = _ASR_BRACKET_RE.sub(" ", raw)
    if not any(unicodedata.category(ch)[0] in ("L", "N") for ch in without_all_tags):
        return ""
    cleaned = _ASR_BRACKET_RE.sub(_replace_tag, raw)
    return re.sub(r"\s+", " ", cleaned).strip()


def normalize_bilingual_transcript(text: str) -> str:
    """Clean ASR noise tags and restore English/Arabic code-switched technical terms cleanly."""
    out = clean_asr_transcript(text)
    if not out:
        return ""
    for pattern, replacement in _BILINGUAL_FIXUPS:
        out = pattern.sub(replacement, out)
    return re.sub(r"\s+", " ", out).strip()


def detect_language_profile(text: str) -> LanguageProfile:
    """Classify text as English, Egyptian Arabic, or natural mixed Arabic-English code-switching."""
    ar_count = len(_ARABIC_CHAR_RE.findall(text or ""))
    en_count = len(_LATIN_CHAR_RE.findall(text or ""))
    if ar_count == 0:
        return "en"
    if en_count == 0:
        return "ar-EG"
    total = ar_count + en_count
    if (ar_count / total) >= 0.15 and (en_count / total) >= 0.12:
        return "mixed-ar-en"
    return "ar-EG" if ar_count > en_count else "en"


def is_incomplete_clause(partial_text: str) -> bool:
    """Return True if a live partial transcript appears to pause mid-sentence/mid-thought.

    Used by AdaptiveVAD to grant extra silence grace (+1.2s) instead of truncating long commands.
    """
    raw = (partial_text or "").strip()
    if not raw:
        return False
    # Trailing comma, Arabic comma, ellipsis, or dash strongly implies continuation
    if raw.endswith((",", "،", "—", "-", "…", "...")):
        return True
    norm = strip_diacritics_and_normalize(raw)
    tokens = re.findall(r"[A-Za-z0-9\u0621-\u064a\u0660-\u0669\-]+", norm)
    if not tokens:
        return False
    last = tokens[-1]
    if last in _INCOMPLETE_TRAILING_WORDS:
        return True
    if len(tokens) >= 2 and f"{tokens[-2]} {last}" in {
        "after that",
        "and then",
        "so that",
        "in order",
        "create separate",
        "actually wait",
        "بعد كده",
        "علشان كده",
        "و بعدين",
    }:
        return True
    return False
